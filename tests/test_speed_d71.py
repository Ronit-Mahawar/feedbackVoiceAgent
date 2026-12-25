"""D71: the overview in fewer round trips (one query for its numbers, the rest side by side),
read-only requests without a COMMIT, and the calls page's count in the same query."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OWNER = "owner@example.com"


@pytest.fixture()
def demo(tmp_path, monkeypatch):
    db_file = tmp_path / "demo.db"
    monkeypatch.setenv("FEEDBACK_DB", str(db_file))
    from db import demo as demo_mod
    demo_mod.build(db_file)
    from db.database import assign_unowned, connect
    with connect() as conn:
        assign_unowned(conn, OWNER)
    return db_file


def naive_overview(conn, scope):
    """The numbers computed one query at a time, as overview() did before D71."""
    from web import queries as q
    w, a = q._scope(scope)
    fj = f"FROM feedback f JOIN calls c ON c.id = f.call_id WHERE {w}"
    one = lambda sql: conn.execute(sql, a).fetchone()[0]  # noqa: E731
    total = one(f"SELECT COUNT(*) FROM calls c WHERE {w}")
    return {
        "calls": total,
        "with_feedback": one(f"SELECT COUNT(*) {fj} AND feedback_depth != 'none'"),
        "rating_n": one(f"SELECT COUNT(overall_rating) {fj}"),
        "sentiment": {s: one(f"SELECT COUNT(*) {fj} AND overall_sentiment = '{s}'") for s in q.SENTIMENTS + ["unknown"]},
        "follow_ups": one(f"SELECT COUNT(*) {fj} AND follow_up_needed = 1"),
        "open_escalations": one(f"SELECT COUNT(*) FROM escalations e JOIN calls c ON c.id = e.call_id "
                                f"WHERE {w} AND e.status = 'open'"),
        "pending_callbacks": one(f"SELECT COUNT(*) FROM calls c WHERE {w} AND callback_time IS NOT NULL"),
        "extraction": dict(conn.execute(f"SELECT extraction_status, COUNT(*) FROM calls c WHERE {w} GROUP BY 1",
                                        a).fetchall()),
        "dropped_quotes": one(f"SELECT COALESCE(SUM(dropped_quotes), 0) {fj}"),
    }


@pytest.mark.parametrize("scope", [None, {"owner": OWNER}, {"owner": "nobody@example.com"},
                                   {"owner": OWNER, "since": "2099-01-01 00:00:00"}])
def test_the_one_query_overview_gives_the_same_numbers(demo, scope):
    from db.database import connect
    from web import queries as q
    with connect() as conn:
        got, want = q.overview(conn, scope), naive_overview(conn, scope)
    assert {k: got[k] for k in want} == want


def test_the_overview_is_one_round_trip(demo):
    from db.database import connect
    from web import queries as q
    with connect() as conn:
        seen = []
        real = conn.execute
        conn.execute = lambda *a, **k: seen.append(a[0]) or real(*a, **k)  # type: ignore[method-assign]
        q.overview(conn, {"owner": OWNER})
    assert len(seen) == 1


def test_parallel_overview_matches_computing_it_in_order(demo):
    from db.database import connect
    from web import app as webapp
    from web import queries as q
    got = webapp.api_overview(owner=OWNER)
    with connect() as conn:
        qs = {"owner": OWNER}
        assert got["overview"] == q.overview(conn, qs)
        assert got["calls"] == q.recent_calls(conn, 10, qs)
        assert got["open_issues"] == q.open_issues(conn, scope=qs)
        assert got["per_day"] == q.calls_per_day(conn, qs)
        assert got["scope"]["campaigns"] == webapp.get_scope(conn, None, None, OWNER)["campaigns"]


def test_an_unknown_campaign_in_the_url_means_all(demo):
    from web import app as webapp
    everything = webapp.api_overview(owner=OWNER)
    odd = webapp.api_overview(campaign="not-a-campaign", owner=OWNER)
    assert odd["scope"]["campaign"] is None and odd["overview"] == everything["overview"]
    calls = webapp.api_calls(campaign="not-a-campaign", owner=OWNER)
    assert calls["total"] == webapp.api_calls(owner=OWNER)["total"]


def test_the_calls_total_holds_past_the_last_page(demo):
    from db.database import connect
    from web import queries as q
    with connect() as conn:
        first = q.search_calls(conn, {"owner": OWNER}, limit=5)
        past = q.search_calls(conn, {"owner": OWNER}, limit=5, offset=10_000)
    assert first["total"] > 5 and past == {"calls": [], "total": first["total"]}
    assert "total_rows" not in first["calls"][0]


def test_read_only_requests_skip_the_commit(monkeypatch):
    from db import database as db
    events = []

    class FakeRaw:
        closed = False
        autocommit = False

        class info:  # noqa: N801
            from psycopg.pq import TransactionStatus
            transaction_status = TransactionStatus.IDLE

        def __setattr__(self, k, v):
            events.append((k, v))
            object.__setattr__(self, k, v)

        def rollback(self): events.append("rollback")
        def close(self): ...

    class FakeConn:
        dialect = "postgres"

        def __init__(self, url):
            self.raw = FakeRaw()

        def commit(self): events.append("commit")
        def close(self): ...

    monkeypatch.setattr(db, "PostgresConn", FakeConn)
    monkeypatch.setattr(db, "_PG_READY", {"postgres://x"})
    monkeypatch.setattr(db, "_last_backfill", {"postgres://x": 1e18})
    monkeypatch.setattr(db, "_pool", {})
    with db.connect(url="postgres://x", read_only=True):
        events.append("query")
    # the setup commit is a no-op on an idle connection; no commit after the queries
    assert events == ["commit", ("autocommit", True), "query", ("autocommit", False)]


def test_me_is_one_round_trip(demo, monkeypatch):
    from web.app import app
    from web.auth import require_user
    from db import database as db
    app.dependency_overrides[require_user] = lambda: {"id": "u", "email": OWNER}
    seen = []
    real = db._SQLiteConn.execute

    def counting(self, sql, *a, **k):
        if "sqlite_master" not in sql and "PRAGMA" not in sql and "CREATE" not in sql and "UPDATE" not in sql \
                and not sql.lstrip().startswith(("INSERT", "SELECT COUNT(*) FROM customers", "SELECT COUNT(*) FROM campaigns",
                                                 "SELECT id FROM campaigns")):
            seen.append(sql)
        return real(self, sql, *a, **k)

    monkeypatch.setattr(db._SQLiteConn, "execute", counting)
    try:
        me = TestClient(app).get("/api/me").json()
    finally:
        app.dependency_overrides.clear()
    assert me["is_demo"] is True and "demo" not in me["setup"]
    assert len(seen) == 1
