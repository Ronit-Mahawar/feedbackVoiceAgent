"""SQLite data layer (decision.md D8, D25).

Plain `sqlite3` + SQL, no ORM: 4 tables, a handful of queries, and every query is
visible in this file. Swapping to Postgres later means changing this module only.

Tables:
    customers    - who we may call (seeded from data/customers.json)
    calls        - one row per call: outcome, transcript, extraction status
    feedback     - structured feedback extracted from a call (1:1 with calls)
    escalations  - tickets the agent raised during calls
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB = ROOT / "data" / "feedback.db"
SEED_FILE = ROOT / "data" / "customers.json"

SCHEMA = """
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
    language_hint  TEXT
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
    created_at        TEXT NOT NULL DEFAULT (datetime('now'))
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
    extracted_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS escalations (
    ticket      TEXT PRIMARY KEY,
    call_id     TEXT NOT NULL REFERENCES calls(id) ON DELETE CASCADE,
    issue       TEXT NOT NULL,
    severity    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'open',
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_calls_customer ON calls(customer_id);
CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(extraction_status);
"""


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
        """INSERT INTO calls (id, customer_id, channel, duration_s, outcome, callback_time, turns)
           VALUES (:id, :customer_id, :channel, :duration_s, :outcome, :callback_time, :turns)
           ON CONFLICT(id) DO UPDATE SET outcome=excluded.outcome, duration_s=excluded.duration_s,
               callback_time=excluded.callback_time, turns=excluded.turns""",
        {**call, "turns": json.dumps(call["turns"], ensure_ascii=False)},
    )


def set_extraction_status(conn, call_id: str, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE calls SET extraction_status = ?, extraction_error = ? WHERE id = ?",
                 (status, error, call_id))


def save_feedback(conn, call_id: str, fb: dict, model: str, dropped_quotes: int) -> None:
    conn.execute(
        """INSERT OR REPLACE INTO feedback
           (call_id, feedback_depth, overall_sentiment, overall_rating, would_recommend, summary,
            topics, issues, suggestions, languages, follow_up_needed, follow_up_reason,
            dropped_quotes, model)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (call_id, fb["feedback_depth"], fb["overall_sentiment"], fb["overall_rating"],
         fb["would_recommend"], fb["summary"],
         json.dumps(fb["topics"], ensure_ascii=False), json.dumps(fb["issues"], ensure_ascii=False),
         json.dumps(fb["suggestions"], ensure_ascii=False), json.dumps(fb["languages_used"]),
         int(fb["follow_up_needed"]), fb["follow_up_reason"], dropped_quotes, model),
    )


def save_escalations(conn, call_id: str, escalations: list[dict]) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO escalations (ticket, call_id, issue, severity) VALUES (?, ?, ?, ?)",
        [(e["ticket"], call_id, e["issue"], e["severity"]) for e in escalations],
    )


def calls_needing_extraction(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT id FROM calls WHERE extraction_status IN ('pending', 'failed') ORDER BY id")]
