"""Each signed-in person has their own workspace (decision.md D53): their campaigns, and the
customers, calls and tickets in them. The sample data belongs to owner@example.com; the
teammate (also on ALLOWED_EMAILS) starts empty and must not see or touch the owner's data."""
import pytest

import customers as cust
from tests.test_api_auth import api, h, token  # noqa: F401  (fixtures)


@pytest.fixture()
def mate():
    return {"Authorization": f"Bearer {token(email='Teammate@Example.com')}"}


def _owner_ids(api, h):
    calls = api.get("/api/calls", headers=h).json()["calls"]
    tickets = api.get("/api/escalations", headers=h).json()["escalations"]
    customers = api.get("/api/customers", headers=h).json()["customers"]
    campaigns = api.get("/api/campaigns", headers=h).json()
    return calls[0]["id"], tickets[0]["ticket"], customers[0]["id"], campaigns[0]["id"]


def test_a_new_workspace_starts_empty(api, h, mate):
    assert api.get("/api/me", headers=mate).json()["has_campaigns"] is False
    ov = api.get("/api/overview", headers=mate).json()
    assert ov["overview"]["calls"] == 0 and ov["calls"] == [] and ov["open_issues"] == []
    assert api.get("/api/calls", headers=mate).json()["calls"] == []
    assert api.get("/api/escalations", headers=mate).json()["escalations"] == []
    assert api.get("/api/campaigns", headers=mate).json() == []
    assert api.get("/api/customers", headers=mate).json()["customers"] == []
    assert api.get("/api/talk", headers=mate).json()["customers"] == []
    # ... while the owner still sees everything
    assert api.get("/api/overview", headers=h).json()["overview"]["calls"] > 0


def test_someone_elses_ids_look_like_they_dont_exist(api, h, mate):
    call, ticket, customer, campaign = _owner_ids(api, h)
    assert api.get(f"/api/calls/{call}", headers=mate).status_code == 404
    assert api.get(f"/api/campaigns/{campaign}", headers=mate).status_code == 404
    assert api.put(f"/api/campaigns/{campaign}", json={}, headers=mate).status_code == 404
    assert api.post(f"/api/escalations/{ticket}/resolve", headers=mate).status_code == 404
    assert api.post(f"/api/escalations/{ticket}/invalid", json={"note": "x"}, headers=mate).status_code == 404
    assert api.patch(f"/api/customers/{customer}", json={"consented": False}, headers=mate).status_code == 404
    assert api.post("/api/talk/start", json={"customer_id": customer}, headers=mate).status_code == 404
    # a filter on someone else's campaign shows nothing, not their data
    assert api.get(f"/api/calls?campaign={campaign}", headers=mate).json()["calls"] == []
    # nothing changed for the owner
    t = next(e for e in api.get("/api/escalations", headers=h).json()["escalations"] if e["ticket"] == ticket)
    assert t["status"] == "open"


def test_build_a_workspace_campaign_customers_and_a_call(api, h, mate, monkeypatch):
    monkeypatch.delenv("PIPECAT_PUBLIC_KEY", raising=False)
    monkeypatch.setenv("LOCAL_BOT_URL", "http://localhost:7860/")
    r = api.post("/api/campaigns", json={"name": "Acme Feedback", "company": "Mate Co"}, headers=mate)
    assert r.status_code == 201
    cid = r.json()["id"]
    assert cid.startswith("acme-feedback-") and cid != "acme-feedback"  # no clash with the owner's
    assert [c["id"] for c in api.get("/api/campaigns", headers=mate).json()] == [cid]
    assert cid not in [c["id"] for c in api.get("/api/campaigns", headers=h).json()]

    r = api.post("/api/customers", headers=mate, json={
        "campaign_id": cid, "name": "  Amit   Kumar ", "phone": "+91 98000-00006", "product": "kettle",
        "consented": True})
    assert r.status_code == 201
    amit = r.json()
    assert (amit["name"], amit["phone"], amit["consented"]) == ("Amit Kumar", "+919800000006", True)

    csv = "Name,Phone,Product,Consented,Language\nPriya,+919800000007,blender,yes,hindi\nRavi,+919800000008,,no,\n"
    r = api.post("/api/customers/import", json={"campaign_id": cid, "csv": csv}, headers=mate)
    assert r.json() == {"added": 2, "without_consent": 1}
    mine = api.get("/api/customers", headers=mate).json()["customers"]
    assert {c["name"] for c in mine} == {"Amit Kumar", "Priya", "Ravi"}

    # only consented customers can be called; the call goes to the local bot for this customer
    talk = api.get("/api/talk", headers=mate).json()
    assert talk["mode"] == "local" and {c["name"] for c in talk["customers"]} == {"Amit Kumar", "Priya"}
    r = api.post("/api/talk/start", json={"customer_id": amit["id"]}, headers=mate)
    assert r.json() == {"mode": "local", "start_url": "http://localhost:7860/start", "customer_id": amit["id"]}
    ravi = next(c for c in mine if c["name"] == "Ravi")
    assert api.post("/api/talk/start", json={"customer_id": ravi["id"]}, headers=mate).json()["detail"]["code"] \
        == "not_consented"
    r = api.patch(f"/api/customers/{ravi['id']}", json={"consented": True}, headers=mate)
    assert r.json()["consented"] is True


def test_customers_cant_be_put_in_someone_elses_campaign(api, h, mate):
    _, _, owner_customer, owner_campaign = _owner_ids(api, h)
    r = api.post("/api/customers", headers=mate, json={
        "campaign_id": owner_campaign, "name": "Sneaky", "phone": "+919800000009", "consented": True})
    assert r.status_code == 404
    r = api.post("/api/customers/import", headers=mate,
                 json={"campaign_id": owner_campaign, "csv": "name,phone\nX,+919800000010\n"})
    assert r.status_code == 404
    mate_campaign = api.post("/api/campaigns", json={"name": "Mine", "company": "M"}, headers=mate).json()["id"]
    # moving the owner's customer into my campaign, or mine into theirs: both refused
    assert api.post(f"/api/campaigns/{mate_campaign}/customers", json={"customer_id": owner_customer},
                    headers=mate).status_code == 404
    mine = api.post("/api/customers", headers=mate, json={
        "campaign_id": mate_campaign, "name": "Mine", "phone": "+919800000011"}).json()
    assert api.patch(f"/api/customers/{mine['id']}", json={"campaign_id": owner_campaign},
                     headers=mate).status_code == 404
    assert mine["consented"] is False  # consent is never assumed


def test_bad_customers_are_explained_and_a_bad_csv_adds_nothing(api, mate):
    cid = api.post("/api/campaigns", json={"name": "C", "company": "M"}, headers=mate).json()["id"]
    r = api.post("/api/customers", headers=mate, json={"campaign_id": cid, "name": "", "phone": "98000"})
    assert r.status_code == 400 and len(r.json()["detail"]["problems"]) == 2
    csv = "name,phone,consented\nGood,+919800000012,yes\nBad,12345,yes\nAlso bad,+919800000013,maybe\n"
    r = api.post("/api/customers/import", json={"campaign_id": cid, "csv": csv}, headers=mate)
    assert r.status_code == 400
    assert r.json()["detail"]["problems"] == [
        "Row 3: Phone must be +<country code><number>, e.g. +919812345678.", "Row 4: Consent must be yes or no."]
    assert api.get("/api/customers", headers=mate).json()["customers"] == []


def test_csv_rules():
    rows, problems = cust.parse_csv("﻿NAME, Phone \n A ,+919800000014\n\n")
    assert problems == [] and rows == [{"name": "A", "phone": "+919800000014", "product": None,
                                        "consented": False, "language_hint": None}]
    assert cust.parse_csv("phone\n+919800000015\n")[1][0].startswith("The first row must be a header")
    assert cust.parse_csv("name,phone\n")[1] == ["The file has no customers."]
    many = "name,phone\n" + "".join(f"P{i},+9198000{i:05d}\n" for i in range(cust.CSV_MAX_ROWS + 1))
    assert cust.parse_csv(many)[1] == [f"At most {cust.CSV_MAX_ROWS} customers per file."]
    with pytest.raises(cust.CustomerError, match="Language"):
        cust.validate_customer({"name": "A", "phone": "+919800000016", "language_hint": "french"})


def test_assign_owner_gives_only_unowned_campaigns(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import os
    from db import assign_owner
    from db.database import connect, create_campaign, list_campaigns
    monkeypatch.setattr(assign_owner, "load_dotenv", lambda *a, **k: False)  # never the real .env
    import campaigns as cmp
    with connect() as conn:  # a fresh database seeds the default campaign, with no owner
        create_campaign(conn, "Theirs", cmp.DEFAULT_CAMPAIGN, owner="someone@example.com")
    assert assign_owner.main(["Me@Example.com", "--dry-run"]) == 0
    with connect() as conn:
        assert {c["owner"] for c in list_campaigns(conn)} == {None, "someone@example.com"}
    assert assign_owner.main(["me@example.com"]) == 0
    assert "Gave 1 campaign(s) to me@example.com" in capsys.readouterr().out
    assert "DATABASE_URL" not in os.environ
    with connect() as conn:
        assert {c["owner"] for c in list_campaigns(conn)} == {"me@example.com", "someone@example.com"}
