import requests

BASE = "http://127.0.0.1:8000"   # FastAPI default host/port

def run():
    print("🚀 NL→SQL Client for Multi-DB Engine")
    print("Type 'exit' to quit.\n")

    while True:
        q = input("NL Query > ").strip()
        if q.lower() in {"exit", "quit"}:
            break

        payload = {"text": q, "user": "demo_user", "dry_run": False}
        try:
            resp = requests.post(f"{BASE}/query", json=payload, timeout=30)
            if resp.status_code == 200:
                data = resp.json()
                print("\n--- Result ---")
                print(f"Intent: {data['intent']}")
                print(f"Confidence: {data['confidence']}")
                print(f"Explanation: {data['explanation']}")
                print(f"Target DB: {data.get('target_db')}")
                print(f"SQL: {data.get('sql')}")
                print(f"Rows returned: {data.get('rowcount')}")
                if data.get("rows"):
                    print("Sample Rows:", data["rows"][:2])
            else:
                print("❌ Error:", resp.status_code, resp.text)
        except Exception as e:
            print("⚠️ Request failed:", e)

if __name__ == "__main__":
    run()
