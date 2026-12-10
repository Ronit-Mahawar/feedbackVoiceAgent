"""D67: a campaign says what the product is, so the agent can answer questions from it."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import campaigns as cmp  # noqa: E402

PRODUCT = {
    "description": "PowerBlend 600: a 600 W blender\nwith 3 jars.",
    "issues": [{"issue": "The cord feels thin", "reply": "It's rated for 600 W; if it gets hot, support replaces it"},
               {"issue": "", "reply": ""}],
    "faqs": [{"q": "Do you make them yourselves?", "a": "Designed by Acme, made by a partner factory"}],
    "never": ["A refund or replacement: support decides", ""],
}


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))


def version(**over) -> dict:
    return {**cmp.DEFAULT_CAMPAIGN, **over}


# ---------- validation ----------

def test_product_info_is_cleaned_and_empty_rows_dropped():
    p = cmp.validate(version(product=PRODUCT))["product"]
    assert p["description"] == "PowerBlend 600: a 600 W blender with 3 jars."  # one line, like all business text
    assert p["issues"] == [PRODUCT["issues"][0]]
    assert p["never"] == ["A refund or replacement: support decides"]


def test_product_info_is_optional():
    v = cmp.validate(version())
    assert v["product"] == cmp.empty_product() and not cmp.has_product(v["product"])


def test_every_product_problem_is_reported():
    bad = {"description": "x" * (cmp.DESCRIPTION_MAX + 1),
           "issues": [{"issue": "Leaks", "reply": ""}],
           "faqs": [{"q": f"q{i}", "a": "a"} for i in range(cmp.MAX_FAQS + 1)],
           "never": ["n" * (cmp.TEXT_MAX + 1)]}
    with pytest.raises(cmp.CampaignError) as e:
        cmp.validate(version(product=bad))
    text = " ".join(e.value.problems)
    assert "description must be" in text and "needs both the issue and what to say" in text
    assert f"At most {cmp.MAX_FAQS} questions" in text and "\"Never promise\" line" in text


def test_new_campaigns_start_without_product_info():
    assert "product" not in cmp.DEFAULT_CAMPAIGN  # another business must not inherit Acme's blender facts


# ---------- storage ----------

def test_product_info_is_saved_as_a_new_version_and_read_back():
    from db.database import campaign_versions, connect, latest_campaign_version, save_campaign_version
    with connect() as conn:
        v1 = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
        assert v1["product"] == cmp.empty_product()  # a version from before D67
        n = save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "product": PRODUCT})
        assert n == 2
        assert save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "product": PRODUCT}) == 2  # unchanged
        versions = campaign_versions(conn, cmp.DEFAULT_CAMPAIGN_ID)
    assert versions[0]["product"]["faqs"] == PRODUCT["faqs"]
    assert versions[1]["product"] == cmp.empty_product()  # version 1 is never edited


def test_a_save_without_the_product_section_keeps_it():
    # the local HTML page has no product fields; saving there mustn't wipe what the dashboard set
    from db.database import connect, latest_campaign_version, save_campaign_version
    with connect() as conn:
        v1 = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
        save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "product": PRODUCT})
        data = {k: v1[k] for k in ("company", "agent_name", "topics", "triggers")}
        n = save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**data, "agent_name": "Asha"})
        latest = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
    assert n == 3 and latest["product"]["faqs"] == PRODUCT["faqs"]


def test_old_databases_get_the_product_column(tmp_path, monkeypatch):
    import sqlite3
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("""CREATE TABLE campaign_versions (campaign_id TEXT NOT NULL, version INTEGER NOT NULL,
                    company TEXT NOT NULL, agent_name TEXT NOT NULL, topics TEXT NOT NULL, triggers TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (datetime('now')), PRIMARY KEY (campaign_id, version))""")
    conn.commit()
    conn.close()
    monkeypatch.setenv("FEEDBACK_DB", str(db))
    from db.database import connect, latest_campaign_version
    with connect() as c:
        cols = {r[1] for r in c.execute("PRAGMA table_info(campaign_versions)")}
        assert "product" in cols
        assert latest_campaign_version(c, cmp.DEFAULT_CAMPAIGN_ID)["product"] == cmp.empty_product()


# ---------- the agent's prompt ----------

CUSTOMER = {"name": "Priya Sharma", "product": "Acme PowerBlend 600 blender", "order_date": "2026-11-12",
            "delivered_date": "2026-11-18", "delivery_note": "on time", "past_tickets": []}


def test_the_prompt_carries_the_product_facts():
    from prompts import build_system_prompt
    cv = {**cmp.validate(version(product=PRODUCT)), "campaign_id": "x", "version": 2}
    prompt = build_system_prompt(CUSTOMER, cv)
    assert "### About the product" in prompt and "Don't add to them." in prompt
    assert "PowerBlend 600: a 600 W blender with 3 jars." in prompt
    assert "- The cord feels thin: It's rated for 600 W" in prompt
    assert "- Do you make them yourselves? Designed by Acme, made by a partner factory" in prompt
    assert "Never promise or claim:\n- A refund or replacement: support decides" in prompt
    # inside the business's own section, before the rules that follow it
    assert prompt.index("## Set by Acme") < prompt.index("### About the product") < prompt.index("## How a good call flows")


def test_without_product_info_the_section_is_left_out():
    from prompts import build_system_prompt
    prompt = build_system_prompt(CUSTOMER, cmp.default_version())
    assert "### About the product" not in prompt


def test_a_question_is_never_a_reason_to_hang_up():
    # 10 Dec demo: "do you make them or buy wholesale?" got end_call instead of an answer
    from prompts import build_system_prompt
    prompt = build_system_prompt(CUSTOMER, cmp.default_version())
    assert 'escalate it with trigger "other", and carry on. A question is never a reason to end the call.' in prompt


# ---------- the dashboard API ----------

def test_the_api_saves_and_returns_product_info():
    from web.app import app
    from web.auth import require_user
    from db.database import assign_unowned, connect
    with connect() as conn:
        assign_unowned(conn, "owner@example.com")
    app.dependency_overrides[require_user] = lambda: {"id": "u", "email": "owner@example.com"}
    try:
        client = TestClient(app)
        got = client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()
        assert got["limits"]["product"] == cmp.PRODUCT_LIMITS
        current = got["current"]
        body = {k: current[k] for k in ("company", "agent_name", "topics", "triggers")}
        r = client.put(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}", json={**body, "product": PRODUCT})
        assert r.status_code == 200 and r.json() == {"version": 2, "changed": True}
        assert client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()["current"]["product"]["never"] == \
            ["A refund or replacement: support decides"]
        bad = client.put(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}",
                         json={**body, "product": {"issues": [{"issue": "Leaks"}]}})
        assert bad.status_code == 400 and "needs both" in bad.json()["detail"]["problems"][0]
    finally:
        app.dependency_overrides.clear()
