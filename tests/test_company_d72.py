"""D72: one company per workspace, with a product catalogue. A campaign says what to learn and
escalate; each call uses the company's details and the facts of the product that customer
bought, and keeps a snapshot of what the agent was told."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import campaigns as cmp  # noqa: E402
import prompts  # noqa: E402
from db import database as db  # noqa: E402
from tests.test_api_auth import api, h, token  # noqa: E402,F401  (fixtures)

FACTS = {"description": "PowerBlend 600: a 600 W blender with 3 jars.", "issues": [],
         "faqs": [{"q": "Do you make them yourselves?", "a": "Designed by Acme, made by a partner factory"}],
         "never": []}
COMPANY = {"name": "Acme", "support_contact": "1800 123 4567",
           "agent": {"name": "Ananya", "gender": "female", "voice": "priya", "tone": "friendly",
                     "language": "english", "length": "short"}}


@pytest.fixture()
def mate():
    return {"Authorization": f"Bearer {token(email='Teammate@Example.com')}"}


def customer(**over) -> dict:
    return {"id": "cu_1", "name": "Priya Sharma", "product": "Acme kettle", "order_date": None,
            "delivered_date": None, "delivery_note": None, "past_tickets": [], "language_hint": None, **over}


# ---------- validation ----------

def test_company_needs_a_name_and_an_agent_name():
    with pytest.raises(cmp.CampaignError) as e:
        cmp.validate_company({"name": " ", "support_contact": "x" * (cmp.SUPPORT_MAX + 1), "agent": {"name": ""}})
    text = " ".join(e.value.problems)
    assert "Company name is required" in text and "agent's name is required" in text and "Support contact" in text


def test_company_agent_settings_are_checked_like_a_campaigns():
    c = cmp.validate_company({"name": "Acme\nLtd", "agent": {"name": "Kabir"}})
    assert c["name"] == "Acme Ltd"  # one line: it goes into the agent's instructions
    assert c["agent"] == {"name": "Kabir", **cmp.DEFAULT_AGENT}
    with pytest.raises(cmp.CampaignError):
        cmp.validate_company({"name": "Acme", "agent": {"name": "Kabir", "voice": "not-a-voice"}})


def test_catalogue_product_needs_a_name_and_valid_facts():
    with pytest.raises(cmp.CampaignError) as e:
        cmp.validate_catalogue_product({"name": "", "facts": {"issues": [{"issue": "Leaks", "reply": ""}]}})
    text = " ".join(e.value.problems)
    assert "Product name is required" in text and "needs both the issue and what to say" in text


# ---------- what a call runs with ----------

def test_a_campaign_without_its_own_agent_uses_the_companys():
    v = cmp.effective_version({**cmp.validate({**cmp.DEFAULT_CAMPAIGN, "company": "Old name"}), "agent": None},
                              COMPANY, None)
    assert v["company"] == "Acme" and v["support_contact"] == "1800 123 4567"
    assert v["agent_name"] == "Ananya" and v["agent"]["voice"] == "priya" and v["agent"]["length"] == "short"


def test_a_campaigns_own_agent_wins():
    own = {**cmp.DEFAULT_AGENT, "tone": "formal"}
    v = cmp.effective_version({**cmp.validate(cmp.DEFAULT_CAMPAIGN), "agent": own}, COMPANY, None)
    assert v["company"] == "Acme"  # the name always comes from the company
    assert v["agent"] == own and v["agent_name"] == cmp.DEFAULT_CAMPAIGN["agent_name"]


def test_product_facts_come_from_the_customers_product():
    base = cmp.validate({**cmp.DEFAULT_CAMPAIGN, "product": {"description": "Old campaign facts"}})
    v = cmp.effective_version(base, COMPANY, {"id": "pr_1", "name": "PowerBlend 600", "facts": FACTS})
    assert v["product"]["description"].startswith("PowerBlend 600") and v["product_name"] == "PowerBlend 600"
    # a customer with no product gets no facts, not the campaign's old ones
    assert not cmp.has_product(cmp.effective_version(base, COMPANY, None)["product"])
    # before a company exists, the campaign's own facts stay (as before D72)
    assert cmp.effective_version(base, None, None)["product"]["description"] == "Old campaign facts"


def test_the_prompt_has_the_support_contact_and_only_that_customers_product():
    base = cmp.validate(cmp.DEFAULT_CAMPAIGN)
    blender = cmp.effective_version(base, COMPANY, {"id": "pr_1", "name": "PowerBlend 600", "facts": FACTS})
    kettle = cmp.effective_version(base, COMPANY, {"id": "pr_2", "name": "Acme kettle", "facts": cmp.empty_product()})
    p1 = prompts.build_system_prompt(customer(product="PowerBlend 600"), blender)
    p2 = prompts.build_system_prompt(customer(), kettle)
    assert "1800 123 4567" in p1 and "Designed by Acme" in p1
    assert "Designed by Acme" not in p2
    assert "Support contact" not in prompts.build_system_prompt(customer(), cmp.effective_version(base, None, None))


def test_the_call_snapshot_says_what_the_agent_was_told():
    v = cmp.effective_version({**cmp.validate(cmp.DEFAULT_CAMPAIGN), "agent": None}, COMPANY,
                              {"id": "pr_1", "name": "PowerBlend 600", "facts": FACTS})
    ctx = cmp.call_context(v)
    assert ctx["company"] == "Acme" and ctx["agent_name"] == "Ananya" and ctx["product_id"] == "pr_1"
    assert ctx["product"]["faqs"] == FACTS["faqs"] and ctx["support_contact"] == "1800 123 4567"


# ---------- storage ----------

def test_seed_company_comes_from_the_first_campaign_and_links_customers(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with db.connect() as conn:
        cid = db.create_campaign(conn, "Feedback", {**cmp.DEFAULT_CAMPAIGN, "company": "Acme"}, owner="o@x.com")
        a = db.add_customer(conn, {"name": "A", "phone": "+911", "product": "Acme Kettle", "campaign_id": cid})
        b = db.add_customer(conn, {"name": "B", "phone": "+912", "product": "acme kettle ", "campaign_id": cid})
        company = db.seed_company(conn, "o@x.com")
        assert company["name"] == "Acme" and company["agent"]["name"] == "Kabir"
        products = db.list_products(conn, "o@x.com")
        assert [(p["name"], p["customers"]) for p in products] == [("Acme Kettle", 2)]  # one product, any case
        assert db.get_customer(conn, a)["product_id"] == db.get_customer(conn, b)["product_id"]
        # runs once: a second call changes nothing
        db.save_company(conn, "o@x.com", {**company, "name": "Acme India"})
        assert db.seed_company(conn, "o@x.com")["name"] == "Acme India"
        assert db.seed_company(conn, "nobody@x.com") is None  # no campaign yet, no company


def test_editing_and_deleting_a_product(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with db.connect() as conn:
        cid = db.create_campaign(conn, "Feedback", {**cmp.DEFAULT_CAMPAIGN, "company": "Acme"}, owner="o@x.com")
        pid = db.create_product(conn, "o@x.com", {"name": "Kettle"})
        u = db.add_customer(conn, {"name": "A", "phone": "+911", "product": "Kettle", "product_id": pid, "campaign_id": cid})
        db.update_product(conn, pid, {"name": "Acme Kettle 2L", "facts": FACTS})
        assert db.get_product(conn, pid)["facts"]["faqs"] == FACTS["faqs"]
        assert db.get_customer(conn, u)["product"] == "Acme Kettle 2L"  # customers show the new name
        db.delete_product(conn, pid)
        assert db.get_product(conn, pid) is None and db.get_customer(conn, u)["product_id"] is None


# ---------- API ----------

def test_the_company_page_starts_from_the_first_campaign(api, h):
    r = api.get("/api/company", headers=h).json()
    assert r["company"]["name"] == "Acme" and r["products"]  # the sample customers' products
    assert all(p["customers"] >= 1 for p in r["products"])
    bad = api.put("/api/company", json={"name": "", "agent": {"name": "Kabir"}}, headers=h)
    assert bad.status_code == 400 and "Company name is required" in " ".join(bad.json()["detail"]["problems"])
    ok = api.put("/api/company", json=COMPANY, headers=h).json()
    assert ok["name"] == "Acme" and ok["agent"]["name"] == "Ananya" and ok["support_contact"] == "1800 123 4567"


def test_products_belong_to_one_workspace(api, h, mate):
    r = api.post("/api/products", json={"name": "Juicer X", "facts": FACTS}, headers=h)
    assert r.status_code == 201
    pid = r.json()["id"]
    dup = api.post("/api/products", json={"name": "juicer x"}, headers=h)
    assert dup.status_code == 400  # same name, any case
    assert api.put(f"/api/products/{pid}", json={"name": "Mine now"}, headers=mate).status_code == 404
    assert api.delete(f"/api/products/{pid}", headers=mate).status_code == 404
    assert api.get("/api/company", headers=mate).json()["products"] == []
    assert api.delete(f"/api/products/{pid}", headers=h).status_code == 200


def test_a_customers_product_is_matched_or_added(api, h):
    camp = api.get("/api/campaigns", headers=h).json()[0]["id"]
    existing = api.get("/api/company", headers=h).json()["products"][0]
    a = api.post("/api/customers", json={"campaign_id": camp, "name": "Asha", "phone": "+919800000001",
                                          "product": existing["name"].upper()}, headers=h).json()
    assert a["product_id"] == existing["id"] and a["product"] == existing["name"]
    b = api.post("/api/customers", json={"campaign_id": camp, "name": "Ravi", "phone": "+919800000002",
                                          "product": "Brand new toaster"}, headers=h).json()
    names = {p["id"]: p["name"] for p in api.get("/api/company", headers=h).json()["products"]}
    assert names[b["product_id"]] == "Brand new toaster"
    r = api.post("/api/customers/import", json={"campaign_id": camp, "csv": "name,phone,product\nMeera,+919800000003,brand NEW toaster\n"},
                 headers=h)
    assert r.status_code == 201
    meera = next(c for c in api.get("/api/customers", headers=h).json()["customers"] if c["name"] == "Meera")
    assert meera["product_id"] == b["product_id"]


def test_campaigns_use_the_company_name_and_agent(api, h):
    api.put("/api/company", json=COMPANY, headers=h)
    camp = api.get("/api/campaigns", headers=h).json()[0]["id"]
    detail = api.get(f"/api/campaigns/{camp}", headers=h).json()
    body = {"agent_name": "x", "topics": detail["current"]["topics"], "triggers": detail["current"]["triggers"],
            "use_company_agent": True}
    v = api.put(f"/api/campaigns/{camp}", json=body, headers=h).json()["version"]
    cur = api.get(f"/api/campaigns/{camp}", headers=h).json()["current"]
    assert cur["version"] == v and cur["agent"] is None and cur["company"] == "Acme" and cur["agent_name"] == "Ananya"
    # its own agent instead
    own = {**body, "use_company_agent": False, "agent_name": "Kabir", "agent": {**cmp.DEFAULT_AGENT, "tone": "formal"}}
    api.put(f"/api/campaigns/{camp}", json=own, headers=h)
    cur = api.get(f"/api/campaigns/{camp}", headers=h).json()["current"]
    assert cur["agent"]["tone"] == "formal" and cur["agent_name"] == "Kabir"
    # a new campaign takes the company's name, whatever was typed
    new = api.post("/api/campaigns", json={"name": "Second", "company": "Typed Co"}, headers=h).json()["id"]
    cur = api.get(f"/api/campaigns/{new}", headers=h).json()["current"]
    assert cur["company"] == "Acme" and cur["agent"] is None


def test_the_call_keeps_its_snapshot(tmp_path, monkeypatch):
    import json

    from extraction.ingest import ingest_call
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    with db.connect() as conn:
        cid = db.create_campaign(conn, "Feedback", {**cmp.DEFAULT_CAMPAIGN, "company": "Acme"}, owner="o@x.com")
        u = db.add_customer(conn, {"name": "A", "phone": "+911", "consented": True, "campaign_id": cid})
    ctx = {"company": "Acme", "product_name": "PowerBlend 600", "product": FACTS}
    d = tmp_path / "20261212-101010-abcd"
    d.mkdir()
    (d / "transcript.json").write_text(json.dumps({
        "call_id": d.name, "customer_id": u, "channel": "webrtc", "duration_s": 5,
        "state": {"outcome": "customer_busy", "campaign_id": cid, "campaign_version": 1, "context": ctx},
        "messages": [{"role": "assistant", "content": "Hello"}]}))
    ingest_call(d, do_extract=False)
    with db.connect() as conn:
        row = conn.execute("SELECT context FROM calls WHERE id = ?", (d.name,)).fetchone()
    assert json.loads(row[0])["product_name"] == "PowerBlend 600"
