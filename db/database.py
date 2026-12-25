"""Data layer: SQLite locally, Postgres when DATABASE_URL is set (decision.md D8, D25, D45).

Plain SQL, no ORM: 6 tables, a handful of queries, and every query is visible in this
file or web/queries.py. Queries are written once, with `?` and `:name` placeholders; the
Postgres connection translates them. The few places the two dialects really differ (JSON
arrays, the schema's default timestamp) go through the helpers at the bottom of the
connection section, `json_rows()`, `json_get()` and `json_false()`.

    DATABASE_URL=postgresql://...   Postgres (deployed: the bot on Pipecat Cloud and the API share it)
    FEEDBACK_DB=data/x.db           SQLite file (default data/feedback.db)

Tables:
    campaigns          - what a business is running calls for (D37)
    campaign_versions  - a campaign's topics and escalation triggers; rows are never edited
    customers    - who we may call (seeded from data/customers.json), each in one campaign
    calls        - one row per call: outcome, transcript, extraction status
    feedback     - structured feedback extracted from a call (1:1 with calls)
    escalations  - tickets raised during a call (live) or by the post-call check (post_call)
    companies, products - one company per workspace and its product catalogue (D72)
    phone_accounts - each workspace's Plivo sub-account and number (D74)
    dial_attempts  - each time the dashboard rang a customer, and how it went (D74)
"""
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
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
    product     TEXT,                            -- JSON about the product, NULL = none (D67)
    agent       TEXT,                            -- JSON voice/tone/language/length, NULL = defaults (D68)
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (campaign_id, version)
);

CREATE TABLE IF NOT EXISTS companies (
    owner           TEXT PRIMARY KEY,            -- the workspace's email (D53); one company each (D72)
    name            TEXT NOT NULL,
    support_contact TEXT,                        -- what the agent may give out
    agent           TEXT,                        -- JSON: the agent's default name and settings
    updated_at      TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS products (
    id          TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,                   -- the workspace (D72)
    name        TEXT NOT NULL,
    facts       TEXT,                            -- JSON: description, issues, faqs, never (D67)
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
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
    campaign_version  INTEGER,                    -- the version the agent was given (D37)
    latency           TEXT                        -- JSON list of per-reply latency rows (D47)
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
    status      TEXT NOT NULL DEFAULT 'open',     -- open | resolved | invalid (D43)
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    source      TEXT NOT NULL DEFAULT 'live',     -- live | post_call
    trigger     TEXT,                             -- campaign trigger id, 'safety' or 'other'
    note        TEXT                              -- why a ticket was marked invalid
);

CREATE TABLE IF NOT EXISTS phone_accounts (
    owner       TEXT PRIMARY KEY,                -- the workspace (D53); one Plivo sub-account each (D74)
    provider    TEXT NOT NULL DEFAULT 'plivo',
    auth_id     TEXT NOT NULL,                   -- the sub-account's Auth ID
    auth_token  TEXT NOT NULL,                   -- encrypted (telephony/vault.py); never sent to the browser
    number      TEXT NOT NULL,                   -- +91..., the business's number on that sub-account
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS dial_attempts (
    id           TEXT PRIMARY KEY,               -- da_xxxxxxxx (D74)
    owner        TEXT NOT NULL,
    customer_id  TEXT NOT NULL,
    provider     TEXT NOT NULL DEFAULT 'plivo',
    status       TEXT NOT NULL,                  -- dialing | ringing | answered | ended | failed
    reason       TEXT,                           -- why it failed, in plain words
    request_uuid TEXT,                           -- Plivo's id for the request
    call_uuid    TEXT,                           -- Plivo's id for the call, once answered or hung up
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_calls_customer ON calls(customer_id);
CREATE INDEX IF NOT EXISTS idx_calls_status ON calls(extraction_status);
CREATE INDEX IF NOT EXISTS idx_dial_attempts_owner ON dial_attempts(owner, created_at);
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
    ("escalations", "note", "TEXT"),
    ("calls", "latency", "TEXT"),
    ("campaigns", "owner", "TEXT"),  # lowercase email of the workspace it belongs to (D53)
    ("campaign_versions", "product", "TEXT"),  # JSON: about the product (D67); NULL = none given
    ("campaign_versions", "agent", "TEXT"),    # JSON: voice, tone, language, length (D68); NULL = defaults
    ("customers", "product_id", "TEXT"),       # the product in the company's catalogue (D72)
    ("calls", "context", "TEXT"),              # JSON: what the agent was told about company and product (D72)
]


def _migrate(conn) -> None:
    for table, column, decl in _ADDED_COLUMNS:
        if dialect(conn) == "postgres":
            conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {decl}")
            continue
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_calls_campaign ON calls(campaign_id, campaign_version)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_campaigns_owner ON campaigns(owner)")


def _backfill(conn) -> None:
    """Cheap enough for every connection: the default campaign, and rows without a campaign."""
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


def database_url() -> str | None:
    url = os.getenv("DATABASE_URL", "").strip()
    return url if url.startswith(("postgres://", "postgresql://")) else None


class _SQLiteConn(sqlite3.Connection):
    dialect = "sqlite"


class Row(tuple):
    """A Postgres row that behaves like sqlite3.Row: by index, by name, dict(row), unpacking."""

    def __new__(cls, keys: list[str], values):
        row = super().__new__(cls, values)
        row._keys = keys
        return row

    def keys(self):
        return list(self._keys)

    def __getitem__(self, key):
        if isinstance(key, str):
            return tuple.__getitem__(self, self._keys.index(key))
        return tuple.__getitem__(self, key)


def _row_factory(cursor):
    keys = [d.name for d in cursor.description] if cursor.description else []
    # AVG() comes back as Decimal in Postgres and float in SQLite; keep it a float everywhere.
    return lambda values: Row(keys, [float(v) if isinstance(v, Decimal) else v for v in values])


_LITERAL_OR_PLACEHOLDER = re.compile(r"'(?:[^']|'')*'|(?<![:\w]):([A-Za-z_]\w*)|\?|%")


def _to_pg(sql: str) -> str:
    """`?` -> `%s`, `:name` -> `%(name)s`, `%` -> `%%`, leaving quoted literals alone."""
    def sub(m):
        tok = m.group(0)
        if tok.startswith("'"):
            return tok.replace("%", "%%")
        if tok == "?":
            return "%s"
        if tok == "%":
            return "%%"
        return f"%({m.group(1)})s"
    return _LITERAL_OR_PLACEHOLDER.sub(sub, sql)


class PostgresConn:
    """The slice of the sqlite3.Connection API this project uses, on top of psycopg."""

    dialect = "postgres"

    def __init__(self, url: str):
        import psycopg
        self.raw = psycopg.connect(url, row_factory=_row_factory)

    def execute(self, sql: str, params=()):
        cur = self.raw.cursor()
        if params:
            cur.execute(_to_pg(sql), params)
        else:
            cur.execute(sql)
        return cur

    def executemany(self, sql: str, seq):
        seq = list(seq)
        cur = self.raw.cursor()
        if seq:
            cur.executemany(_to_pg(sql), seq)
        return cur

    def executescript(self, script: str):
        self.raw.execute(script)

    def commit(self):
        self.raw.commit()

    def close(self):
        self.raw.close()


def dialect(conn) -> str:
    return getattr(conn, "dialect", "sqlite")


def json_rows(conn, column: str, alias: str) -> str:
    """FROM-clause item: one row per element of a JSON-array column, its element in `alias.value`."""
    if dialect(conn) == "postgres":
        return f"jsonb_array_elements({column}::jsonb) AS {alias}(value)"
    return f"json_each({column}) {alias}"


def json_get(conn, alias: str, key: str) -> str:
    """A field of a json_rows() element, as text."""
    if dialect(conn) == "postgres":
        return f"({alias}.value->>'{key}')"
    return f"json_extract({alias}.value, '$.{key}')"


def json_false(conn, alias: str, key: str) -> str:
    """Condition: a boolean field of a json_rows() element is false."""
    if dialect(conn) == "postgres":
        return f"({alias}.value->>'{key}') = 'false'"
    return f"json_extract({alias}.value, '$.{key}') = 0"


_PG_NOW = "to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"  # same text as SQLite's datetime('now')
_PG_READY: set[str] = set()  # schema created once per process, not on every request

# Postgres connections are reused (D70). Opening one to Neon costs about 2.5 s from India (TLS
# plus the server's own start-up), and every dashboard page made two, so pages took 10-15 s.
# Idle connections wait here for the next request; one idle longer than _POOL_IDLE_SECS is
# dropped instead of reused, because Neon suspends an idle database (5 minutes by default) and
# that closes its connections. Each request still gets a connection of its own.
_POOL_SIZE = int(os.getenv("DB_POOL_SIZE", "12"))  # a page load needs 9 at once (D71); spare room
_POOL_IDLE_SECS = float(os.getenv("DB_POOL_IDLE_SECS", "240"))
_BACKFILL_EVERY_SECS = 300
_pool: dict[str, list[tuple["PostgresConn", float]]] = {}
_pool_lock = threading.Lock()
_last_backfill: dict[str, float] = {}


def _borrow(url: str) -> "PostgresConn | None":
    now = time.monotonic()
    with _pool_lock:
        idle = _pool.get(url, [])
        while idle:
            conn, since = idle.pop()
            if now - since < _POOL_IDLE_SECS and not conn.raw.closed:
                return conn
            conn.close()  # too old: the server may have closed it
    return None


def _give_back(url: str, conn: "PostgresConn") -> None:
    from psycopg.pq import TransactionStatus
    if conn.raw.closed or conn.raw.info.transaction_status != TransactionStatus.IDLE:
        conn.close()
        return
    with _pool_lock:
        idle = _pool.setdefault(url, [])
        if len(idle) < _POOL_SIZE:
            idle.append((conn, time.monotonic()))
            return
    conn.close()


def _setup(conn) -> None:
    if dialect(conn) == "postgres":
        conn.executescript(SCHEMA.replace("datetime('now')", _PG_NOW))
    else:
        conn.executescript(SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0 and SEED_FILE.exists():
        seed_customers(conn, json.loads(SEED_FILE.read_text()))
    _migrate(conn)
    _backfill(conn)


@contextmanager
def connect(path: Path | None = None, url: str | None = None, read_only: bool = False):
    """Open the DB, create tables, auto-seed customers on first use, commit on exit.

    Postgres if `url` is given or DATABASE_URL is set (and no explicit SQLite `path`).
    `read_only` (D71): for requests that only read. On Postgres their queries run without a
    transaction, so there's no COMMIT at the end: one round trip less per request.
    """
    url = url or (None if path else database_url())
    if url:
        conn = _borrow(url) or PostgresConn(url)
        try:
            if url not in _PG_READY:
                _setup(conn)
                _PG_READY.add(url)
                _last_backfill[url] = time.monotonic()
            elif time.monotonic() - _last_backfill.get(url, 0) > _BACKFILL_EVERY_SECS:
                _backfill(conn)  # cheap, but three round trips: not on every request
                _last_backfill[url] = time.monotonic()
            conn.commit()
            if read_only:
                conn.raw.autocommit = True
        except Exception:
            conn.close()
            raise
        try:
            yield conn
            if not read_only:
                conn.commit()
        except BaseException:
            try:
                conn.raw.rollback()
            except Exception:  # noqa: BLE001  a broken connection is closed below
                pass
            raise
        finally:
            if read_only and not conn.raw.closed:
                try:
                    conn.raw.autocommit = False  # pooled connections go back as they came
                except Exception:  # noqa: BLE001  _give_back closes a broken one
                    pass
            _give_back(url, conn)
        return
    else:
        path = path or db_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, factory=_SQLiteConn)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")  # bot writes while the dashboard reads
        _setup(conn)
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


def _customer(row) -> dict:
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
                              campaign_id, campaign_version, latency, context)
           VALUES (:id, :customer_id, :channel, :duration_s, :outcome, :callback_time, :turns,
                   :campaign_id, :campaign_version, :latency, :context)
           ON CONFLICT(id) DO UPDATE SET outcome=excluded.outcome, duration_s=excluded.duration_s,
               callback_time=excluded.callback_time, turns=excluded.turns,
               campaign_id=COALESCE(excluded.campaign_id, calls.campaign_id),
               campaign_version=COALESCE(excluded.campaign_version, calls.campaign_version),
               latency=COALESCE(excluded.latency, calls.latency),
               context=COALESCE(excluded.context, calls.context)""",
        {"campaign_id": None, "campaign_version": None, **call,
         "context": json.dumps(call["context"], ensure_ascii=False) if call.get("context") else None,
         "turns": json.dumps(call["turns"], ensure_ascii=False),
         # Kept in the database because on Pipecat Cloud the call's files are gone once the
         # session ends (D47).
         "latency": json.dumps(call["latency"]) if call.get("latency") else None},
    )


def set_extraction_status(conn, call_id: str, status: str, error: str | None = None) -> None:
    conn.execute("UPDATE calls SET extraction_status = ?, extraction_error = ? WHERE id = ?",
                 (status, error, call_id))


def save_feedback(conn, call_id: str, fb: dict, model: str, dropped_quotes: int) -> None:
    conn.execute(
        """INSERT INTO feedback
           (call_id, feedback_depth, overall_sentiment, overall_rating, would_recommend, summary,
            topics, issues, suggestions, languages, follow_up_needed, follow_up_reason,
            dropped_quotes, model, triggers_hit)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(call_id) DO UPDATE SET feedback_depth=excluded.feedback_depth,
               overall_sentiment=excluded.overall_sentiment, overall_rating=excluded.overall_rating,
               would_recommend=excluded.would_recommend, summary=excluded.summary,
               topics=excluded.topics, issues=excluded.issues, suggestions=excluded.suggestions,
               languages=excluded.languages, follow_up_needed=excluded.follow_up_needed,
               follow_up_reason=excluded.follow_up_reason, dropped_quotes=excluded.dropped_quotes,
               model=excluded.model, triggers_hit=excluded.triggers_hit,
               extracted_at=excluded.extracted_at""",
        (call_id, fb["feedback_depth"], fb["overall_sentiment"], fb["overall_rating"],
         fb["would_recommend"], fb["summary"],
         json.dumps(fb["topics"], ensure_ascii=False), json.dumps(fb["issues"], ensure_ascii=False),
         json.dumps(fb["suggestions"], ensure_ascii=False), json.dumps(fb["languages_used"]),
         int(fb["follow_up_needed"]), fb["follow_up_reason"], dropped_quotes, model,
         json.dumps(fb.get("triggers_hit", []), ensure_ascii=False)),
    )


def save_escalations(conn, call_id: str, escalations: list[dict], source: str = "live") -> None:
    """Ignored on a duplicate ticket id, so re-ingesting a call never duplicates a ticket."""
    conn.executemany(
        """INSERT INTO escalations (ticket, call_id, issue, severity, source, trigger)
           VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
        [(e["ticket"], call_id, e["issue"], e["severity"], source, e.get("trigger"))
         for e in escalations],
    )


def mark_escalation_invalid(conn, ticket: str, note: str) -> bool:
    """A ticket that should never have been raised (e.g. from a mistranscription, D43).

    The row is kept, so the mistake stays visible, but it is no longer 'open', so it drops
    out of the open-ticket counts and loses its Resolve button.
    """
    cur = conn.execute("UPDATE escalations SET status = 'invalid', note = ? WHERE ticket = ?",
                       (note, ticket))
    return cur.rowcount == 1


# ---------- campaigns (D37) ----------

def _version(row) -> dict:
    v = dict(row)
    v["topics"], v["triggers"] = json.loads(v["topics"]), json.loads(v["triggers"])
    v["product"] = {**cmp.empty_product(), **json.loads(v["product"])} if v.get("product") else cmp.empty_product()
    # NULL: the company's agent settings (D72; before D72 it meant the defaults, which a
    # company created from an existing campaign starts with)
    v["agent"] = cmp.agent_of({"agent": json.loads(v["agent"])}) if v.get("agent") else None
    return v


def create_campaign(conn, name: str, data: dict, campaign_id: str | None = None,
                    owner: str | None = None) -> str:
    """Create a campaign and its version 1. Raises campaigns.CampaignError on bad input.
    `owner` is the workspace's email (D53); None = nobody's until `python -m db.assign_owner`."""
    name = cmp.clean(name)
    if not name or len(name) > 80:
        raise cmp.CampaignError(["Campaign name is required (80 characters or fewer)."])
    version = cmp.validate(data)
    base = campaign_id or cmp.slugify(name) or "campaign"
    cid, i = base, 2
    while conn.execute("SELECT 1 FROM campaigns WHERE id = ?", (cid,)).fetchone():
        cid, i = f"{base}-{i}", i + 1
    conn.execute("INSERT INTO campaigns (id, name, owner) VALUES (?, ?, ?)",
                 (cid, name, owner.strip().lower() if owner else None))
    _insert_version(conn, cid, 1, version)
    return cid


def _insert_version(conn, campaign_id: str, number: int, v: dict) -> None:
    conn.execute(
        """INSERT INTO campaign_versions (campaign_id, version, company, agent_name, topics, triggers, product,
                                           agent)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (campaign_id, number, v["company"], v["agent_name"],
         json.dumps(v["topics"], ensure_ascii=False), json.dumps(v["triggers"], ensure_ascii=False),
         json.dumps(v["product"], ensure_ascii=False) if cmp.has_product(v.get("product")) else None,
         json.dumps(cmp.agent_of(v)) if v.get("agent") else None))


def save_campaign_version(conn, campaign_id: str, data: dict) -> int:
    """Validate and store a new version. Returns its number, or the current one if nothing changed.

    Versions are never edited: calls point at the version they used (D37).
    """
    current = latest_campaign_version(conn, campaign_id)
    if current is None:
        raise KeyError(campaign_id)
    if data.get("product") is None:
        # A form without the product section (the local HTML page) keeps what's there (D67).
        data = {**data, "product": current["product"]}
    if data.get("agent") is None and "use_company_agent" not in data:
        data = {**data, "agent": current["agent"], "use_company_agent": current["agent"] is None}  # (D68, D72)
    if data.get("topics") and not any("must" in t for t in data["topics"]):
        # No must-ask flags sent at all (the local HTML page): keep each topic's flag (D69).
        must = {t["id"] for t in current["topics"] if t.get("must")}
        data = {**data, "topics": [{**t, "must": t.get("id") in must} for t in data["topics"]]}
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


def campaign_versions_by_key(conn, keys) -> dict:
    """{(campaign_id, version): version} for several versions in one round trip (D71)."""
    keys = {k for k in keys if k[0]}
    if not keys:
        return {}
    ids = sorted({k[0] for k in keys})
    rows = conn.execute(f"""SELECT v.*, c.name FROM campaign_versions v JOIN campaigns c ON c.id = v.campaign_id
                            WHERE v.campaign_id IN ({", ".join("?" * len(ids))})""", ids).fetchall()
    found = {(r["campaign_id"], r["version"]): r for r in rows}
    return {k: _version(found[k]) for k in keys if k in found}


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


def list_campaigns(conn, owner: str | None = None) -> list[dict]:
    """All campaigns, or only one workspace's when `owner` is given (D53)."""
    where, args = ("WHERE c.owner = ?", (owner,)) if owner is not None else ("", ())
    return [dict(r) for r in conn.execute(f"""
        SELECT c.id, c.name, c.created_at, c.owner,
               (SELECT MAX(version) FROM campaign_versions v WHERE v.campaign_id = c.id) AS version,
               (SELECT COUNT(*) FROM customers u WHERE u.campaign_id = c.id) AS customers,
               (SELECT COUNT(*) FROM calls k WHERE k.campaign_id = c.id) AS calls
        FROM campaigns c {where} ORDER BY c.created_at, c.id""", args)]


def campaign_owner(conn, campaign_id: str) -> tuple[bool, str | None]:
    """(exists, owner) for a campaign."""
    row = conn.execute("SELECT owner FROM campaigns WHERE id = ?", (campaign_id,)).fetchone()
    return (row is not None, row["owner"] if row else None)


def list_customers_of(conn, owner: str) -> list[dict]:
    """A workspace's customers: those in its campaigns (D53)."""
    return [_customer(r) for r in conn.execute("""
        SELECT u.* FROM customers u JOIN campaigns c ON c.id = u.campaign_id
        WHERE c.owner = ? ORDER BY u.name, u.id""", (owner,))]


def customer_owner(conn, customer_id: str) -> tuple[bool, str | None]:
    row = conn.execute("""SELECT c.owner FROM customers u LEFT JOIN campaigns c ON c.id = u.campaign_id
                          WHERE u.id = ?""", (customer_id,)).fetchone()
    return (row is not None, row["owner"] if row else None)


CUSTOMER_FIELDS = ("name", "phone", "product", "product_id", "consented", "language_hint", "campaign_id")


def add_customer(conn, data: dict) -> str:
    """Insert a validated customer (customers.validate_customer) with a fresh id."""
    cid = "cu_" + secrets.token_hex(4)
    while conn.execute("SELECT 1 FROM customers WHERE id = ?", (cid,)).fetchone():
        cid = "cu_" + secrets.token_hex(4)
    cols = ["id", *[k for k in CUSTOMER_FIELDS if k in data]]
    vals = [cid, *[int(data[k]) if k == "consented" else data[k] for k in cols[1:]]]
    conn.execute(f"INSERT INTO customers ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
    return cid


def update_customer(conn, customer_id: str, changes: dict) -> bool:
    changes = {k: (int(v) if k == "consented" else v) for k, v in changes.items() if k in CUSTOMER_FIELDS}
    if not changes:
        return False
    cur = conn.execute(f"UPDATE customers SET {', '.join(f'{k} = ?' for k in changes)} WHERE id = ?",
                       (*changes.values(), customer_id))
    return cur.rowcount == 1


def assign_unowned(conn, owner: str) -> int:
    """Give every campaign without an owner (data from before D53) to this workspace."""
    cur = conn.execute("UPDATE campaigns SET owner = ? WHERE owner IS NULL", (owner.strip().lower(),))
    return cur.rowcount


def set_customer_campaign(conn, customer_id: str, campaign_id: str) -> bool:
    if not conn.execute("SELECT 1 FROM campaigns WHERE id = ?", (campaign_id,)).fetchone():
        return False
    cur = conn.execute("UPDATE customers SET campaign_id = ? WHERE id = ?", (campaign_id, customer_id))
    return cur.rowcount == 1


def calls_needing_extraction(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT id FROM calls WHERE extraction_status IN ('pending', 'failed') ORDER BY id")]


# ---------- the company and its products (D72) ----------

def get_company(conn, owner: str | None) -> dict | None:
    if not owner:
        return None
    row = conn.execute("SELECT * FROM companies WHERE owner = ?", (owner,)).fetchone()
    if row is None:
        return None
    c = dict(row)
    c["agent"] = json.loads(c["agent"]) if c.get("agent") else {}
    return c


def save_company(conn, owner: str, company: dict) -> None:
    """Create or replace the workspace's company (validated by campaigns.validate_company)."""
    conn.execute("""INSERT INTO companies (owner, name, support_contact, agent) VALUES (?, ?, ?, ?)
                    ON CONFLICT(owner) DO UPDATE SET name = excluded.name,
                        support_contact = excluded.support_contact, agent = excluded.agent,
                        updated_at = excluded.updated_at""",
                 (owner, company["name"], company.get("support_contact") or None,
                  json.dumps(company.get("agent") or {}, ensure_ascii=False)))


def _product(row) -> dict:
    p = dict(row)
    p["facts"] = {**cmp.empty_product(), **json.loads(p["facts"])} if p.get("facts") else cmp.empty_product()
    return p


def list_products(conn, owner: str) -> list[dict]:
    """The catalogue, with how many of the workspace's customers bought each product."""
    return [_product(r) for r in conn.execute("""
        SELECT p.*, (SELECT COUNT(*) FROM customers u WHERE u.product_id = p.id) AS customers
        FROM products p WHERE p.owner = ? ORDER BY LOWER(p.name)""", (owner,))]


def get_product(conn, product_id: str | None) -> dict | None:
    if not product_id:
        return None
    row = conn.execute("SELECT * FROM products WHERE id = ?", (product_id,)).fetchone()
    return _product(row) if row else None


def product_named(conn, owner: str, name: str) -> dict | None:
    row = conn.execute("SELECT * FROM products WHERE owner = ? AND LOWER(name) = LOWER(?)",
                       (owner, name.strip())).fetchone()
    return _product(row) if row else None


def create_product(conn, owner: str, product: dict) -> str:
    pid = "pr_" + secrets.token_hex(4)
    while conn.execute("SELECT 1 FROM products WHERE id = ?", (pid,)).fetchone():
        pid = "pr_" + secrets.token_hex(4)
    facts = product.get("facts")
    conn.execute("INSERT INTO products (id, owner, name, facts) VALUES (?, ?, ?, ?)",
                 (pid, owner, product["name"],
                  json.dumps(facts, ensure_ascii=False) if cmp.has_product(facts) else None))
    return pid


def update_product(conn, product_id: str, product: dict) -> None:
    facts = product.get("facts")
    conn.execute("UPDATE products SET name = ?, facts = ? WHERE id = ?",
                 (product["name"], json.dumps(facts, ensure_ascii=False) if cmp.has_product(facts) else None,
                  product_id))
    # customers show the product's current name (the call keeps its own snapshot)
    conn.execute("UPDATE customers SET product = ? WHERE product_id = ?", (product["name"], product_id))


def delete_product(conn, product_id: str) -> None:
    conn.execute("UPDATE customers SET product_id = NULL WHERE product_id = ?", (product_id,))
    conn.execute("DELETE FROM products WHERE id = ?", (product_id,))


def seed_company(conn, owner: str) -> dict | None:
    """A workspace from before D72 gets its company from its oldest campaign's latest version
    (name, agent name and settings) and a catalogue from its customers' product names. Returns
    the company, or None when the workspace has no campaign yet. Runs once: it does nothing
    when the company exists."""
    company = get_company(conn, owner)
    if company:
        return company
    row = conn.execute("SELECT id FROM campaigns WHERE owner = ? ORDER BY created_at, id LIMIT 1",
                       (owner,)).fetchone()
    if row is None:
        return None
    v = latest_campaign_version(conn, row[0])
    save_company(conn, owner, {"name": v["company"], "support_contact": "",
                               "agent": {"name": v["agent_name"], **cmp.agent_of(v)}})
    names: dict[str, str] = {}
    for r in conn.execute("""SELECT u.id, u.product FROM customers u JOIN campaigns k ON k.id = u.campaign_id
                             WHERE k.owner = ? AND u.product IS NOT NULL AND u.product_id IS NULL""", (owner,)):
        key = r["product"].strip().lower()
        if not key:
            continue
        if key not in names:
            existing = product_named(conn, owner, r["product"])
            names[key] = existing["id"] if existing else create_product(conn, owner, {"name": r["product"].strip()})
        conn.execute("UPDATE customers SET product_id = ? WHERE id = ?", (names[key], r["id"]))
    return get_company(conn, owner)


# ---------- phone numbers and calls placed from the dashboard (D74) ----------

def _now(minus: timedelta = timedelta()) -> str:
    """The schema's timestamp text (UTC, like SQLite's datetime('now'))."""
    return (datetime.now(timezone.utc) - minus).strftime("%Y-%m-%d %H:%M:%S")


def get_phone_account(conn, owner: str | None) -> dict | None:
    """The workspace's Plivo sub-account, with the token still encrypted."""
    if not owner:
        return None
    row = conn.execute("SELECT * FROM phone_accounts WHERE owner = ?", (owner,)).fetchone()
    return dict(row) if row else None


def save_phone_account(conn, owner: str, auth_id: str, encrypted_token: str, number: str) -> None:
    conn.execute("""INSERT INTO phone_accounts (owner, provider, auth_id, auth_token, number, updated_at)
                    VALUES (?, 'plivo', ?, ?, ?, ?)
                    ON CONFLICT(owner) DO UPDATE SET auth_id = excluded.auth_id,
                        auth_token = excluded.auth_token, number = excluded.number,
                        updated_at = excluded.updated_at""",
                 (owner, auth_id, encrypted_token, number, _now()))


def delete_phone_account(conn, owner: str) -> None:
    conn.execute("DELETE FROM phone_accounts WHERE owner = ?", (owner,))


IN_FLIGHT = ("dialing", "ringing", "answered")
STALE_AFTER = timedelta(minutes=20)  # longer than ringing plus the longest call


def add_dial_attempt(conn, owner: str, customer_id: str) -> str:
    aid = "da_" + secrets.token_hex(4)
    now = _now()
    conn.execute("""INSERT INTO dial_attempts (id, owner, customer_id, status, created_at, updated_at)
                    VALUES (?, ?, ?, 'dialing', ?, ?)""", (aid, owner, customer_id, now, now))
    return aid


def update_dial_attempt(conn, attempt_id: str, **changes) -> None:
    changes = {k: v for k, v in changes.items() if k in ("status", "reason", "request_uuid", "call_uuid")}
    if changes:
        conn.execute(f"UPDATE dial_attempts SET {', '.join(f'{k} = ?' for k in changes)}, updated_at = ? "
                     "WHERE id = ?", (*changes.values(), _now(), attempt_id))


def get_dial_attempt(conn, attempt_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM dial_attempts WHERE id = ?", (attempt_id,)).fetchone()
    return dict(row) if row else None


def _dial_view(row) -> dict:
    """An attempt still "ringing" long after any call would have ended means Plivo never told us
    how it went (the voice server was down, say): report it as unknown, not as ringing forever."""
    a = dict(row)
    if a["status"] in IN_FLIGHT and a["updated_at"] < _now(STALE_AFTER):
        a.update(status="unknown", reason=a.get("reason") or "Plivo never said how the call went")
    return a


def calling_now(conn, customer_id: str) -> dict | None:
    """An attempt for this customer that is still dialing, ringing or talking."""
    row = conn.execute("""SELECT * FROM dial_attempts WHERE customer_id = ? AND updated_at >= ?
                          ORDER BY created_at DESC, id DESC LIMIT 1""",
                       (customer_id, _now(STALE_AFTER))).fetchone()
    return dict(row) if row and row["status"] in IN_FLIGHT else None


def latest_dial_attempts(conn, owner: str, days: int = 30) -> dict[str, dict]:
    """Each customer's most recent attempt in the last `days` days, by customer id."""
    out: dict[str, dict] = {}
    for row in conn.execute("""SELECT * FROM dial_attempts WHERE owner = ? AND created_at >= ?
                               ORDER BY created_at DESC, id DESC""", (owner, _now(timedelta(days=days)))):
        out.setdefault(row["customer_id"], _dial_view(row))
    return out
