"""Read-side queries for the dashboard. All aggregation is SQL (json_each over the
JSON columns, decision.md D25); this module only shapes rows into plain dicts so the
same data feeds both the HTML pages and the JSON API.
"""
import json

SENTIMENTS = ["positive", "mixed", "neutral", "negative"]
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
TOPIC_LABELS = {
    "product_overall": "Product overall", "product_quality": "Product quality",
    "product_usability": "Ease of use", "delivery": "Delivery", "packaging": "Packaging",
    "support_experience": "Support", "value_for_money": "Value for money", "other": "Other",
}
OUTCOME_LABELS = {
    "completed": "Completed", "customer_busy": "Busy - callback", "customer_declined": "Declined",
    "wrong_person": "Wrong person", "customer_requested_end": "Ended by customer",
    "no_response": "No response", "customer_hung_up": "Hung up", "time_limit": "Time limit",
    "technical_failure": "Technical failure",
}


def _scalar(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


def overview(conn) -> dict:
    total = _scalar(conn, "SELECT COUNT(*) FROM calls")
    with_feedback = _scalar(conn, "SELECT COUNT(*) FROM feedback WHERE feedback_depth != 'none'")
    rating_avg, rating_n = conn.execute(
        "SELECT AVG(overall_rating), COUNT(overall_rating) FROM feedback").fetchone()
    sentiment = dict(conn.execute(
        "SELECT overall_sentiment, COUNT(*) FROM feedback GROUP BY 1").fetchall())
    recommend = dict(conn.execute(
        "SELECT would_recommend, COUNT(*) FROM feedback GROUP BY 1").fetchall())
    asked = sum(v for k, v in recommend.items() if k != "not_asked")
    return {
        "calls": total,
        "with_feedback": with_feedback,
        "feedback_rate": round(100 * with_feedback / total) if total else 0,
        "rating_avg": round(rating_avg, 1) if rating_avg is not None else None,
        "rating_n": rating_n,
        "sentiment": {s: sentiment.get(s, 0) for s in SENTIMENTS + ["unknown"]},
        "recommend": recommend,
        "recommend_yes_pct": round(100 * recommend.get("yes", 0) / asked) if asked else None,
        "recommend_asked": asked,
        "follow_ups": _scalar(conn, "SELECT COUNT(*) FROM feedback WHERE follow_up_needed = 1"),
        "open_escalations": _scalar(conn, "SELECT COUNT(*) FROM escalations WHERE status = 'open'"),
        "pending_callbacks": _scalar(
            conn, "SELECT COUNT(*) FROM calls WHERE callback_time IS NOT NULL"),
        "extraction": dict(conn.execute(
            "SELECT extraction_status, COUNT(*) FROM calls GROUP BY 1").fetchall()),
        "dropped_quotes": _scalar(conn, "SELECT COALESCE(SUM(dropped_quotes), 0) FROM feedback"),
        "is_demo": _scalar(conn, "SELECT COUNT(*) FROM feedback WHERE model = 'demo'") > 0,
    }


def outcomes(conn) -> list[dict]:
    rows = conn.execute("SELECT outcome, COUNT(*) n FROM calls GROUP BY 1 ORDER BY n DESC").fetchall()
    return [{"key": r["outcome"], "label": OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "Unknown"),
             "n": r["n"]} for r in rows]


def topic_sentiment(conn) -> list[dict]:
    """Per topic: negative / neutral+mixed / positive counts, for a diverging stacked bar."""
    rows = conn.execute("""
        SELECT json_extract(t.value, '$.topic') AS topic,
               json_extract(t.value, '$.sentiment') AS sentiment, COUNT(*) AS n
        FROM feedback f, json_each(f.topics) t GROUP BY 1, 2""").fetchall()
    by_topic: dict[str, dict] = {}
    for r in rows:
        d = by_topic.setdefault(r["topic"], {"topic": r["topic"],
                                             "label": TOPIC_LABELS.get(r["topic"], r["topic"]),
                                             "positive": 0, "neutral": 0, "mixed": 0, "negative": 0})
        d[r["sentiment"]] = r["n"]
    out = list(by_topic.values())
    for d in out:
        d["total"] = d["positive"] + d["neutral"] + d["mixed"] + d["negative"]
        d["middle"] = d["neutral"] + d["mixed"]
    return sorted(out, key=lambda d: -d["total"])


def issue_categories(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT json_extract(i.value, '$.category') AS category,
               SUM(json_extract(i.value, '$.resolved') = 0) AS open,
               SUM(json_extract(i.value, '$.severity') = 'high'
                   AND json_extract(i.value, '$.resolved') = 0) AS high,
               COUNT(*) AS total
        FROM feedback f, json_each(f.issues) i GROUP BY 1 ORDER BY open DESC, total DESC""").fetchall()
    return [dict(r, label=(r["category"] or "other").replace("_", " ").capitalize()) for r in rows]


def open_issues(conn, limit: int = 10) -> list[dict]:
    rows = conn.execute("""
        SELECT c.id AS call_id, cu.name, cu.product, c.created_at,
               json_extract(i.value, '$.description') AS description,
               json_extract(i.value, '$.category') AS category,
               json_extract(i.value, '$.severity') AS severity
        FROM feedback f JOIN calls c ON c.id = f.call_id JOIN customers cu ON cu.id = c.customer_id,
             json_each(f.issues) i
        WHERE json_extract(i.value, '$.resolved') = 0""").fetchall()
    issues = sorted((dict(r) for r in rows),
                    key=lambda r: (SEVERITY_ORDER.get(r["severity"], 3), r["created_at"]))
    return issues[:limit]


def recent_calls(conn, limit: int = 100) -> list[dict]:
    rows = conn.execute("""
        SELECT c.id, c.created_at, c.channel, c.duration_s, c.outcome, c.callback_time,
               c.extraction_status, cu.name, cu.product,
               f.overall_sentiment, f.overall_rating, f.summary, f.follow_up_needed
        FROM calls c JOIN customers cu ON cu.id = c.customer_id
        LEFT JOIN feedback f ON f.call_id = c.id
        ORDER BY c.created_at DESC, c.id DESC LIMIT ?""", (limit,)).fetchall()
    return [dict(r, outcome_label=OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "-")) for r in rows]


def call_detail(conn, call_id: str) -> dict | None:
    row = conn.execute("""
        SELECT c.*, cu.name, cu.product, cu.phone, cu.delivery_note
        FROM calls c JOIN customers cu ON cu.id = c.customer_id WHERE c.id = ?""",
                       (call_id,)).fetchone()
    if row is None:
        return None
    call = dict(row)
    call["turns"] = json.loads(call["turns"])
    call["outcome_label"] = OUTCOME_LABELS.get(call["outcome"], call["outcome"] or "-")
    fb = conn.execute("SELECT * FROM feedback WHERE call_id = ?", (call_id,)).fetchone()
    if fb:
        fb = dict(fb)
        for k in ("topics", "issues", "suggestions", "languages"):
            fb[k] = json.loads(fb[k])
        for t in fb["topics"]:
            t["label"] = TOPIC_LABELS.get(t["topic"], t["topic"])
    call["feedback"] = fb
    call["escalations"] = [dict(r) for r in conn.execute(
        "SELECT * FROM escalations WHERE call_id = ? ORDER BY created_at", (call_id,))]
    return call


def escalations(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("""
        SELECT e.*, cu.name, cu.phone, cu.product FROM escalations e
        JOIN calls c ON c.id = e.call_id JOIN customers cu ON cu.id = c.customer_id
        ORDER BY e.status = 'open' DESC, e.severity = 'urgent' DESC, e.created_at DESC""")]


def callbacks(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("""
        SELECT c.id AS call_id, c.created_at, c.callback_time, cu.name, cu.phone
        FROM calls c JOIN customers cu ON cu.id = c.customer_id
        WHERE c.callback_time IS NOT NULL ORDER BY c.created_at DESC""")]


def resolve_escalation(conn, ticket: str) -> bool:
    cur = conn.execute("UPDATE escalations SET status = 'resolved' WHERE ticket = ? AND status = 'open'",
                       (ticket,))
    return cur.rowcount == 1
