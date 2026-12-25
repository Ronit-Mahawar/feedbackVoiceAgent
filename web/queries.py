"""Read-side queries for the dashboard. All aggregation is SQL (one row per element of
the JSON columns, decision.md D25); this module only shapes rows into plain dicts so the
same data feeds both the HTML pages and the JSON API. The JSON helpers write the SQL for
SQLite or Postgres (D45).

Every query takes an optional scope (D37): {"campaign": id, "version": n, "owner": email}.
An empty scope means all calls. With "owner" (D53), only that workspace's campaigns count: the
JSON API always sets it; the local HTML pages (127.0.0.1, no login) don't. Topic ids come from each campaign version, so labels are looked up there.
"""
import json

from db.database import json_false, json_get, json_rows

SENTIMENTS = ["positive", "mixed", "neutral", "negative"]
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
# Topic ids from before campaigns (D37); old feedback rows still use them.
LEGACY_TOPIC_LABELS = {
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


def _scope(scope: dict | None, alias: str = "c") -> tuple[str, list]:
    """SQL condition (always safe to AND onto a WHERE) restricting calls to a campaign/version."""
    scope = scope or {}
    sql, args = "1=1", []
    if scope.get("owner") is not None:
        sql += f" AND {alias}.campaign_id IN (SELECT id FROM campaigns WHERE owner = ?)"
        args.append(scope["owner"])
    if scope.get("campaign"):
        sql += f" AND {alias}.campaign_id = ?"
        args.append(scope["campaign"])
        if scope.get("version"):
            sql += f" AND {alias}.campaign_version = ?"
            args.append(scope["version"])
    if scope.get("since") and alias == "c":  # a date range (D70): calls only, never campaign versions
        sql += f" AND {alias}.created_at >= ?"
        args.append(scope["since"])
    return sql, args


def is_demo(conn) -> bool:
    """Whether the sample data is loaded (one query; /api/me used to run the whole overview)."""
    return _scalar(conn, "SELECT COUNT(*) FROM feedback WHERE model = 'demo'") > 0


def setup_status(conn, owner: str) -> dict:
    """What a workspace has set up so far, for the getting-started steps (D70). One query."""
    row = conn.execute("""
        SELECT (SELECT COUNT(*) FROM campaigns WHERE owner = ?),
               (SELECT COUNT(*) FROM products p WHERE p.owner = ? AND p.facts IS NOT NULL),  -- D72
               (SELECT COUNT(*) FROM customers u JOIN campaigns k ON k.id = u.campaign_id
                 WHERE k.owner = ? AND u.consented = 1),
               (SELECT COUNT(*) FROM calls c JOIN campaigns k ON k.id = c.campaign_id WHERE k.owner = ?),
               (SELECT COUNT(*) FROM feedback WHERE model = 'demo')""",
                       (owner, owner, owner, owner)).fetchone()
    return {"campaigns": row[0], "product_info": row[1] > 0, "customers": row[2], "calls": row[3],
            "demo": row[4] > 0}  # whether the sample data is loaded, in the same round trip (D71)


def search_calls(conn, scope: dict | None = None, *, outcome: str | None = None, sentiment: str | None = None,
                 status: str | None = None, text: str | None = None, limit: int = 50, offset: int = 0) -> dict:
    """The Calls page (D70): filtered, newest first, one page at a time, with the total count."""
    w, a = _scope(scope)
    if outcome:
        w += " AND c.outcome = ?"
        a.append(outcome)
    if sentiment:
        w += " AND f.overall_sentiment = ?"
        a.append(sentiment)
    if status:
        w += " AND c.extraction_status = ?"
        a.append(status)
    if text:
        w += " AND (LOWER(cu.name) LIKE ? OR cu.phone LIKE ? OR LOWER(COALESCE(cu.product, '')) LIKE ?" \
             " OR LOWER(COALESCE(f.summary, '')) LIKE ?)"
        like = f"%{text.lower()}%"
        a += [like, f"%{text}%", like, like]
    base = f"""FROM calls c JOIN customers cu ON cu.id = c.customer_id
               LEFT JOIN feedback f ON f.call_id = c.id WHERE {w}"""
    # The page and the total in one round trip (D71): COUNT(*) OVER () is the count before LIMIT.
    rows = conn.execute(f"""
        SELECT c.id, c.created_at, c.channel, c.duration_s, c.outcome, c.callback_time, c.customer_id,
               c.extraction_status, c.extraction_error, c.campaign_id, c.campaign_version,
               cu.name, cu.phone, cu.product, f.overall_sentiment, f.overall_rating, f.summary,
               f.follow_up_needed, f.feedback_depth, f.topics, COUNT(*) OVER () AS total_rows
        {base} ORDER BY c.created_at DESC, c.id DESC LIMIT ? OFFSET ?""", (*a, limit, offset)).fetchall()
    calls = []
    for r in rows:
        r = dict(r, outcome_label=OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "-"))
        r["topics"] = json.loads(r["topics"]) if r.get("topics") else []
        calls.append(r)
    if calls:
        total = calls[0]["total_rows"]
        for c in calls:
            del c["total_rows"]
    else:  # past the last page (or nothing at all): count separately
        total = _scalar(conn, f"SELECT COUNT(*) {base}", *a) if offset else 0
    return {"calls": calls, "total": total}


def calls_per_day(conn, scope: dict | None = None) -> list[dict]:
    """Calls, and calls with feedback, per day (D70), for the overview's trend chart."""
    w, a = _scope(scope)
    return [dict(r) for r in conn.execute(f"""
        SELECT substr(c.created_at, 1, 10) AS day, COUNT(*) AS calls,
               SUM(CASE WHEN f.feedback_depth IS NOT NULL AND f.feedback_depth != 'none' THEN 1 ELSE 0 END) AS feedback
        FROM calls c LEFT JOIN feedback f ON f.call_id = c.id WHERE {w}
        GROUP BY substr(c.created_at, 1, 10) ORDER BY day""", a)]


def topic_labels(conn, scope: dict | None = None) -> dict:
    """Topic id -> name from the campaign versions in scope (the newest name wins)."""
    labels = dict(LEGACY_TOPIC_LABELS)
    sql, args = _scope(scope, "v")
    sql = sql.replace("v.campaign_version", "v.version")
    for r in conn.execute(f"SELECT topics FROM campaign_versions v WHERE {sql} ORDER BY version", args):
        labels.update({t["id"]: t["name"] for t in json.loads(r["topics"])})
    return labels


EXTRACTION_STATUSES = ["done", "skipped", "failed", "pending"]
RECOMMEND = ["yes", "no", "maybe", "not_asked"]


def overview(conn, scope: dict | None = None) -> dict:
    """The overview's numbers in one round trip (D71): it used to be 11 queries, each a round
    trip to the database (about 100 ms each from India to Neon in Singapore)."""
    w, a = _scope(scope)
    sent = SENTIMENTS + ["unknown"]
    cols = [
        "(SELECT COUNT(*) FROM cs) AS calls",
        "(SELECT COUNT(*) FROM cs WHERE callback_time IS NOT NULL) AS pending_callbacks",
        "(SELECT COUNT(*) FROM escalations e WHERE e.status = 'open' AND e.call_id IN (SELECT id FROM cs))"
        " AS open_escalations",
        "(SELECT COUNT(*) FROM fb WHERE feedback_depth != 'none') AS with_feedback",
        "(SELECT AVG(overall_rating) FROM fb) AS rating_avg",
        "(SELECT COUNT(overall_rating) FROM fb) AS rating_n",
        "(SELECT COUNT(*) FROM fb WHERE follow_up_needed = 1) AS follow_ups",
        "(SELECT COALESCE(SUM(dropped_quotes), 0) FROM fb) AS dropped_quotes",
        "(SELECT COUNT(*) FROM feedback WHERE model = 'demo') AS demo",
        *[f"(SELECT COUNT(*) FROM cs WHERE extraction_status = '{x}') AS ex_{x}" for x in EXTRACTION_STATUSES],
        *[f"(SELECT COUNT(*) FROM fb WHERE overall_sentiment = '{x}') AS s_{x}" for x in sent],
        *[f"(SELECT COUNT(*) FROM fb WHERE would_recommend = '{x}') AS r_{x}" for x in RECOMMEND],
    ]
    r = dict(conn.execute(f"""
        WITH cs AS (SELECT c.id, c.callback_time, c.extraction_status FROM calls c WHERE {w}),
             fb AS (SELECT * FROM feedback WHERE call_id IN (SELECT id FROM cs))
        SELECT {", ".join(cols)}""", a).fetchone())
    total, with_feedback = r["calls"], r["with_feedback"]
    recommend = {x: r[f"r_{x}"] for x in RECOMMEND if r[f"r_{x}"]}
    asked = sum(v for k, v in recommend.items() if k != "not_asked")
    return {
        "calls": total,
        "with_feedback": with_feedback,
        "feedback_rate": round(100 * with_feedback / total) if total else 0,
        "rating_avg": round(float(r["rating_avg"]), 1) if r["rating_avg"] is not None else None,
        "rating_n": r["rating_n"],
        "sentiment": {x: r[f"s_{x}"] for x in sent},
        "recommend": recommend,
        "recommend_yes_pct": round(100 * recommend.get("yes", 0) / asked) if asked else None,
        "recommend_asked": asked,
        "follow_ups": r["follow_ups"],
        "open_escalations": r["open_escalations"],
        "pending_callbacks": r["pending_callbacks"],
        "extraction": {x: r[f"ex_{x}"] for x in EXTRACTION_STATUSES if r[f"ex_{x}"]},
        "dropped_quotes": int(r["dropped_quotes"] or 0),
        "is_demo": r["demo"] > 0,
    }


def outcomes(conn, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    rows = conn.execute(f"SELECT outcome, COUNT(*) n FROM calls c WHERE {w} GROUP BY 1 ORDER BY n DESC, outcome",
                        a).fetchall()
    return [{"key": r["outcome"], "label": OUTCOME_LABELS.get(r["outcome"], r["outcome"] or "Unknown"),
             "n": r["n"]} for r in rows]


def topic_sentiment(conn, scope: dict | None = None) -> list[dict]:
    """Per topic: negative / neutral+mixed / positive counts, for a diverging stacked bar."""
    w, a = _scope(scope)
    labels = topic_labels(conn, scope)
    rows = conn.execute(f"""
        SELECT {json_get(conn, 't', 'topic')} AS topic,
               {json_get(conn, 't', 'sentiment')} AS sentiment, COUNT(*) AS n
        FROM feedback f JOIN calls c ON c.id = f.call_id, {json_rows(conn, 'f.topics', 't')}
        WHERE {w} GROUP BY 1, 2""", a).fetchall()
    by_topic: dict[str, dict] = {}
    for r in rows:
        d = by_topic.setdefault(r["topic"], {"topic": r["topic"],
                                             "label": labels.get(r["topic"], r["topic"]),
                                             "positive": 0, "neutral": 0, "mixed": 0, "negative": 0})
        d[r["sentiment"]] = r["n"]
    out = list(by_topic.values())
    for d in out:
        d["total"] = d["positive"] + d["neutral"] + d["mixed"] + d["negative"]
        d["middle"] = d["neutral"] + d["mixed"]
    return sorted(out, key=lambda d: (-d["total"], d["topic"] or ""))


def _issue_group(conn) -> str:
    """Issues carry the campaign topic since D37; older rows have a fixed category instead."""
    return f"COALESCE({json_get(conn, 'i', 'topic')}, {json_get(conn, 'i', 'category')}, 'other')"


def issue_categories(conn, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    labels = topic_labels(conn, scope)
    rows = conn.execute(f"""
        SELECT {_issue_group(conn)} AS category,
               SUM(CASE WHEN {json_false(conn, 'i', 'resolved')} THEN 1 ELSE 0 END) AS open,
               SUM(CASE WHEN {json_get(conn, 'i', 'severity')} = 'high'
                         AND {json_false(conn, 'i', 'resolved')} THEN 1 ELSE 0 END) AS high,
               COUNT(*) AS total
        FROM feedback f JOIN calls c ON c.id = f.call_id, {json_rows(conn, 'f.issues', 'i')}
        WHERE {w} GROUP BY 1 ORDER BY open DESC, total DESC, category""", a).fetchall()
    return [dict(r, label=labels.get(r["category"], r["category"].replace("_", " ").capitalize()))
            for r in rows]


def open_issues(conn, limit: int = 10, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    labels = topic_labels(conn, scope)
    rows = conn.execute(f"""
        SELECT c.id AS call_id, cu.name, cu.product, c.created_at,
               {json_get(conn, 'i', 'description')} AS description,
               {_issue_group(conn)} AS category,
               {json_get(conn, 'i', 'severity')} AS severity
        FROM feedback f JOIN calls c ON c.id = f.call_id JOIN customers cu ON cu.id = c.customer_id,
             {json_rows(conn, 'f.issues', 'i')}
        WHERE {w} AND {json_false(conn, 'i', 'resolved')}""", a).fetchall()
    issues = sorted((dict(r, category_label=labels.get(r["category"], r["category"].replace("_", " ").capitalize()))
                     for r in rows),
                    key=lambda r: (SEVERITY_ORDER.get(r["severity"], 3), r["created_at"], r["description"] or ""))
    return issues[:limit]


def recent_calls(conn, limit: int = 100, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    rows = conn.execute(f"""
        SELECT c.id, c.created_at, c.channel, c.duration_s, c.outcome, c.callback_time,
               c.extraction_status, c.campaign_id, c.campaign_version, cu.name, cu.product,
               f.overall_sentiment, f.overall_rating, f.summary, f.follow_up_needed
        FROM calls c JOIN customers cu ON cu.id = c.customer_id
        LEFT JOIN feedback f ON f.call_id = c.id
        WHERE {w}
        ORDER BY c.created_at DESC, c.id DESC LIMIT ?""", (*a, limit)).fetchall()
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
    call["context"] = json.loads(call["context"]) if call.get("context") else None  # what the agent knew (D72)
    call["outcome_label"] = OUTCOME_LABELS.get(call["outcome"], call["outcome"] or "-")
    fb = conn.execute("SELECT * FROM feedback WHERE call_id = ?", (call_id,)).fetchone()
    if fb:
        fb = dict(fb)
        for k in ("topics", "issues", "suggestions", "languages", "triggers_hit"):
            fb[k] = json.loads(fb[k])
        labels = topic_labels(conn, {"campaign": call["campaign_id"], "version": call["campaign_version"]})
        for t in fb["topics"]:
            t["label"] = labels.get(t["topic"], t["topic"])
    call["feedback"] = fb
    call["escalations"] = [dict(r) for r in conn.execute(
        "SELECT * FROM escalations WHERE call_id = ? ORDER BY created_at", (call_id,))]
    return call


def escalations(conn, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    return [dict(r) for r in conn.execute(f"""
        SELECT e.*, cu.name, cu.phone, cu.product, c.campaign_id FROM escalations e
        JOIN calls c ON c.id = e.call_id JOIN customers cu ON cu.id = c.customer_id
        WHERE {w}
        ORDER BY e.status = 'open' DESC, e.severity = 'urgent' DESC, e.created_at DESC""", a)]


def callbacks(conn, scope: dict | None = None) -> list[dict]:
    w, a = _scope(scope)
    return [dict(r) for r in conn.execute(f"""
        SELECT c.id AS call_id, c.created_at, c.callback_time, cu.name, cu.phone
        FROM calls c JOIN customers cu ON cu.id = c.customer_id
        WHERE {w} AND c.callback_time IS NOT NULL ORDER BY c.created_at DESC""", a)]


def resolve_escalation(conn, ticket: str) -> bool:
    cur = conn.execute("UPDATE escalations SET status = 'resolved' WHERE ticket = ? AND status = 'open'",
                       (ticket,))
    return cur.rowcount == 1
