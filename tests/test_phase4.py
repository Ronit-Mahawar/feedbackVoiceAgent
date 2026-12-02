"""Phase 4 tests: dashboard pages, API numbers, escaping of customer speech, actions."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def demo(tmp_path, monkeypatch):
    db = tmp_path / "demo.db"
    monkeypatch.setenv("FEEDBACK_DB", str(db))
    from db import demo as demo_mod
    demo_mod.build(db)
    demo_mod.check_quotes(db)
    from web.app import app
    return TestClient(app)


@pytest.fixture()
def empty(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "empty.db"))
    from web.app import app
    return TestClient(app)


def test_overview_numbers_match_demo_data(demo):
    ov = demo.get("/api/overview").json()["overview"]
    assert ov["calls"] == 12 and ov["with_feedback"] == 8
    assert ov["rating_n"] == 3 and ov["rating_avg"] == pytest.approx(7.7)   # (4 + 9 + 10) / 3
    assert ov["open_escalations"] == 2 and ov["is_demo"] is True
    assert ov["sentiment"] == {"positive": 3, "mixed": 2, "neutral": 1, "negative": 2, "unknown": 0}


def test_pages_render(demo):
    page = demo.get("/")
    assert page.status_code == 200
    assert "Demo data." in page.text and "What customers talk about" in page.text
    assert 'class="active"' in page.text  # nav highlight survives template inheritance
    calls = demo.get("/api/calls").json()
    detail = demo.get(f"/calls/{calls[0]['id']}")
    assert detail.status_code == 200 and "Transcript" in detail.text
    assert demo.get("/escalations").status_code == 200
    assert demo.get("/calls/does-not-exist").status_code == 404


def test_empty_database_renders(empty):
    page = empty.get("/")
    assert page.status_code == 200 and "No calls yet" in page.text
    assert "Demo data." not in page.text


def test_customer_speech_is_escaped(empty):
    """Transcripts are untrusted input. A customer (or an STT mishearing) must never
    be able to inject markup into the dashboard."""
    from db.database import connect, save_feedback, upsert_call
    payload = '<script>alert("x")</script><img src=x onerror=alert(1)>'
    with connect() as conn:
        upsert_call(conn, {"id": "xss", "customer_id": "c001", "channel": "text", "duration_s": 9,
                           "outcome": "completed", "callback_time": None,
                           "turns": [{"speaker": "customer", "text": payload}]})
        save_feedback(conn, "xss", {
            "feedback_depth": "partial", "overall_sentiment": "neutral", "overall_rating": None,
            "would_recommend": "not_asked", "languages_used": ["english"], "summary": payload,
            "topics": [{"topic": "other", "sentiment": "neutral", "summary": payload, "quote": payload}],
            "issues": [], "suggestions": [payload], "follow_up_needed": False, "follow_up_reason": None,
        }, model="test", dropped_quotes=0)
    for url in ("/calls/xss", "/"):
        html = empty.get(url).text
        assert "<script>alert" not in html and "<img src=x" not in html
        assert "&lt;script&gt;" in html


def test_resolve_escalation(demo):
    open_before = demo.get("/api/overview").json()["overview"]["open_escalations"]
    r = demo.post("/escalations/ESC-4217/resolve", follow_redirects=False,
                  headers={"referer": "https://evil.example/phish"})
    assert r.status_code == 303 and r.headers["location"] == "/escalations"  # no open redirect
    assert demo.get("/api/overview").json()["overview"]["open_escalations"] == open_before - 1
    demo.post("/escalations/ESC-4217/resolve")  # idempotent
    assert demo.get("/api/overview").json()["overview"]["open_escalations"] == open_before - 1


def test_latency_panel_reads_voice_logs(demo, tmp_path, monkeypatch):
    import json

    import web.app as webapp
    call_id = demo.get("/api/calls").json()[0]["id"]
    (tmp_path / call_id).mkdir()
    (tmp_path / call_id / "latency.jsonl").write_text(
        "\n".join(json.dumps({"t": i, "total_ms": ms}) for i, ms in enumerate([700, 900, 800, 2100])))
    monkeypatch.setattr(webapp, "CALLS_DIR", tmp_path)
    html = demo.get(f"/calls/{call_id}").text
    assert "Response latency" in html and "850 ms" in html  # median of 700/800/900/2100


def test_landing_page_served_with_config(empty, monkeypatch):
    page = empty.get("/landing/")
    assert page.status_code == 200 and "charcha" in page.text.lower()
    assert 'data-link="demo"' in page.text and 'src="config.js"' in page.text
    assert empty.get("/landing/landing.css").status_code == 200
    assert empty.get("/landing/landing.js").status_code == 200
    cfg = empty.get("/landing/config.js")
    assert cfg.status_code == 200 and cfg.headers["content-type"].startswith("text/javascript")
    assert '"dashboardUrl": "/"' in cfg.text and "localhost:7860/client/" in cfg.text
    monkeypatch.setenv("VOICE_DEMO_URL", "https://demo.example.test/client/")
    assert "https://demo.example.test/client/" in empty.get("/landing/config.js").text
    assert empty.get("/landing", follow_redirects=False).status_code in (307, 308)
