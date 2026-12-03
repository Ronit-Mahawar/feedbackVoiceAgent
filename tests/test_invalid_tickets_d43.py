"""Tickets raised from a mistranscription can be marked invalid (decision.md D43)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from db.database import connect, mark_escalation_invalid, save_escalations, upsert_call  # noqa: E402
from web import queries as q  # noqa: E402


def _call_with_tickets(conn):
    upsert_call(conn, {"id": "c1", "customer_id": "c001", "channel": "webrtc", "duration_s": 60,
                       "outcome": "completed", "callback_time": None, "turns": []})
    save_escalations(conn, "c1", [
        {"ticket": "ESC-1", "issue": "real", "severity": "normal"},
        {"ticket": "ESC-2", "issue": "misheard", "severity": "normal", "trigger": "other"},
    ])


def test_an_invalid_ticket_is_kept_but_no_longer_open(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with connect() as conn:
        _call_with_tickets(conn)
        assert mark_escalation_invalid(conn, "ESC-2", "STT error")
        rows = {r["ticket"]: r for r in q.escalations(conn)}
        assert rows["ESC-2"]["status"] == "invalid" and rows["ESC-2"]["note"] == "STT error"
        assert q.overview(conn)["open_escalations"] == 1
        assert not q.resolve_escalation(conn, "ESC-2")  # can't be "resolved" either


def test_unknown_ticket(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with connect() as conn:
        assert not mark_escalation_invalid(conn, "ESC-404", "x")


def test_older_databases_get_the_note_column(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("""CREATE TABLE escalations (ticket TEXT PRIMARY KEY, call_id TEXT NOT NULL,
                   issue TEXT NOT NULL, severity TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
                   created_at TEXT NOT NULL DEFAULT (datetime('now')))""")
    old.commit(); old.close()
    monkeypatch.setenv("FEEDBACK_DB", str(db))
    with connect() as conn:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(escalations)")}
    assert "note" in cols
