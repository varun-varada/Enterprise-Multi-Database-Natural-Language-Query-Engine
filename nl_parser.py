import re
from typing import Optional, Tuple

# ---------------- Intent patterns ----------------
INTENT_PATTERNS = {
    # -------- Tier 1 --------
    "customers_from_state": {
        "pattern": r"customers.*from\s+(?P<state>[A-Za-z]+)",
        "sql": "SELECT * FROM customers WHERE state = :state",
        "target_db": "postgresql",
        "explain": "Detected keyword 'customers from <state>' → fetch customers by state."
    },
    "total_revenue_this_month": {
        "pattern": r"(total\s+revenue.*this\s+month)",
        "sql": """
            SELECT SUM(amount) AS total_revenue
            FROM orders
            WHERE DATE_TRUNC('month', order_date) = DATE_TRUNC('month', CURRENT_DATE)
        """,
        "target_db": "postgresql",
        "explain": "Matched phrase 'total revenue this month' → aggregate monthly orders."
    },

    # -------- Tier 2 --------
    "high_value_inactive_customers": {
        "pattern": r"(high\s+value.*inactive\s+customers|customers.*orders.*1000.*6\s+months)",
        "sql": """
            SELECT c.id, c.name, SUM(o.amount) AS total_spent
            FROM customers c
            JOIN orders o ON c.id = o.customer_id
            WHERE o.order_date >= (CURRENT_DATE - INTERVAL '6 months')
            GROUP BY c.id, c.name
            HAVING SUM(o.amount) > 1000
            EXCEPT
            SELECT c.id, c.name, SUM(o.amount) AS total_spent
            FROM customers c
            JOIN orders o ON c.id = o.customer_id
            WHERE o.order_date >= (CURRENT_DATE - INTERVAL '30 days')
            GROUP BY c.id, c.name;
        """,
        "target_db": "postgresql",
        "explain": "Look for customers who spent >1000 in last 6 months but no orders in last 30 days."
    },
    "top5_categories_growth": {
        "pattern": r"(top\s*5.*categories.*growth|categories.*last\s+quarter)",
        "sql": """
            WITH current_q AS (
                SELECT p.category_id, SUM(o.amount) AS revenue
                FROM orders o
                JOIN products p ON o.product_id = p.id
                WHERE DATE_TRUNC('quarter', o.order_date) = DATE_TRUNC('quarter', CURRENT_DATE)
                GROUP BY p.category_id
            ),
            prev_q AS (
                SELECT p.category_id, SUM(o.amount) AS revenue
                FROM orders o
                JOIN products p ON o.product_id = p.id
                WHERE DATE_TRUNC('quarter', o.order_date) = DATE_TRUNC('quarter', CURRENT_DATE - INTERVAL '3 months')
                GROUP BY p.category_id
            )
            SELECT c.category_id, (cq.revenue - pq.revenue) AS growth
            FROM current_q cq
            JOIN prev_q pq ON cq.category_id = pq.category_id
            JOIN categories c ON c.id = cq.category_id
            ORDER BY growth DESC
            LIMIT 5;
        """,
        "target_db": "postgresql",
        "explain": "Compare revenue this quarter vs last quarter → Top 5 growth categories."
    },

    # -------- Tier 3 --------
    "mrr_rolling_avg": {
        "pattern": r"(rolling\s+avg.*mrr|average.*revenue.*3\s+months)",
        "sql": """
            SELECT segment, 
                   DATE_TRUNC('month', order_date) AS month,
                   AVG(SUM(amount)) OVER (
                       PARTITION BY segment 
                       ORDER BY DATE_TRUNC('month', order_date) 
                       ROWS BETWEEN 2 PRECEDING AND CURRENT ROW
                   ) AS rolling_avg_mrr
            FROM orders o
            JOIN customer_segments s ON o.customer_id = s.customer_id
            GROUP BY segment, DATE_TRUNC('month', order_date)
            ORDER BY segment, month;
        """,
        "target_db": "postgresql",
        "explain": "Compute rolling 3-month average MRR per segment."
    },
}


# ---------------- Parser ----------------
def parse_nl_query(text: str) -> Tuple[Optional[str], Optional[str], Optional[str], float, bool, dict]:
    """
    Parse NL query into (intent, sql, target_db, confidence, clarification_needed, params)
    """
    text_lower = text.lower()
    for intent, rule in INTENT_PATTERNS.items():
        match = re.search(rule["pattern"], text_lower)
        if match:
            params = match.groupdict()
            return (
                intent,
                rule["sql"],
                rule["target_db"],
                0.95,
                False,
                params | {"explain": rule.get("explain", "")}
            )

    # If no match → clarification
    suggestions = []
    if "revenue" in text_lower:
        suggestions.append("total_revenue_this_month")
    if "customers" in text_lower:
        suggestions.append("customers_from_state")

    return None, None, None, 0.4, True, {"suggestions": suggestions, "explain": "No exact intent matched."}
