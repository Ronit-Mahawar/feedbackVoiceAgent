"""D39: the JSON API behind a Clerk login + email allow-list, and the actions the React dashboard uses.

Tokens are signed with a throwaway RSA key and checked against its JWKS, so no network is needed.
"""
import json
import sys
import time
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ISSUER = "https://charcha-test.clerk.accounts.dev"
JWKS_URL = ISSUER + "/.well-known/jwks.json"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeJWKS:
    """Stands in for PyJWKClient: serves our public key under kid 'test'."""

    def __init__(self):
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
        self.key = jwt.PyJWK({**jwk, "kid": "test", "alg": "RS256", "use": "sig"})

    def get_signing_key_from_jwt(self, token):
        if jwt.get_unverified_header(token).get("kid") != "test":
            raise jwt.PyJWKClientError("Unable to find a signing key that matches")
        return self.key


def token(key=KEY, kid="test", **over):
    now = int(time.time())
    claims = {"sub": "user_1", "iss": ISSUER, "iat": now, "nbf": now, "exp": now + 60,
              "azp": "http://localhost:5173", "email": "Owner@Example.com", **over}
    claims = {k: v for k, v in claims.items() if v is not None}
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


@pytest.fixture()
def api(tmp_path, monkeypatch):
    db = tmp_path / "demo.db"
    monkeypatch.setenv("FEEDBACK_DB", str(db))
    from db import demo as demo_mod
    demo_mod.build(db)
    from db.database import assign_unowned, connect
    with connect() as conn:  # the sample data is the owner's workspace (D53)
        assign_unowned(conn, "owner@example.com")
    monkeypatch.setenv("CLERK_JWKS_URL", JWKS_URL)
    monkeypatch.setenv("ALLOWED_EMAILS", "owner@example.com, teammate@example.com")
    monkeypatch.setenv("DASHBOARD_ORIGINS", "http://localhost:5173")
    import web.auth as auth
    monkeypatch.setattr(auth, "_jwks_client", lambda url: FakeJWKS())
    from web.app import app
    app.dependency_overrides.clear()
    return TestClient(app)


def get(client, path, tok):
    return client.get(path, headers={"Authorization": f"Bearer {tok}"} if tok else {})


def code(r):
    return r.json()["detail"]["code"]


# ---------- login ----------

def test_allowed_email_gets_in(api):
    r = get(api, "/api/me", token())
    assert r.status_code == 200
    me = r.json()
    assert {k: me[k] for k in ("id", "email", "is_demo", "has_campaigns")} == {
        "id": "user_1", "email": "owner@example.com", "is_demo": True, "has_campaigns": True}
    assert me["setup"]["campaigns"] == 1 and me["setup"]["calls"] > 0  # getting-started steps (D70)


@pytest.mark.parametrize("tok, status, why", [
    (None, 401, "signed_out"),
    (token(exp=int(time.time()) - 60), 401, "expired"),
    (token(key=OTHER_KEY), 401, "bad_token"),                      # signed by someone else
    (token(kid="rotated-away"), 401, "bad_token"),
    (token(iss="https://evil.clerk.accounts.dev"), 401, "bad_token"),
    (token(azp="https://evil.example"), 401, "bad_token"),         # minted for another site
    (token(email="stranger@example.com"), 403, "not_allowed"),
    (token(email=None), 403, "no_email_claim"),
    ("not-a-jwt", 401, "bad_token"),
])
def test_bad_logins_are_refused(api, tok, status, why):
    for path in ("/api/me", "/api/overview", "/api/calls", "/api/escalations", "/api/campaigns"):
        r = get(api, path, tok)
        assert r.status_code == status and code(r) == why, path


def test_writes_need_login_too(api):
    assert api.post("/api/escalations/ESC-4217/resolve").status_code == 401
    assert api.post("/api/campaigns", json={"name": "x", "company": "y"}).status_code == 401
    assert api.put("/api/campaigns/acme-feedback", json={}).status_code == 401


def test_no_login_configured_means_no_api(api, monkeypatch):
    monkeypatch.delenv("CLERK_JWKS_URL")
    r = get(api, "/api/overview", token())
    assert r.status_code == 503 and code(r) == "login_not_configured"


def test_cors_allows_only_the_dashboard(api):
    pre = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    ok = api.options("/api/overview", headers={"Origin": "http://localhost:5173", **pre})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = api.options("/api/overview", headers={"Origin": "https://evil.example", **pre})
    assert "access-control-allow-origin" not in bad.headers


def test_jinja_pages_unchanged(api):
    """The old pages stay as they were (localhost only) until the React dashboard replaces them."""
    assert api.get("/").status_code == 200 and api.get("/escalations").status_code == 200


# ---------- what the React dashboard reads and does ----------

@pytest.fixture()
def h():
    return {"Authorization": f"Bearer {token()}"}


def test_overview_has_everything_the_page_shows(api, h):
    d = api.get("/api/overview", headers=h).json()
    assert d["overview"]["calls"] == 12 and d["overview"]["open_escalations"] == 2
    assert {"open_issues", "calls", "callbacks", "scope", "sentiment_parts", "topics"} <= d.keys()
    assert sum(p["n"] for p in d["sentiment_parts"]) == 8
    assert all("w_neg" in t for t in d["topics"])
    one = api.get("/api/overview?campaign=acme-feedback&version=1", headers=h).json()["scope"]
    assert one["campaign"] == "acme-feedback" and one["version"] == 1


def test_call_detail_has_campaign_and_latency(api, h):
    call_id = api.get("/api/calls", headers=h).json()["calls"][0]["id"]
    d = api.get(f"/api/calls/{call_id}", headers=h).json()
    assert d["id"] == call_id and "turns" in d and "cv" in d and "latency" in d
    assert api.get("/api/calls/nope", headers=h).status_code == 404


def test_resolve_escalation(api, h):
    rows = api.get("/api/escalations", headers=h).json()["escalations"]
    assert any(r["ticket"] == "ESC-4217" and r["status"] == "open" for r in rows)
    assert api.post("/api/escalations/ESC-4217/resolve", headers=h).json()["resolved"] is True
    assert api.post("/api/escalations/ESC-4217/resolve", headers=h).json()["resolved"] is False
    assert api.get("/api/overview", headers=h).json()["overview"]["open_escalations"] == 1


def test_mark_ticket_invalid(api, h):
    """D48: the dashboard can mark a ticket raised by mistake as invalid, with a reason."""
    url = "/api/escalations/ESC-4217/invalid"
    assert api.post(url, json={"note": "x"}).status_code == 401
    assert api.post(url, json={"note": "   "}, headers=h).status_code == 400
    assert api.post(url, json={"note": "x" * 301}, headers=h).status_code == 400
    assert api.post("/api/escalations/ESC-404/invalid", json={"note": "x"}, headers=h).status_code == 404
    r = api.post(url, json={"note": " STT misheard 'refund' "}, headers=h)
    assert r.status_code == 200 and r.json()["note"] == "STT misheard 'refund'"
    rows = {e["ticket"]: e for e in api.get("/api/escalations", headers=h).json()["escalations"]}
    assert rows["ESC-4217"]["status"] == "invalid" and rows["ESC-4217"]["note"] == "STT misheard 'refund'"
    again = api.post(url, json={"note": "y"}, headers=h)
    assert again.status_code == 409 and code(again) == "not_open"
    assert api.post("/api/escalations/ESC-4217/resolve", headers=h).json()["resolved"] is False


def test_campaign_create_edit_and_move(api, h):
    bad = api.post("/api/campaigns", headers=h, json={"name": "", "company": "Acme"})
    assert bad.status_code == 400 and bad.json()["detail"]["problems"]

    cid = api.post("/api/campaigns", headers=h, json={"name": "Spring survey", "company": "Acme"}).json()["id"]
    c = api.get(f"/api/campaigns/{cid}", headers=h).json()
    assert c["current"]["version"] == 1 and c["limits"]["topics"] == 4 and c["members"] == []

    edit = {k: c["current"][k] for k in ("company", "agent_name", "topics", "triggers")}
    same = api.put(f"/api/campaigns/{cid}", headers=h, json=edit).json()
    assert same == {"version": 1, "changed": False}

    edit["topics"] = edit["topics"][:1] + [{"name": "Noise", "learn": "How loud it is"}]
    saved = api.put(f"/api/campaigns/{cid}", headers=h, json=edit).json()
    assert saved == {"version": 2, "changed": True}

    edit["topics"] = [{"name": "Half a topic", "learn": ""}]
    r = api.put(f"/api/campaigns/{cid}", headers=h, json=edit)
    assert r.status_code == 400 and "Each topic needs both a name and what to learn." in r.json()["detail"]["problems"]

    who = c["others"][0]["id"]
    assert api.post(f"/api/campaigns/{cid}/customers", headers=h, json={"customer_id": who}).status_code == 200
    assert [m["id"] for m in api.get(f"/api/campaigns/{cid}", headers=h).json()["members"]] == [who]
    assert api.post("/api/campaigns/nope/customers", headers=h, json={"customer_id": who}).status_code == 404
    assert api.get("/api/campaigns/nope", headers=h).status_code == 404
