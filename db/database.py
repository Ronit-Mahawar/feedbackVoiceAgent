"""SQLite data layer (decision.md D8, D25).

Plain `sqlite3` + SQL, no ORM: 6 tables, a handful of queries, and every query is
visible in this file. Swapping to Postgres later means changing this module only.

Tables:
    campaigns          - what a business is running calls for (D37)
    campaign_versions  - a campaign's topics and escalation triggers; rows are never edited
    customers    - who we may call (seeded from data/customers.json), each in one campaign
    calls        - one row per call: outcome, transcript, extraction status
    feedback     - structured feedback extracted from a call (1:1 with calls)
    escalations  - tickets raised during a call (live) or by the post-call check (post_call)
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import campaigns as cmp

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "feedback.db"
SEED_FILE = ROOT / "data" / "customers.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id          TEXT PRIMARY KEY,                -- slug, e.g. acme-feedback
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS campaign_versions (
    campaign_id TEXT NOT NULL REFERENCES campaigns(id),
    version     INTEGER NOT NULL,
    company     TEXT NOT NULL,
    agent_name  TEXT NOT NULL,
    topics      TEXT NOT NULL,                   -- JSON [{id, name, learn}]
    triggers    TEXT NOT NULL,                   -- JSON [{id, when, severity}]
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (campaign_id, version)
);

CREATE TABLE IF NOT EXISTS customers (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    phone          TEXT NOT NULL,
    consented      INTEGER NOT NULL DEFAULT 0,
    product        TEXT,
    order_date     TEXT,
    delivered_date TEXT,
    delivery_note  TEXT,
    past_tickets   TEXT NOT NULL DEFAULT '[]',   -- JSON list
    language_hint  TEXT,
    campaign_id    TEXT REFERENCES campaigns(id)
);

CREATE TABLE IF NOT EXISTS calls (
    id                TEXT PRIMARY KEY,           -- e.g. 20261125-182950 (dir name under calls/)
    customer_id       TEXT NOT NULL REFERENCES customers(id),
    channel           TEXT NOT NULL,              -- webrtc | text | twilio
    duration_s        INTEGER,
    outcome           TEXT,                       -- completed | customer_busy | no_response | ...
    callback_time     TEXT,                       -- customer's own words, e.g. "kal shaam 6 baje"
    turns             TEXT NOT NULL,              -- JSON: normalized [{speaker, text}]
    extraction_status TEXT NOT NULL DEFAULT 'pending',  -- pending | done | skipped | failed
    extraction_error  TEXT,
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    campaign_id       TEXT REFERENCES campaigns(id),
    campaign_version  INTEGER                     -- the version the agent was given (D37)
);

CREATE TABLE IF NOT EXISTS feedback (
    call_id           TEXT PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE,
    feedback_depth    TEXT NOT NULL,              -- full | partial | none
    overall_sentiment TEXT NOT NULL,
    overall_rating    INTEGER,                    -- only if the customer said a number
    would_recommend   TEXT NOT NULL,
    summary           TEXT NOT NULL,
    topics            TEXT NOT NULL,              -- JSON list of TopicFeedback
    issues            TEXT NOT NULL,              -- JSON list of Issue
    suggestions       TEXT NOT NULL,              -- JSON list of str
    languages         TEXT NOT NULL,              -- JSON list
    follow_up_needed  INTEGER NOT NULL,
    follow_up_reason  TEXT,
    dropped_quotes    INTEGER NOT NULL DEFAULT 0, -- quotes removed because not in transcript
    model             TEXT NOT NULL,
    extracted_at      TEXT NOT NULL DEFAULT (datetime('now')),
    triggers_hit      TEXT NOT NULL DEFAULT '[]'  -- JSON: escalation triggers the customer's words matched
);

CREATE TABLE IF NOT EXISTS escalations (
    ticket      TEXT PRIMARY KEY,
    call_id     TEXT NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
    issue       TEXT NOT NULL,
    severity    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    source      TEXT NOT NULL DEFAULT 'live',     -- live | post_call
    trigger     TEXT                              -- campaign trigger id, 'safety' or 'other'
);

CREATE INDEX IF NOT EXISTS idx_calls_customer ON calls(customer_id);
CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(extraction_status);
"""

# Columns added after the first release (D37). CREATE TABLE IF NOT EXISTS doesn't touch an
# existing table, so older databases get them here.
_ADDED_COLUMNS = [
    ("customers", "campaign_id", "TEXT REFERENCES campaigns(id)"),
    ("calls", "campaign_id", "TEXT REFERENCES campaigns(id)"),
    ("calls", "campaign_version", "INTEGER"),
    ("feedback", "triggers_hit", "TEXT NOT NULL DEFAULT '[]'"),
    ("escalations", "source", "TEXT NOT NULL DEFAULT 'live'"),
    ("escalations", "trigger", "TEXT"),
]


def _migrate(conn) -> None:
    for table, column, decl in _ADDED_COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_calls_campaign ON calls(campaign_id, campaign_version)")
    if conn.execute("SELECT COUNT(*) FROM campaigns").fetchone()[0] == 0:
        create_campaign(conn, cmp.DEFAULT_CAMPAIGN["name"], cmp.DEFAULT_CAMPAIGN,
                        campaign_id=cmp.DEFAULT_CAMPAIGN_ID)
    # Everything from before campaigns existed belongs to the default campaign, version 1.
    default = conn.execute("SELECT id FROM campaigns ORDER BY created_at, id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE customers SET campaign_id = ? WHERE campaign_id IS NULL", (default,))
    conn.execute("UPDATE calls SET campaign_id = ?, campaign_version = 1 WHERE campaign_id IS NULL",
                 (default,))


def db_path() -> Path:
    return Path(os.getenv("FEEDBACK_DB", DEFAULT_DB))


@contextmanager
def connect(path: Path | None = None):
    """Open the DB, create tables, auto-seed customers on first use, commit on exit."""
    path = path or db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")  # bot writes while the dashboard reads
    conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0 and SEED_FILE.exists():
        seed_customers(conn, json.loads(SEED_FILE.read_text()))
    _migrate(conn)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def seed_customers(conn, customers: list[dict]) -> None:
    conn.executemany(
        """INSERT INTO customers (id, name, phone, consented, product, order_date, delivered_date,
                                  delivery_note, past_tickets, language_hint)
           VALUES (:id, :name, :phone, :consented, :product, :order_date, :delivered_date,
                   :delivery_note, :past_tickets, :language_hint)
           ON CONFLICT(id) DO UPDATE SET name=excluded.name, phone=excluded.phone,
               consented=excluded.consented, product=excluded.product,
               order_date=excluded.order_date, delivered_date=excluded.delivered_date,
               delivery_note=excluded.delivery_note, past_tickets=excluded.past_tickets,
               language_hint=excluded.language_hint""",
        [{**c, "consented": int(bool(c.get("consented"))),
          "past_tickets": json.dumps(c.get("past_tickets", []), ensure_ascii=False)} for c in customers],
    )


def _customer(row: sqlite3.Row) -> dict:
    c = dict(row)
    c["consented"] = bool(c["consented"])
    c["past_tickets"] = json.loads(c["past_tickets"])
    return c


def get_customer(conn, customer_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM customers WHERE id = ?", (customer_id,)).fetchone()
    return _customer(row) if row else None


def list_customers(conn) -> list[dict]:
    return [_customer(r) for r in conn.execute("SELECT * FROM customers ORDER BY id")]


def upsert_call(conn, call: dict) -> None:
    """Idempotent: re-ingesting the same call updates it instead of duplicating."""
    conn.execute(
        """INSERT INTO calls (id, customer_id, channel, duration_s, outcome, callback_time, turns,
                              campaign_id, campaign_version)
           VALUES (:id, :customer_id, :channel, :duration_s, :outcome, :callback_time, :turns,
                   :campaign_id, :campaign_version)
           ON CONFLICT(id) DO UPDATE SET outcome=excluded.outcome, duration_s=excluded.duration_s,
               callback_time=excluded.callback_time, turns=excluded.turns,
               campaign_id=COALESCE(excluded.campaign_id, campaign_id),
               campaign_version=COALESCE(excluded.campaign_version, campaign_version)""",
        {"campaign_id": None, "campaign_version": None, **call,
         "turns": json.dumps(call["turns"], ensure_ascii=False)},
    )


def set_extraction_status(conn, call_id: str, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE calls SET extraction_status = ?, extraction_error = ? WHERE id = ?",
                 (status, error, call_id))


def save_feedback(conn, call_id: str, fb: dict, model: str, dropped_quotes: int) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO feedback
           (call_id, feedback_depth, overall_sentiment, overall_rating, would_recommend, summary,
            topics, issues, suggestions, languages, follow_up_needed, follow_up_reason,
            dropped_quotes, model, triggers_hit)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (call_id, fb["feedback_depth"], fb["overall_sentiment"], fb["overall_rating"],
         fb["would_recommend"], fb["summary"],
         json.dumps(fb["topics"], ensure_ascii=False), json.dumps(fb["issues"], ensure_ascii=False),
         json.dumps(fb["suggestions"], ensure_ascii=False), json.dumps(fb["languages_used"]),
         int(fb["follow_up_needed"]), fb["follow_up_reason"], dropped_quotes, model,
         json.dumps(fb.get("triggers_hit", []), ensure_ascii=False)),
    )


def save_escalations(conn, call_id: str, escalations: list[dict], source: str = "live") -> None:
    """INSERT OR IGNORE on the ticket id, so re-ingesting a call never duplicates a ticket."""
    conn.executemany(
        """INSERT OR IGNORE INTO escalations (ticket, call_id, issue, severity, source, trigger)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(e["ticket"], call_id, e["issue"], e["severity"], source, e.get("trigger"))
         for e in escalations],
    )


# ---------- campaigns (D37) ----------

def _version(row: sqlite3.Row) -> dict:
    v = dict(row)
    v["topics"], v["triggers"] = json.loads(v["topics"]), json.loads(v["triggers"])
    return v


def create_campaign(conn, name: str, data: dict, campaign_id: str | None = None) -> str:
    """Create a campaign and its version 1. Raises campaigns.CampaignError on bad input."""
    name = cmp.clean(name)
    if not name or len(name) > 80:
        raise cmp.CampaignError(["Campaign name is required (80 characters or fewer)."])
    version = cmp.validate(data)
    base = campaign_id or cmp.slugify(name) or "campaign"
    cid, i = base, 2
    while conn.execute("SELECT 1 FROM campaigns WHERE id = ?", (cid,)).fetchone():
        cid, i = f"{base}-{i}", i + 1
    conn.execute("INSERT INTO campaigns (id, name) VALUES (?, ?)", (cid, name))
    _insert_version(conn, cid, 1, version)
    return cid


def _insert_version(conn, campaign_id: str, number: int, v: dict) -> None:
    conn.execute(
        """INSERT INTO campaign_versions (campaign_id, version, company, agent_name, topics, triggers)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (campaign_id, number, v["company"], v["agent_name"],
         json.dumps(v["topics"], ensure_ascii=False), json.dumps(v["triggers"], ensure_ascii=False)))


def save_campaign_version(conn, campaign_id: str, data: dict) -> int:
    """Validate and store a new version. Returns its number, or the current one if nothing changed.

    Versions are never edited: calls point at the version they used (D37).
    """
    current = latest_campaign_version(conn, campaign_id)
    if current is None:
        raise KeyError(campaign_id)
    version = cmp.validate(data)
    if cmp.content_of(version) == cmp.content_of(current):
        return current["version"]
    number = current["version"] + 1
    _insert_version(conn, campaign_id, number, version)
    return number


def get_campaign_version(conn, campaign_id: str, version: int) -> dict | None:
    row = conn.execute("""SELECT v.*, c.name FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id
                          WHERE v.campaign_id = ? AND v.version = ?""", (campaign_id, version)).fetchone()
    return _version(row) if row else None


def latest_campaign_version(conn, campaign_id: str) -> dict | None:
    row = conn.execute("""SELECT v.*, c.name FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id
                          WHERE v.campaign_id = ? ORDER BY v.version DESC LIMIT 1""",
                       (campaign_id,)).fetchone()
    return _version(row) if row else None


def campaign_versions(conn, campaign_id: str) -> list[dict]:
    return [_version(r) for r in conn.execute(
        """SELECT v.*, c.name, (SELECT COUNT(*) FROM calls k WHERE k.campaign_id = v.campaign_id
                                AND k.campaign_version = v.version) AS calls
           FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id
           WHERE v.campaign_id = ? ORDER BY v.version DESC""", (campaign_id,))]


def list_campaigns(conn) -> list[dict]:
    return [dict(r) for r in conn.execute("""
        SELECT c.id, c.name, c.created_at,
               (SELECT MAX(version) FROM campaign_versions v WHERE v.campaign_id = c.id) AS version,
               (SELECT COUNT(*) FROM customers u WHERE u.campaign_id = c.id) AS customers,
               (SELECT COUNT(*) FROM calls k WHERE k.campaign_id = c.id) AS calls
        FROM campaigns c ORDER BY c.created_at, c.id""")]


def set_customer_campaign(conn, customer_id: str, campaign_id: str) -> bool:
    if not conn.execute("SELECT 1 FROM campaigns WHERE id = ?", (campaign_id,)).fetchone():
        return False
    cur = conn.execute("UPDATE customers SET campaign_id = ? WHERE id = ?", (campaign_id, customer_id))
    return cur.rowcount == 1


def calls_needing_extraction(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT id FROM calls WHERE extraction_status IN ('pending', 'failed') ORDER BY id")]
