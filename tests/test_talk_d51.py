"""Browser calls on Pipecat Cloud from the dashboard (decision.md D51). Pipecat is faked."""
import io
import json
import urllib.error

import pytest

from tests.test_api_auth import api, h  # noqa: F401  (fixtures)
from web import talk


@pytest.fixture()
def pipecat(monkeypatch):
    """Records what the API sends to Pipecat Cloud and answers like it does."""
    sent = {}

    def fake_post(url, key, payload):
        sent.update(url=url, key=key, payload=payload)
        if sent.get("fail"):
            raise urllib.error.HTTPError(url, sent["fail"], "x", {}, io.BytesIO(b"{}"))
        return {"dailyRoom": "https://x.daily.co/room", "dailyToken": "tok", "sessionId": "s1"}

    monkeypatch.setattr(talk, "_post", fake_post)
    monkeypatch.setattr(talk.start_session, "__defaults__", (fake_post,))
    monkeypatch.setenv("PIPECAT_PUBLIC_KEY", "pk_test_123")
    monkeypatch.setenv("PIPECAT_AGENT", "feedback-agent")
    return sent


def _consented(api, h):
    return api.get("/api/talk", headers=h).json()["customers"]


def test_talk_needs_login(api, pipecat):
    assert api.get("/api/talk").status_code == 401
    assert api.post("/api/talk/start", json={"customer_id": "x"}).status_code == 401
    assert "url" not in pipecat


def test_lists_only_consented_customers(api, h, pipecat):
    from db.database import connect, list_customers
    with connect() as conn:
        everyone = list_customers(conn)
    body = api.get("/api/talk", headers=h).json()
    assert body["configured"] is True
    assert {c["id"] for c in body["customers"]} == {c["id"] for c in everyone if c["consented"]}
    assert not any("phone" in c for c in body["customers"])


def test_start_sends_the_customer_and_returns_only_the_room(api, h, pipecat):
    cid = _consented(api, h)[0]["id"]
    r = api.post("/api/talk/start", json={"customer_id": cid}, headers=h)
    assert r.status_code == 200
    assert r.json() == {"mode": "cloud", "url": "https://x.daily.co/room", "token": "tok", "session_id": "s1"}
    assert pipecat["url"] == "https://api.pipecat.daily.co/v1/public/feedback-agent/start"
    assert pipecat["payload"]["body"] == {"customer_id": cid}
    assert pipecat["payload"]["createDailyRoom"] is True
    assert "pk_test_123" not in r.text


def test_refuses_unknown_and_unconsented_customers(api, h, pipecat):
    from db.database import connect
    assert api.post("/api/talk/start", json={"customer_id": "nope"}, headers=h).status_code == 404
    cid = _consented(api, h)[0]["id"]
    with connect() as conn:
        conn.execute("UPDATE customers SET consented = 0 WHERE id = ?", (cid,))
    r = api.post("/api/talk/start", json={"customer_id": cid}, headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "not_consented"
    assert "url" not in pipecat


def test_off_without_a_key(api, h, pipecat, monkeypatch):
    monkeypatch.delenv("PIPECAT_PUBLIC_KEY")
    assert api.get("/api/talk", headers=h).json()["configured"] is False
    cid = _consented(api, h)[0]["id"]
    r = api.post("/api/talk/start", json={"customer_id": cid}, headers=h)
    assert r.status_code == 503 and r.json()["detail"]["code"] == "talk_not_configured"


@pytest.mark.parametrize("status,code", [(429, "agent_busy"), (409, "agent_busy"), (401, "pipecat_error")])
def test_pipecat_errors_are_explained(api, h, pipecat, status, code):
    pipecat["fail"] = status
    cid = _consented(api, h)[0]["id"]
    r = api.post("/api/talk/start", json={"customer_id": cid}, headers=h)
    assert r.json()["detail"]["code"] == code
    assert "pk_test_123" not in json.dumps(r.json())


def test_public_app_serves_talk_too(api, h, pipecat):
    """The internet-facing app (Cloud Run) has the routes too: 200, not 404."""
    from fastapi.testclient import TestClient
    from web.public import app
    public = TestClient(app)
    assert public.get("/api/talk", headers=h).status_code == 200
    cid = _consented(api, h)[0]["id"]
    assert public.post("/api/talk/start", json={"customer_id": cid}, headers=h).status_code == 200
