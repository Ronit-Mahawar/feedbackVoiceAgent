"""D74: calls from the dashboard through each business's own Plivo sub-account. Plivo and the
voice pipeline are faked; the signed links, the encryption and Plivo's signature check are real."""
import base64
import hashlib
import hmac
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from db import database as db  # noqa: E402
from telephony import plivo, vault  # noqa: E402
from tests.test_api_auth import api, h, token  # noqa: E402,F401  (fixtures)

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
HOST = "voice.example.com"
SUB = "SAABCDEFGHIJKLMNOPQR"   # a sub-account's Auth ID
MAIN = "MAABCDEFGHIJKLMNOPQR"  # a main account's
OWNER = "owner@example.com"


@pytest.fixture()
def keys(monkeypatch):
    monkeypatch.setenv("PHONE_SECRETS_KEY", KEY)
    monkeypatch.setenv("PHONE_PUBLIC_HOST", f"https://{HOST}/")


class FakePlivo:
    """Stands in for telephony.plivo.send: records each request; `replies` overrides answers."""

    def __init__(self):
        self.requests: list[dict] = []
        self.replies: list[tuple[str, str, tuple[int, dict]]] = []  # (method, url contains, reply)

    def __call__(self, method, url, auth_id, token, body=None):
        self.requests.append({"method": method, "url": url, "auth_id": auth_id, "token": token, "body": body})
        for m, part, reply in self.replies:
            if m == method and part in url:
                return reply
        if method == "POST":
            return 201, {"message": "call fired", "request_uuid": "req-1", "api_id": "api-1"}
        return 200, {"auth_id": auth_id}


@pytest.fixture()
def fake_plivo(monkeypatch):
    fake = FakePlivo()
    monkeypatch.setattr(plivo, "send", fake)
    return fake


def plivo_headers(path: str, params: dict, auth_token: str = "tok_sub", nonce: str = "n-1") -> dict:
    text = f"{plivo._signed_text(f'https://{HOST}{path}', params)}.{nonce}"
    sig = base64.b64encode(hmac.new(auth_token.encode(), text.encode(), hashlib.sha256).digest()).decode()
    return {"X-Plivo-Signature-V3": sig, "X-Plivo-Signature-V3-Nonce": nonce}


# ---------- the token at rest, and the call links ----------

def test_the_token_is_encrypted_and_needs_the_same_key(keys, monkeypatch):
    blob = vault.encrypt("tok_sub")
    assert "tok_sub" not in blob and blob.startswith("v1.")
    assert vault.encrypt("tok_sub") != blob  # a fresh nonce every time
    assert vault.decrypt(blob) == "tok_sub"
    monkeypatch.setenv("PHONE_SECRETS_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    with pytest.raises(vault.VaultError, match="Connect the number again"):
        vault.decrypt(blob)


def test_the_server_says_what_it_still_needs(monkeypatch):
    monkeypatch.delenv("PHONE_SECRETS_KEY", raising=False)
    monkeypatch.setenv("PHONE_PUBLIC_HOST", "")
    missing = " ".join(vault.missing_settings())
    assert "PHONE_SECRETS_KEY isn't set" in missing and "PHONE_PUBLIC_HOST" in missing
    monkeypatch.setenv("PHONE_SECRETS_KEY", "too-short")
    assert "32 bytes" in " ".join(vault.missing_settings())


def test_links_are_signed_for_one_purpose_and_expire(keys, monkeypatch):
    link = vault.sign({"c": "c005", "o": OWNER, "a": "da_1"}, "stream", 300)
    data = vault.read(link, "stream")
    assert (data["c"], data["o"], data["a"]) == ("c005", OWNER, "da_1")
    assert vault.read(link, "hangup") is None  # a stream link can't record a hang-up, and back
    payload, sig = link.rsplit(".", 1)
    assert vault.read(f"{payload}.{'0' * len(sig)}", "stream") is None
    assert vault.read("garbage", "stream") is None
    assert vault.read(link, "stream", now=vault.time.time() + 301) is None
    monkeypatch.setenv("PHONE_SECRETS_KEY", base64.urlsafe_b64encode(b"x" * 32).decode())
    assert vault.read(link, "stream") is None


# ---------- Plivo: requests, signatures, XML ----------

def test_signature_matches_plivos_algorithm():
    """X-Plivo-Signature-V3, as Plivo's SDK builds it: the URL, then the POST parameters sorted by
    name as name+value, then "." and the nonce; HMAC-SHA256 with the Auth Token, base64."""
    def sig(text, key="tok"):
        return base64.b64encode(hmac.new(key.encode(), text.encode(), hashlib.sha256).digest()).decode()
    url = "https://voice.example.com/plivo/answer/abc"
    params = {"To": "919812345678", "CallUUID": "u-1", "From": "918012345678"}
    good = sig("https://voice.example.com/plivo/answer/abc?CallUUIDu-1From918012345678To919812345678.nonce-1")
    assert plivo.signature_ok(url, params, "nonce-1", good, "tok")
    assert plivo.signature_ok(url, params, "nonce-1", f"something-else, {good}", "tok")  # two tokens active
    assert not plivo.signature_ok(url, params, "nonce-1", good, "another-token")
    assert not plivo.signature_ok(url, {**params, "To": "910000000000"}, "nonce-1", good, "tok")
    assert not plivo.signature_ok(url, params, None, good, "tok")
    # A query string is sorted and comes before the POST parameters, after a dot.
    assert plivo.signature_ok("https://h.example/p?b=2&a=1", {"CallUUID": "u-1"}, "n",
                              sig("https://h.example/p?a=1&b=2.CallUUIDu-1.n"), "tok")


def test_stream_xml_sends_two_way_phone_audio_to_the_link():
    xml = plivo.stream_xml("wss://voice.example.com/ws/abc.def")
    assert 'bidirectional="true"' in xml and 'keepCallAlive="true"' in xml
    assert 'contentType="audio/x-mulaw;rate=8000"' in xml
    assert ">wss://voice.example.com/ws/abc.def</Stream>" in xml
    assert "&lt;" in plivo.stream_xml("wss://x/<script>")  # escaped, whatever the link holds


def test_hangup_reasons_in_plain_words():
    assert plivo.hangup_reason({"HangupCauseName": "Busy Line"}) == "Busy"
    assert plivo.hangup_reason({"HangupCauseName": "Ring Timeout Reached"}) == "No answer"
    assert plivo.hangup_reason({"HangupCause": "USER_BUSY"}) == "Busy"
    assert plivo.hangup_reason({"HangupCauseName": "Unallocated number"}) == "Number not in service"
    assert plivo.hangup_reason({"HangupCauseName": "Something New"}) == "Something New"
    assert plivo.hangup_reason({}) is None


def test_place_call_sends_digits_and_both_urls(fake_plivo):
    uuid = plivo.place_call(SUB, "tok_sub", "+918012345678", "+919812345678",
                            "https://h/plivo/answer/x", "https://h/plivo/hangup/y")
    assert uuid == "req-1"
    r = fake_plivo.requests[-1]
    assert r["url"] == f"https://api.plivo.com/v1/Account/{SUB}/Call/" and r["auth_id"] == SUB
    assert r["body"]["from"] == "918012345678" and r["body"]["to"] == "919812345678"
    assert r["body"]["answer_url"] == "https://h/plivo/answer/x" and r["body"]["hangup_url"] == "https://h/plivo/hangup/y"
    assert r["body"]["answer_method"] == "POST" and r["body"]["ring_timeout"] == plivo.RING_SECS


@pytest.mark.parametrize("status,words", [
    (401, "didn't accept that Auth ID"), (403, "KYC is approved"),
    (429, "limiting calls"), (500, "had a problem"), (400, "from parameter is invalid")])
def test_plivo_refusals_in_plain_words(fake_plivo, status, words):
    fake_plivo.replies.append(("POST", "/Call/", (status, {"error": "from parameter is invalid"})))
    with pytest.raises(plivo.PlivoError, match=words):
        plivo.place_call(SUB, "t", "+918012345678", "+919812345678", "https://a", "https://b")


# ---------- the dashboard API: connecting a number ----------

def test_phone_page_says_what_the_server_still_needs(api, h, monkeypatch):
    monkeypatch.delenv("PHONE_SECRETS_KEY", raising=False)
    monkeypatch.delenv("PHONE_PUBLIC_HOST", raising=False)
    r = api.get("/api/phone", headers=h).json()
    assert r["account"] is None and len(r["missing"]) == 2
    r = api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "t", "number": "+918012345678"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "phone_not_ready"


def test_connecting_checks_the_login_and_number_with_plivo(api, h, keys, fake_plivo):
    bad = api.put("/api/phone", headers=h, json={"auth_id": MAIN, "auth_token": "t", "number": "08012345678"})
    problems = " ".join(bad.json()["detail"]["problems"])
    assert bad.status_code == 400 and "main Plivo account" in problems and "country code" in problems
    assert fake_plivo.requests == []  # nothing sent to Plivo for a form that's wrong anyway

    fake_plivo.replies.append(("GET", "/Number/", (404, {"error": "not found"})))
    r = api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "tok_sub", "number": "+91 80123 45678"})
    assert r.status_code == 400 and "isn't on this sub-account" in r.json()["detail"]["problems"][0]
    assert fake_plivo.requests[-1]["url"].endswith("/Number/918012345678/")

    fake_plivo.replies.clear()
    r = api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "tok_sub", "number": "+91 80123 45678"})
    assert r.status_code == 200
    assert r.json()["account"]["number"] == "+918012345678" and "tok_sub" not in r.text
    with db.connect() as conn:
        stored = db.get_phone_account(conn, OWNER)
    assert stored["auth_token"] != "tok_sub" and vault.decrypt(stored["auth_token"]) == "tok_sub"
    assert "tok_sub" not in api.get("/api/phone", headers=h).text


def test_a_wrong_login_is_explained_and_nothing_is_saved(api, h, keys, fake_plivo):
    fake_plivo.replies.append(("GET", "/Account/", (401, {"error": "authentication failed"})))
    r = api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "wrong", "number": "+918012345678"})
    assert r.status_code == 400 and "didn't accept that Auth ID" in r.json()["detail"]["problems"][0]
    assert api.get("/api/phone", headers=h).json()["account"] is None


def test_changing_the_number_keeps_the_saved_token(api, h, keys, fake_plivo):
    api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "tok_sub", "number": "+918012345678"})
    r = api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "", "number": "+918099999999"})
    assert r.status_code == 200 and r.json()["account"]["number"] == "+918099999999"
    assert fake_plivo.requests[-1]["token"] == "tok_sub"  # checked with the token saved before
    other = api.put("/api/phone", headers=h, json={"auth_id": "SAZZZZZZZZZZZZZZZZZZ", "auth_token": "", "number": "+918012345678"})
    assert other.status_code == 400 and "Auth Token" in other.json()["detail"]["problems"][0]


def test_each_workspace_has_its_own_number_and_can_disconnect(api, h, keys, fake_plivo):
    api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "tok_sub", "number": "+918012345678"})
    mate = {"Authorization": f"Bearer {token(email='Teammate@Example.com')}"}
    assert api.get("/api/phone", headers=mate).json()["account"] is None
    assert api.delete("/api/phone", headers=h).json()["account"] is None
    assert api.get("/api/phone", headers=h).json()["account"] is None


# ---------- the dashboard API: Call ----------

def _customer(api, h, consented=True, phone="+919812345678") -> str:
    camp = api.get("/api/campaigns", headers=h).json()[0]["id"]
    r = api.post("/api/customers", headers=h, json={"campaign_id": camp, "name": "Asha", "phone": phone,
                                                     "product": "Acme kettle", "consented": consented})
    return r.json()["id"]


@pytest.fixture()
def connected(api, h, keys, fake_plivo, monkeypatch):
    api.put("/api/phone", headers=h, json={"auth_id": SUB, "auth_token": "tok_sub", "number": "+918012345678"})
    import web.app as web_app
    monkeypatch.setattr(web_app, "_voice_server_up", lambda host: host == HOST)
    return fake_plivo


def test_call_rings_the_customer_from_the_business_number(api, h, connected):
    cid = _customer(api, h)
    r = api.post(f"/api/customers/{cid}/call", headers=h)
    assert r.status_code == 201
    attempt = r.json()
    assert attempt["status"] == "ringing" and attempt["request_uuid"] == "req-1"
    body = connected.requests[-1]["body"]
    assert connected.requests[-1]["auth_id"] == SUB and connected.requests[-1]["token"] == "tok_sub"
    assert body["from"] == "918012345678" and body["to"] == "919812345678"
    answer = body["answer_url"].removeprefix(f"https://{HOST}/plivo/answer/")
    hangup = body["hangup_url"].removeprefix(f"https://{HOST}/plivo/hangup/")
    link = vault.read(answer, "stream")
    assert (link["c"], link["o"], link["a"]) == (cid, OWNER, attempt["id"])
    assert vault.read(hangup, "hangup")["a"] == attempt["id"]

    again = api.post(f"/api/customers/{cid}/call", headers=h)
    assert again.status_code == 409 and again.json()["detail"]["code"] == "calling"
    listing = api.get("/api/customers", headers=h).json()
    assert listing["phone"] == {"connected": True, "number": "+918012345678"}
    assert listing["dials"][cid]["status"] == "ringing"


def test_call_refuses_before_ringing_anyone(api, h, connected, monkeypatch):
    no = _customer(api, h, consented=False)
    r = api.post(f"/api/customers/{no}/call", headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "not_consented"
    local = _customer(api, h)
    with db.connect() as conn:  # a number from before numbers were checked, without its country code
        conn.execute("UPDATE customers SET phone = '98123 45678' WHERE id = ?", (local,))
    assert api.post(f"/api/customers/{local}/call", headers=h).json()["detail"]["code"] == "bad_number"
    ok = _customer(api, h)
    import web.app as web_app
    monkeypatch.setattr(web_app, "_voice_server_up", lambda host: False)
    r = api.post(f"/api/customers/{ok}/call", headers=h)
    assert r.status_code == 503 and HOST in r.json()["detail"]["message"]
    mate = {"Authorization": f"Bearer {token(email='Teammate@Example.com')}"}
    assert api.post(f"/api/customers/{ok}/call", headers=mate).status_code == 404  # not their customer
    assert not [x for x in connected.requests if x["method"] == "POST"]


def test_call_needs_a_connected_number(api, h, keys, fake_plivo):
    cid = _customer(api, h)
    r = api.post(f"/api/customers/{cid}/call", headers=h)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "no_phone"


def test_a_refused_call_is_explained_and_recorded(api, h, connected):
    cid = _customer(api, h)
    connected.replies.append(("POST", "/Call/", (403, {"error": "India calling is not enabled"})))
    r = api.post(f"/api/customers/{cid}/call", headers=h)
    assert r.status_code == 400 and "India calling is not enabled" in r.json()["detail"]["message"]
    last = api.get("/api/customers", headers=h).json()["dials"][cid]
    assert last["status"] == "failed" and "KYC" in last["reason"]


# ---------- the voice server: Plivo's callbacks and the audio stream ----------

@pytest.fixture()
def voice(tmp_path, monkeypatch, keys):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))
    saved = dict(os.environ)  # agent/bot.py loads .env with override=True on import
    try:
        import phone as phone_mod
    finally:
        os.environ.clear()
        os.environ.update(saved)
    from db.set_customer import set_customer
    with db.connect() as conn:  # seeds the sample customers; c005 consents, c004 doesn't
        db.assign_unowned(conn, OWNER)
        set_customer(conn, "c005", {"phone": "+919800000005"})
        db.save_phone_account(conn, OWNER, SUB, vault.encrypt("tok_sub"), "+918012345678")
        db.save_phone_account(conn, "other@example.com", "SAOTHEROTHEROTHEROTH", vault.encrypt("tok_other"), "+918000000000")
        attempt = db.add_dial_attempt(conn, OWNER, "c005")
    started = {}

    async def fake_transport(websocket, auth_id, auth_token):
        started.update(auth_id=auth_id, auth_token=auth_token)
        return "transport"

    async def fake_run_bot(transport, customer, handle_sigint, channel):
        started.update(customer=customer["id"], channel=channel, transport=transport)

    monkeypatch.setattr(phone_mod, "plivo_transport", fake_transport)
    monkeypatch.setattr(phone_mod.agent_bot, "run_bot", fake_run_bot)
    phone_mod._used_tokens.clear()
    from fastapi.testclient import TestClient
    return TestClient(phone_mod.app), started, attempt


def _rejected(client, path):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect) as e:
        with client.websocket_connect(path) as ws:
            ws.receive_text()
    return e.value.code


def test_answer_streams_the_call_to_the_same_link(voice):
    client, _, attempt = voice
    link = vault.sign({"c": "c005", "o": OWNER, "a": attempt}, "stream", 300)
    params = {"CallUUID": "call-1", "From": "918012345678", "To": "919800000005"}
    path = f"/plivo/answer/{link}"
    assert client.post(path, data=params).status_code == 403  # no signature
    assert client.post(path, data=params, headers=plivo_headers(path, params, "tok_other")).status_code == 403
    assert client.post(f"/plivo/answer/{link}x", data=params, headers=plivo_headers(path, params)).status_code == 403
    r = client.post(path, data=params, headers=plivo_headers(path, params))
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/xml")
    assert f">wss://{HOST}/ws/{link}</Stream>" in r.text
    with db.connect() as conn:
        a = db.get_dial_attempt(conn, attempt)
    assert a["status"] == "answered" and a["call_uuid"] == "call-1"


def test_hangup_records_why_a_call_never_connected(voice):
    client, _, attempt = voice
    link = vault.sign({"o": OWNER, "a": attempt}, "hangup", 3600)
    params = {"CallUUID": "call-2", "HangupCauseName": "Busy Line", "CallStatus": "busy"}
    path = f"/plivo/hangup/{link}"
    assert client.post(path, data=params).status_code == 403
    assert client.post(path, data=params, headers=plivo_headers(path, params)).json() == {"ok": True}
    with db.connect() as conn:
        a = db.get_dial_attempt(conn, attempt)
        assert (a["status"], a["reason"], a["call_uuid"]) == ("failed", "Busy", "call-2")
        db.update_dial_attempt(conn, attempt, status="answered")
    client.post(path, data=params, headers=plivo_headers(path, params))
    with db.connect() as conn:
        assert db.get_dial_attempt(conn, attempt)["status"] == "ended"  # they talked, then hung up


def test_the_stream_runs_the_agent_once_with_the_business_login(voice):
    client, started, attempt = voice
    link = vault.sign({"c": "c005", "o": OWNER, "a": attempt}, "stream", 300)
    with client.websocket_connect(f"/ws/{link}"):
        pass
    assert started == {"auth_id": SUB, "auth_token": "tok_sub", "customer": "c005",
                       "channel": "plivo", "transport": "transport"}
    started.clear()
    assert _rejected(client, f"/ws/{link}") == 4003  # replay
    assert started == {}


def test_the_stream_refuses_other_workspaces_and_withdrawn_consent(voice):
    client, started, attempt = voice
    theirs = vault.sign({"c": "c005", "o": "other@example.com", "a": attempt}, "stream", 300)
    assert _rejected(client, f"/ws/{theirs}") == 4003  # c005 isn't in that workspace
    with db.connect() as conn:
        conn.execute("UPDATE customers SET consented = 0 WHERE id = 'c005'")
    mine = vault.sign({"c": "c005", "o": OWNER, "a": attempt}, "stream", 300)
    assert _rejected(client, f"/ws/{mine}") == 4003
    assert vault.read(mine, "hangup") is None and started == {}


def test_attempts_plivo_never_reported_stop_looking_like_ringing(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with db.connect() as conn:
        a = db.add_dial_attempt(conn, OWNER, "c005")
        db.update_dial_attempt(conn, a, status="ringing")
        assert db.calling_now(conn, "c005")["id"] == a
        conn.execute("UPDATE dial_attempts SET updated_at = ? WHERE id = ?",
                     (db._now(db.STALE_AFTER + db.timedelta(minutes=1)), a))
        assert db.calling_now(conn, "c005") is None
        assert db.latest_dial_attempts(conn, OWNER)["c005"]["status"] == "unknown"
