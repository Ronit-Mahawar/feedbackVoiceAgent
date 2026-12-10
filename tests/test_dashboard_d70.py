"""D70: a faster dashboard (reused Postgres connections, a light /api/me) and the production
pages' API: calls search with filters and paging, CSV export, calls per day, date ranges, a
call's recording and timeline, and retrying a failed extraction."""
import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OWNER = "owner@example.com"


@pytest.fixture()
def api(tmp_path, monkeypatch):
    db_file = tmp_path / "demo.db"
    monkeypatch.setenv("FEEDBACK_DB", str(db_file))
    from db import demo as demo_mod
    demo_mod.build(db_file)
    from db.database import assign_unowned, connect
    with connect() as conn:
        assign_unowned(conn, OWNER)
    from web.app import app
    from web.auth import require_user
    app.dependency_overrides[require_user] = lambda: {"id": "u", "email": OWNER}
    yield TestClient(app)
    app.dependency_overrides.clear()


# ---------- speed ----------

def test_me_no_longer_runs_the_whole_overview(api, monkeypatch):
    from web import queries as q
    monkeypatch.setattr(q, "overview", lambda *a, **k: pytest.fail("/api/me ran the overview"))
    me = api.get("/api/me").json()
    assert me["is_demo"] is True and me["setup"]["campaigns"] == 1 and me["setup"]["calls"] > 0


def test_postgres_connections_are_reused(monkeypatch):
    from db import database as db

    class FakeRaw:
        closed = False

        class info:  # noqa: N801  psycopg's attribute name
            from psycopg.pq import TransactionStatus
            transaction_status = TransactionStatus.IDLE

        def commit(self): ...
        def rollback(self): ...
        def close(self): FakeRaw.closed = True

    opened = []

    class FakeConn:
        dialect = "postgres"

        def __init__(self, url):
            opened.append(url)
            self.raw = FakeRaw()

        def commit(self): ...
        def close(self): ...

    monkeypatch.setattr(db, "PostgresConn", FakeConn)
    monkeypatch.setattr(db, "_PG_READY", {"postgres://x"})  # schema already set up
    monkeypatch.setattr(db, "_last_backfill", {"postgres://x": 1e18})
    monkeypatch.setattr(db, "_pool", {})
    for _ in range(3):
        with db.connect(url="postgres://x"):
            pass
    assert opened == ["postgres://x"]  # one connection, used three times


# ---------- the Calls page ----------

def test_calls_are_paged_with_a_total(api):
    r = api.get("/api/calls?per_page=5").json()
    assert len(r["calls"]) == 5 and r["total"] > 5 and r["page"] == 1
    second = api.get("/api/calls?per_page=5&page=2").json()["calls"]
    assert {c["id"] for c in second}.isdisjoint({c["id"] for c in r["calls"]})


def test_calls_filter_by_outcome_sentiment_status_and_search(api):
    everything = api.get("/api/calls?per_page=100").json()["calls"]
    some = everything[0]
    by_outcome = api.get(f"/api/calls?outcome={some['outcome']}&per_page=100").json()["calls"]
    assert by_outcome and all(c["outcome"] == some["outcome"] for c in by_outcome)
    negative = api.get("/api/calls?sentiment=negative&per_page=100").json()["calls"]
    assert all(c["overall_sentiment"] == "negative" for c in negative)
    done = api.get("/api/calls?status=done&per_page=100").json()["calls"]
    assert done and all(c["extraction_status"] == "done" for c in done)
    name = some["name"].split()[0].upper()  # search ignores case
    found = api.get(f"/api/calls?search={name}&per_page=100").json()["calls"]
    assert found and all(name.lower() in c["name"].lower() or name.lower() in (c["summary"] or "").lower()
                         or name.lower() in (c["product"] or "").lower() for c in found)


def test_date_range_keeps_only_recent_calls(api):
    from db.database import connect
    with connect() as conn:
        conn.execute("UPDATE calls SET created_at = '2020-01-01 10:00:00' WHERE id = (SELECT MIN(id) FROM calls)")
    everything = api.get("/api/calls?per_page=100").json()["total"]
    recent = api.get("/api/calls?days=30&per_page=100").json()
    assert recent["total"] == everything - 1
    assert api.get("/api/calls?days=12345&per_page=100").json()["total"] == everything  # unknown range: all time


def test_csv_export_follows_the_filters_and_defuses_formulas(api):
    from db.database import connect
    with connect() as conn:
        conn.execute("UPDATE feedback SET summary = '=HYPERLINK(\"x\")' WHERE call_id = (SELECT MIN(call_id) FROM feedback)")
    r = api.get("/api/calls/export?status=done")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("id,created_at,name,phone")
    assert len(lines) - 1 == api.get("/api/calls?status=done&per_page=100").json()["total"]
    assert "'=HYPERLINK" in r.text and ',=HYPERLINK' not in r.text  # spreadsheets won't run it


def test_overview_has_calls_per_day(api):
    per_day = api.get("/api/overview").json()["per_day"]
    assert per_day and sum(d["calls"] for d in per_day) == api.get("/api/calls").json()["total"]
    assert all(d["feedback"] <= d["calls"] for d in per_day)


# ---------- one call ----------

def _write_call_files(call_id: str, with_audio=True):
    d = ROOT / "calls" / call_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "events.jsonl").write_text(json.dumps({"t": 1.0, "kind": "stt_final", "text": "Haan ji"}) + "\n")
    (d / "audio.json").write_text(json.dumps({"starts_at_t": 0.5}))
    if with_audio:
        (d / "audio.wav").write_bytes(b"RIFF....WAVE")
    return d


def test_recording_and_timeline_are_served_only_to_the_owner(api):
    import shutil
    from db.database import connect
    call_id = "20991231-235959-ab12"  # how the bot names a call; the demo's ids are different
    with connect() as conn:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(calls)")]
        rest = [c for c in cols if c != "id"]
        conn.execute(f"INSERT INTO calls (id, {', '.join(rest)}) SELECT ?, {', '.join(rest)} FROM calls LIMIT 1",
                     (call_id,))
    d = _write_call_files(call_id)
    try:
        detail = api.get(f"/api/calls/{call_id}").json()
        assert detail["has_audio"] and detail["has_events"]
        assert api.get(f"/api/calls/{call_id}/audio").content == b"RIFF....WAVE"
        ev = api.get(f"/api/calls/{call_id}/events").json()
        assert ev["events"][0]["text"] == "Haan ji" and ev["audio_starts_at"] == 0.5
        from web.app import app
        from web.auth import require_user
        app.dependency_overrides[require_user] = lambda: {"id": "x", "email": "someone@else.com"}
        assert api.get(f"/api/calls/{call_id}/audio").status_code == 404
    finally:
        shutil.rmtree(d)


def test_odd_call_ids_never_reach_the_filesystem():
    from web.app import _call_file
    assert _call_file("../../.env", "audio.wav") is None
    assert _call_file("20261211-020247-7ab6/../..", "audio.wav") is None


def test_retry_extraction_only_for_failed_calls(api, monkeypatch):
    from db.database import connect
    with connect() as conn:
        done_id = conn.execute("SELECT id FROM calls WHERE extraction_status = 'done' LIMIT 1").fetchone()[0]
        conn.execute("UPDATE calls SET extraction_status = 'failed', extraction_error = '402 credits' WHERE id = ?",
                     (done_id,))
    import extraction.ingest as ingest
    monkeypatch.setattr(ingest, "reextract_from_db", lambda call_id: {"call_id": call_id, "status": "done"})
    assert api.post(f"/api/calls/{done_id}/extract").json() == {"call_id": done_id, "status": "done"}
    with connect() as conn:
        conn.execute("UPDATE calls SET extraction_status = 'done' WHERE id = ?", (done_id,))
    assert api.post(f"/api/calls/{done_id}/extract").status_code == 409  # nothing to retry
    monkeypatch.setattr(ingest, "reextract_from_db", lambda call_id: {"status": "failed", "error": "402 credits"})
    with connect() as conn:
        conn.execute("UPDATE calls SET extraction_status = 'failed' WHERE id = ?", (done_id,))
    bad = api.post(f"/api/calls/{done_id}/extract")
    assert bad.status_code == 502 and "402" in bad.json()["detail"]["message"]
