"""Phone calls through Telnyx or Twilio (decision.md D52). The providers and the pipeline are faked."""
import io
import json
import os
import sys
import urllib.error
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import dial  # noqa: E402
from db.set_customer import set_customer  # noqa: E402


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC_test")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "auth_test_secret")
    monkeypatch.setenv("TWILIO_FROM_NUMBER", "+15550001111")
    monkeypatch.setenv("PHONE_PUBLIC_HOST", "https://abc.ngrok-free.app/")
    monkeypatch.setenv("PHONE_PROVIDER", "twilio")
    for var in ("TELNYX_API_KEY", "TELNYX_CONNECTION_ID", "TELNYX_FROM_NUMBER"):
        monkeypatch.delenv(var, raising=False)
    from db.database import connect
    with connect() as conn:  # seeds the sample customers; c005 consents, c004 doesn't
        set_customer(conn, "c005", {"phone": "+919800000005"})
    return tmp_path


# ---------- tokens ----------

def test_token_round_trip_and_single_use(env):
    used = {}
    t = dial.make_token("c005")
    assert dial.verify_token(t, used) == "c005"
    assert dial.verify_token(t, used) is None  # replay


def test_token_rejects_tampering_expiry_and_another_secret(env, monkeypatch):
    t = dial.make_token("c005")
    payload, sig = t.rsplit(".", 1)
    assert dial.verify_token(payload + "." + "0" * len(sig), {}) is None
    assert dial.verify_token("garbage", {}) is None
    assert dial.verify_token(t, {}, now=dial.time.time() + dial.TOKEN_SECS + 5) is None
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "a_different_account")
    assert dial.verify_token(t, {}) is None


def test_spent_tokens_are_forgotten_after_expiry(env):
    used = {}
    dial.verify_token(dial.make_token("c005"), used)
    assert len(used) == 1
    dial.verify_token("x.y", used, now=dial.time.time() + dial.TOKEN_SECS + 5)
    assert used == {}


# ---------- placing the call ----------

def _fake_twilio(sent):
    def post(url, headers, data):
        sent.update(url=url, headers=headers, form=dict(urllib.parse.parse_qsl(data.decode())))
        if "fail" in sent:
            raise urllib.error.HTTPError(url, 400, "x", {}, io.BytesIO(json.dumps({"code": sent["fail"]}).encode()))
        return {"sid": "CA123", "status": "queued"}
    return post


def test_dials_the_customer_with_a_stream_url_only_phone_py_accepts(env):
    sent = {}
    r = dial.place_call("c005", post=_fake_twilio(sent), check_server=lambda h: True)
    assert r["call_id"] == "CA123" and r["to"] == "+91********05" and r["provider"] == "twilio"
    assert sent["headers"]["Authorization"].startswith("Basic ")
    assert sent["url"] == "https://api.twilio.com/2010-04-01/Accounts/AC_test/Calls.json"
    assert sent["form"]["To"] == "+919800000005" and sent["form"]["From"] == "+15550001111"
    twiml = sent["form"]["Twiml"]
    prefix = '<Response><Connect><Stream url="wss://abc.ngrok-free.app/ws/'
    assert twiml.startswith(prefix)
    token = twiml[len(prefix):].split('"')[0]
    assert dial.verify_token(token, {}) == "c005"
    assert "auth_test_secret" not in twiml


def test_refuses_customers_without_consent_or_a_real_number(env):
    with pytest.raises(dial.DialError, match="not consented"):
        dial.place_call("c004", post=_fake_twilio({}), check_server=lambda h: True)
    with pytest.raises(dial.DialError, match="Unknown customer"):
        dial.place_call("nobody", post=_fake_twilio({}), check_server=lambda h: True)
    from db.database import connect
    with connect() as conn:
        conn.execute("UPDATE customers SET phone = '98000' WHERE id = 'c005'")
    with pytest.raises(dial.DialError, match=r"\+<country><number>"):
        dial.place_call("c005", post=_fake_twilio({}), check_server=lambda h: True)


def test_explains_setup_problems_before_calling(env, monkeypatch):
    sent = {}
    with pytest.raises(dial.DialError, match="Can't reach the phone server"):
        dial.place_call("c005", post=_fake_twilio(sent), check_server=lambda h: False)
    monkeypatch.delenv("TWILIO_FROM_NUMBER")
    with pytest.raises(dial.DialError, match="TWILIO_FROM_NUMBER"):
        dial.place_call("c005", post=_fake_twilio(sent), check_server=lambda h: True)
    assert "url" not in sent


@pytest.mark.parametrize("code,words", [(21219, "Verified Caller IDs"), (21215, "Geo permissions"),
                                        (20003, "Auth Token"), (99999, "error 99999")])
def test_twilio_errors_in_plain_words(env, code, words):
    with pytest.raises(dial.DialError, match=words):
        dial.place_call("c005", post=_fake_twilio({"fail": code}), check_server=lambda h: True)


# ---------- Telnyx ----------

@pytest.fixture()
def telnyx(env, monkeypatch):
    monkeypatch.delenv("PHONE_PROVIDER")  # picked automatically because TELNYX_API_KEY is set
    monkeypatch.setenv("TELNYX_API_KEY", "KEY_test_telnyx")
    monkeypatch.setenv("TELNYX_CONNECTION_ID", "conn_123")
    monkeypatch.setenv("TELNYX_FROM_NUMBER", "+15550002222")


def _fake_telnyx(sent):
    def post(url, headers, data):
        sent.update(url=url, headers=headers, body=json.loads(data))
        if "fail" in sent:
            err = {"code": "90018", "title": "Call not allowed", "detail": "Destination blocked"}
            raise urllib.error.HTTPError(url, sent["fail"], "x", {},
                                         io.BytesIO(json.dumps({"errors": [err]}).encode()))
        return {"data": {"call_control_id": "v3:abc", "is_alive": True}}
    return post


def test_telnyx_is_used_when_its_key_is_set_and_streams_to_phone_py(telnyx):
    assert dial.provider() == "telnyx"
    sent = {}
    r = dial.place_call("c005", post=_fake_telnyx(sent), check_server=lambda h: True)
    assert r == {"provider": "telnyx", "call_id": "v3:abc", "status": "dialing",
                 "to": "+91********05", "customer": "Ronit Mahawar"}
    assert sent["url"] == "https://api.telnyx.com/v2/calls"
    assert sent["headers"]["Authorization"] == "Bearer KEY_test_telnyx"
    b = sent["body"]
    assert (b["connection_id"], b["to"], b["from"]) == ("conn_123", "+919800000005", "+15550002222")
    assert b["stream_bidirectional_mode"] == "rtp" and b["stream_bidirectional_codec"] == "PCMU"
    prefix = "wss://abc.ngrok-free.app/ws/"
    assert b["stream_url"].startswith(prefix)
    assert dial.verify_token(b["stream_url"][len(prefix):], {}) == "c005"
    assert "KEY_test_telnyx" not in b["stream_url"]


def test_telnyx_setup_and_refusals_are_explained(telnyx, monkeypatch):
    with pytest.raises(dial.DialError, match="Destination blocked.*outbound voice profile"):
        dial.place_call("c005", post=_fake_telnyx({"fail": 403}), check_server=lambda h: True)
    with pytest.raises(dial.DialError, match="rejected TELNYX_API_KEY"):
        dial.place_call("c005", post=_fake_telnyx({"fail": 401}), check_server=lambda h: True)
    monkeypatch.delenv("TELNYX_CONNECTION_ID")
    sent = {}
    with pytest.raises(dial.DialError, match="TELNYX_CONNECTION_ID"):
        dial.place_call("c005", post=_fake_telnyx(sent), check_server=lambda h: True)
    assert "url" not in sent


def test_tokens_are_tied_to_the_provider_secret(telnyx, monkeypatch):
    t = dial.make_token("c005")
    monkeypatch.setenv("PHONE_PROVIDER", "twilio")  # signed with the Telnyx key, checked with Twilio's
    assert dial.verify_token(t, {}) is None
    monkeypatch.setenv("PHONE_PROVIDER", "nope")
    with pytest.raises(dial.DialError, match="telnyx or twilio"):
        dial.provider()


# ---------- the phone server ----------

@pytest.fixture()
def phone(env, monkeypatch):
    # agent/bot.py loads .env with override=True on import; keep the test environment as it was.
    saved = dict(os.environ)
    try:
        import phone as phone_mod
    finally:
        os.environ.clear()
        os.environ.update(saved)
    started = {}

    async def fake_transport(args, params):
        started["body"] = args.body
        started["params"] = params
        args.transport_type = "twilio"  # what create_transport records after reading the start message
        return "transport"

    async def fake_run_bot(transport, customer, handle_sigint, channel):
        started.update(customer=customer["id"], channel=channel, sigint=handle_sigint)

    monkeypatch.setattr(phone_mod, "create_transport", fake_transport)
    monkeypatch.setattr(phone_mod.agent_bot, "run_bot", fake_run_bot)
    phone_mod._used_tokens.clear()
    from fastapi.testclient import TestClient
    return TestClient(phone_mod.app), started


def _rejected(client, path):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(path) as ws:
            ws.receive_text()
    return e.value.code


def test_only_healthz_and_token_stream_exist(phone):
    client, started = phone
    assert client.get("/healthz").json() == {"ok": True}
    for path in ("/", "/start", "/client/", "/api/offer", "/docs", "/openapi.json"):
        assert client.get(path).status_code == 404, path
    assert client.post("/start").status_code == 404
    assert client.post("/telnyx/events", json={"data": {"event_type": "call.answered"}}).json() == {"ok": True}
    assert _rejected(client, "/ws/not-a-token") == 4003
    assert started == {}


def test_a_dialed_token_starts_the_agent_once(phone):
    client, started = phone
    token = dial.make_token("c005")
    with client.websocket_connect(f"/ws/{token}"):
        pass
    assert started["customer"] == "c005" and started["channel"] == "twilio"
    assert started["body"] == {"customer_id": "c005"} and started["sigint"] is False
    assert "twilio" in started["params"]
    started.clear()
    assert _rejected(client, f"/ws/{token}") == 4003  # replay
    assert started == {}


def test_withdrawn_consent_is_checked_again_when_they_answer(phone):
    client, started = phone
    token = dial.make_token("c005")
    from db.database import connect
    with connect() as conn:
        conn.execute("UPDATE customers SET consented = 0 WHERE id = 'c005'")
    assert _rejected(client, f"/ws/{token}") == 4003
    assert started == {}


def test_bot_has_phone_audio_settings():
    saved = dict(os.environ)
    try:
        import bot
    finally:
        os.environ.clear()
        os.environ.update(saved)
    for provider in ("twilio", "telnyx"):
        params = bot.transport_params[provider]()
        assert params.audio_in_enabled and params.audio_out_enabled and params.audio_in_filter is not None


# ---------- setting real numbers ----------

def test_set_customer_adds_and_updates_in_the_database_only(env):
    from db.database import connect, get_customer
    seed = (ROOT / "data" / "customers.json").read_text()
    with connect() as conn:
        assert set_customer(conn, "c006", {"name": "Amit", "phone": "+91 98000 00006",
                                           "product": "kettle", "consented": True}) == "added"
        assert set_customer(conn, "c006", {"consented": False}) == "updated"
        c = get_customer(conn, "c006")
        assert c["phone"] == "+919800000006" and c["consented"] is False
        with pytest.raises(ValueError, match=r"\+<country code>"):
            set_customer(conn, "c006", {"phone": "9800000006"})
        with pytest.raises(ValueError, match="give --name and --phone"):
            set_customer(conn, "c007", {"name": "No phone"})
    assert (ROOT / "data" / "customers.json").read_text() == seed
