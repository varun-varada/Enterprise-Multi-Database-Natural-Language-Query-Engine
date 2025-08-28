"""
Enterprise Multi-Database Natural Language Query Engine
FastAPI prototype (PostgreSQL, MySQL, SQLite, MongoDB)
"""
from __future__ import annotations
import os, time, json, datetime as dt
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional
from nl_parser import parse_nl_query

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware  # 👈 added
from pydantic import BaseModel, Field
import sqlalchemy
from sqlalchemy import text as sql
from sqlalchemy.engine import Engine
from pymongo import MongoClient

# ---------------- Config ----------------
PG_DSN = os.getenv("PG_DSN", "postgresql+psycopg2://postgres:system@localhost:5432/mydb1")
MYSQL_DSN = os.getenv("MYSQL_DSN", "mysql+pymysql://root:system@localhost:3306/mydb1")
SQLITE_DSN = os.getenv("SQLITE_DSN", "sqlite:///config.db")
MONGO_DSN = os.getenv("MONGO_DSN", "mongodb://localhost:27017/")
MONGO_DB = os.getenv("MONGO_DB", "mydb1")

# ---------------- RBAC ----------------
ROLE_OF_USER = defaultdict(lambda: "analyst", {"admin_user": "admin", "demo_user": "analyst"})
INTENTS_BY_ROLE = {
    "analyst": {"customers_from_state", "total_revenue_this_month", "high_value_inactive_customers", "top5_categories_growth", "mrr_rolling_avg"},
    "admin": {"*"},
}
RATE_LIMIT, WINDOW_SEC = 30, 60
bucket: Dict[str, deque] = defaultdict(deque)

# ---------------- Caching ----------------
class LRU:
    def __init__(self, cap=256):
        self.cap, self.store, self.order = cap, {}, deque()
    def _touch(self, k):
        try: self.order.remove(k)
        except ValueError: pass
        self.order.appendleft(k)
        if len(self.order) > self.cap:
            old = self.order.pop(); self.store.pop(old, None)
    def get(self, k): return self.store.get(k)
    def set(self, k,v): self.store[k]=v; self._touch(k)

parse_cache, result_cache = LRU(512), LRU(128)

# ---------------- App & DB Engines ----------------
app = FastAPI(title="Enterprise Multi-DB NL Query Engine", version="0.3")

# 👇 Add CORS so frontend (5500) can talk to backend (8000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # Hackathon safe: allow all
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

pg_engine: Engine = sqlalchemy.create_engine(PG_DSN, pool_pre_ping=True)
mysql_engine: Engine = sqlalchemy.create_engine(MYSQL_DSN, pool_pre_ping=True)
sqlite_engine: Engine = sqlalchemy.create_engine(SQLITE_DSN, pool_pre_ping=True)
mongo_client, mongo_db = MongoClient(MONGO_DSN), MongoClient(MONGO_DSN)[MONGO_DB]

# Ensure SQLite audit table
with sqlite_engine.begin() as conn:
    conn.execute(sql("""
        CREATE TABLE IF NOT EXISTS query_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT, user TEXT, role TEXT, intent TEXT,
            text TEXT, sql_snippet TEXT, target_db TEXT,
            success INTEGER, error TEXT, rowcount INTEGER,
            duration_ms INTEGER, schema_version TEXT
        );
    """))

# ---------------- Models ----------------
class QueryRequest(BaseModel):
    text: str = Field(..., description="Natural language query")
    user: str = Field("demo_user")
    dry_run: bool = False

class QueryResponse(BaseModel):
    intent: str; confidence: float; clarification_needed: bool; explanation: str
    sql: Optional[str] = None; target_db: Optional[str] = None
    rows: Optional[List[Dict[str, Any]]] = None; rowcount: Optional[int] = None
    duration_ms: Optional[int] = None; schema_version: str

# ---------------- Middleware ----------------
@app.middleware("http")
async def limit_and_audit(request: Request, call_next):
    if request.url.path.startswith("/query"):
        try: body = await request.json(); user = body.get("user","demo_user")
        except Exception: user = "demo_user"
        now = time.time(); q = bucket[user]
        while q and now-q[0]>WINDOW_SEC: q.popleft()
        if len(q)>=RATE_LIMIT: return JSONResponse(status_code=429, content={"error":"Rate limit exceeded"})
        q.append(now)
    return await call_next(request)

# ---------------- Schema Registry ----------------
schema_registry = {"version":"v1","snap":{}}
@app.get("/schema")
def schema_snapshot():
    snap={}
    with mysql_engine.connect() as c:
        rs = c.execute(sql("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = DATABASE() ORDER BY table_name, ordinal_position"))
        snap["mysql"]=[dict(r._mapping) for r in rs]
    with sqlite_engine.connect() as c:
        rs = c.execute(sql("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"))
        snap["sqlite"]=[dict(r._mapping) for r in rs]
    snap["mongo"]=mongo_db.list_collection_names()
    changed=json.dumps(snap,sort_keys=True)!=json.dumps(schema_registry["snap"],sort_keys=True)
    if changed: schema_registry["version"]=f"v{int(schema_registry['version'][1:])+1}"; schema_registry["snap"]=snap
    return {"schema_version":schema_registry["version"],"changed":changed,"schema":snap}

# ---------------- Endpoints ----------------
@app.get("/") 
def root(): return {"message":"API is running. Try /health, /schema, /audit, /query"}

@app.get("/health")
def health():
    try:
        with mysql_engine.connect() as c: c.execute(sql("SELECT 1"))
        with sqlite_engine.connect() as c: c.execute(sql("SELECT 1"))
        mongo_db.command("ping"); return {"ok":True}
    except Exception as e: return {"ok":False,"error":str(e)}

@app.get("/audit")
def audit(limit:int=50):
    with sqlite_engine.connect() as c:
        rs = c.execute(sql("SELECT * FROM query_history ORDER BY id DESC LIMIT :n"),{"n":limit})
        return {"items":[dict(r._mapping) for r in rs]}

@app.post("/query", response_model=QueryResponse)
def query(req:QueryRequest):
    t0=time.time()
    intent,sql_text,target_db,conf,need_clarify,params=parse_nl_query(req.text)
    if not intent:
        return QueryResponse(intent="unknown",confidence=conf,clarification_needed=need_clarify,
            explanation="Could not determine intent. Suggestions: "+", ".join(params.get("suggestions",[])),
            schema_version=schema_registry["version"])
    rows,rowcount,success,error=[],0,True,None
    if not req.dry_run:
        try:
            if target_db=="postgresql":
                with pg_engine.connect() as c: rs=c.execute(sqlalchemy.text(sql_text),params); rows=[dict(r._mapping) for r in rs]; rowcount=len(rows)
            elif target_db=="mysql":
                with mysql_engine.connect() as c: rs=c.execute(sqlalchemy.text(sql_text),params); rows=[dict(r._mapping) for r in rs]; rowcount=len(rows)
            elif target_db=="sqlite":
                with sqlite_engine.connect() as c: rs=c.execute(sqlalchemy.text(sql_text),params); rows=[dict(r._mapping) for r in rs]; rowcount=len(rows)
            elif target_db=="mongo":
                rows=list(mongo_db.customers.find(params)); rowcount=len(rows)
        except Exception as e: success=False; error=str(e)
    duration_ms=int((time.time()-t0)*1000)
    with sqlite_engine.begin() as conn:
        conn.execute(sqlalchemy.text("""
            INSERT INTO query_history
            (ts,user,role,intent,text,sql_snippet,target_db,success,error,rowcount,duration_ms,schema_version)
            VALUES (:ts,:user,:role,:intent,:text,:sql,:db,:success,:error,:rowcount,:duration,:schema_version)
        """),{"ts":dt.datetime.utcnow().isoformat(),"user":req.user,"role":ROLE_OF_USER[req.user],
            "intent":intent,"text":req.text,"sql":sql_text,"db":target_db,
            "success":1 if success else 0,"error":error,"rowcount":rowcount,"duration":duration_ms,
            "schema_version":schema_registry["version"]})
    return QueryResponse(intent=intent,confidence=conf,clarification_needed=need_clarify,
        explanation=params.get("explain",f"Matched intent: {intent}"),
        sql=sql_text,target_db=target_db,rows=rows,rowcount=rowcount,
        duration_ms=duration_ms,schema_version=schema_registry["version"])
