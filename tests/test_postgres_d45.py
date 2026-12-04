"""The same data layer on Postgres (decision.md D45).

Runs only when TEST_DATABASE_URL points at a Postgres database it may wipe, e.g.
    TEST_DATABASE_URL=postgresql://test@127.0.0.1:54329/feedback_test uv run pytest tests/test_postgres_d45.py
Every dashboard query is run on the demo data in both SQLite and Postgres, and the
results must match exactly.
"""
import os
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PG = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to a throwaway Postgres")

from db import database as db  # noqa: E402
from db import demo  # noqa: E402
from web import queries as q  # noqa: E402

NOW = datetime(2026, 12, 3, 12, 0, 0)
AUTO_TIMESTAMPS = {"extracted_at"}  # set by each database's own clock


@pytest.fixture()
def pg():
    import psycopg
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute("DROP SCHEMA public CASCADE")
        c.execute("CREATE SCHEMA public")
    db._PG_READY.discard(PG)
    yield PG


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items() if k not in AUTO_TIMESTAMPS}
    if isinstance(x, list):
        return [_clean(v) for v in x]
    return x


def _snapshot(conn) -> dict:
    calls = [r["id"] for r in q.recent_calls(conn)]
    tickets = sorted(q.escalations(conn), key=lambda e: e["ticket"])
    return _clean({
        "overview": q.overview(conn), "outcomes": q.outcomes(conn),
        "topics": q.topic_sentiment(conn), "issues": q.issue_categories(conn),
        "open_issues": q.open_issues(conn), "recent": q.recent_calls(conn),
        "callbacks": q.callbacks(conn), "detail": [q.call_detail(conn, c) for c in calls],
        "tickets": [{k: v for k, v in t.items() if k != "created_at"} for t in tickets],
        "customers": db.list_customers(conn),
    })


def _fill_both(tmp_path, pg_url):
    with db.connect(tmp_path / "demo.db") as lite:
        demo.fill(lite, NOW)
    with db.connect(url=pg_url) as pgc:
        demo.fill(pgc, NOW)


def test_every_dashboard_query_matches_sqlite(tmp_path, pg):
    _fill_both(tmp_path, pg)
    with db.connect(tmp_path / "demo.db") as lite, db.connect(url=pg) as pgc:
        a, b = _snapshot(lite), _snapshot(pgc)
    assert a["overview"]["calls"] > 0 and a["issues"] and a["topics"]  # the demo has real data
    for key in a:
        assert a[key] == b[key], key


def test_writes_are_idempotent_on_postgres(pg):
    call = {"id": "x1", "customer_id": "c001", "channel": "webrtc", "duration_s": 10,
            "outcome": "completed", "callback_time": None, "turns": [{"speaker": "customer", "text": "hi"}],
            "campaign_id": None, "campaign_version": None}
    fb = {"feedback_depth": "partial", "overall_sentiment": "neutral", "overall_rating": None,
          "would_recommend": "not_asked", "summary": "s", "topics": [], "issues": [], "suggestions": [],
          "languages_used": ["english"], "follow_up_needed": False, "follow_up_reason": None}
    with db.connect(url=pg) as conn:
        for _ in range(2):
            db.upsert_call(conn, call)
            db.save_feedback(conn, "x1", fb, model="m", dropped_quotes=0)
            db.save_escalations(conn, "x1", [{"ticket": "ESC-1", "issue": "i", "severity": "normal"}])
        assert conn.execute("SELECT COUNT(*) FROM calls WHERE id = 'x1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM escalations").fetchone()[0] == 1
        assert db.get_customer(conn, "c001")["campaign_id"] == "acme-feedback"  # seeded + migrated
        assert db.mark_escalation_invalid(conn, "ESC-1", "STT error")
        assert not q.resolve_escalation(conn, "ESC-1")


def test_campaigns_on_postgres(pg):
    import campaigns as cmp
    with db.connect(url=pg) as conn:
        cid = db.create_campaign(conn, "Lehenga feedback", cmp.DEFAULT_CAMPAIGN)
        assert db.save_campaign_version(conn, cid, cmp.DEFAULT_CAMPAIGN) == 1  # unchanged
        changed = {**cmp.DEFAULT_CAMPAIGN, "company": "Other Co"}
        assert db.save_campaign_version(conn, cid, changed) == 2
        assert {c["id"] for c in db.list_campaigns(conn)} >= {cid, "acme-feedback"}
        assert db.set_customer_campaign(conn, "c005", cid)


def test_placeholders_translate_but_literals_dont():
    sql = "SELECT a FROM t WHERE b = ? AND c = :name AND d = 'it''s 50% ?' AND e::jsonb IS NOT NULL"
    assert db._to_pg(sql) == ("SELECT a FROM t WHERE b = %s AND c = %(name)s AND d = 'it''s 50%% ?' "
                              "AND e::jsonb IS NOT NULL")
