"""D69: a campaign marks topics "must ask"; the agent covers them before wrapping up, and a call
whose feedback says nothing about one is flagged afterwards."""
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "evals"))

import campaigns as cmp  # noqa: E402
import guards  # noqa: E402
from call import CallState  # noqa: E402

CUSTOMER = {"name": "Priya Sharma", "product": "Acme PowerBlend 600 blender", "order_date": "2026-11-12",
            "delivered_date": "2026-11-18", "delivery_note": "on time", "past_tickets": [], "language_hint": "hindi"}


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))


def topics(*must_ids) -> list[dict]:
    return [{**t, "must": t["id"] in must_ids} for t in cmp.DEFAULT_CAMPAIGN["topics"]]


def cv_with(*must_ids, length="standard") -> dict:
    data = {**cmp.DEFAULT_CAMPAIGN, "topics": topics(*must_ids), "agent": {"length": length}}
    return {**cmp.validate(data), "campaign_id": "x", "version": 1}


# ---------- validation and storage ----------

def test_must_is_stored_only_when_true():
    cv = cv_with("delivery")
    assert [t.get("must", False) for t in cv["topics"]] == [False, True, False, False]
    assert "must" not in cv["topics"][0]  # so versions from before D69 compare equal


def test_a_short_call_takes_at_most_two_must_ask_topics():
    cv_with("product", "delivery", length="short")
    with pytest.raises(cmp.CampaignError) as e:
        cv_with("product", "delivery", "recommend", length="short")
    assert "at most 2 topics can be must-ask" in e.value.problems[0]
    cv_with("product", "delivery", "recommend", "improve")  # standard: all four is fine


def test_must_ask_is_saved_as_a_version_and_kept_by_the_html_page():
    from db.database import connect, latest_campaign_version, save_campaign_version
    with connect() as conn:
        v1 = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
        assert save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, v1) == 1  # no change without flags
        assert save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "topics": topics("delivery")}) == 2
        # the local HTML page sends topics without any must flag: the flags stay
        html = [{"id": t["id"], "name": t["name"], "learn": t["learn"]} for t in v1["topics"]]
        n = save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "topics": html, "agent_name": "Asha"})
        latest = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
    assert n == 3 and [t["id"] for t in cmp.must_ask(latest)] == ["delivery"]


# ---------- the agent ----------

def test_must_ask_topics_get_their_own_block_first():
    from prompts import build_system_prompt
    p = build_system_prompt(CUSTOMER, cv_with("delivery", "recommend"))
    must = p.index("### Must ask before you wrap up")
    rest = p.index("### Topics, as openings appear")
    assert must < p.index("- Delivery and packaging:") < p.index("- Would recommend:") < rest
    assert rest < p.index("- Product experience:") < p.index("- One improvement:") < p.index("### Escalate when")


def test_without_must_ask_the_prompt_is_as_before():
    from prompts import build_system_prompt
    p = build_system_prompt(CUSTOMER, cv_with())
    assert "### Must ask" not in p
    section = p[p.index("## Set by Acme"):p.index("## How a good call flows")]
    assert ("in these instructions.\n\n### Topics, as openings appear\nA background checklist" in section
            and "- One improvement: One thing the company could do better.\n\n### Escalate when" in section)


def test_when_all_topics_are_must_ask_there_is_no_empty_checklist():
    from prompts import build_system_prompt
    p = build_system_prompt(CUSTOMER, cv_with("product", "delivery", "recommend", "improve"))
    assert "### Must ask" in p and "### Topics, as openings appear" not in p and "\n\n\n" not in p


def test_the_wrap_up_note_names_the_must_ask_topics():
    state = CallState(customer=CUSTOMER, must_ask=["Delivery and packaging"])
    g = guards.check("It heats up fast.", state, answers=guards.WRAP_AT)
    assert g.rule == "wrap" and "must-ask topic you haven't covered yet (Delivery and packaging)" in g.note
    plain = guards.check("It heats up fast.", CallState(customer=CUSTOMER), answers=guards.WRAP_AT)
    assert "must-ask" not in plain.note  # unchanged without must-ask topics


def test_the_bot_passes_the_must_ask_topics_on():
    src = (ROOT / "agent" / "bot.py").read_text()
    assert 'must_ask=[t["name"] for t in cmp.must_ask(cv)]' in src


# ---------- after the call ----------

def feedback(*topic_ids, depth="full") -> dict:
    return {"feedback_depth": depth, "topics": [{"topic": t, "sentiment": "neutral", "summary": "x"} for t in topic_ids]}


def test_a_must_ask_topic_with_no_feedback_is_flagged():
    cv = cv_with("delivery", "recommend")
    assert cmp.missed_must_ask(cv, feedback("product", "recommend")) == ["Delivery and packaging"]
    assert cmp.missed_must_ask(cv, feedback("delivery", "recommend")) == []


def test_calls_without_feedback_are_not_flagged():
    cv = cv_with("delivery")
    assert cmp.missed_must_ask(cv, None) == []                         # not extracted (yet)
    assert cmp.missed_must_ask(cv, feedback(depth="none")) == []       # busy, declined, dropped
    assert cmp.missed_must_ask(cv_with(), feedback("product")) == []   # nothing is must-ask


def test_the_report_shows_missed_must_ask(tmp_path):
    import json
    import call_report
    call = tmp_path / "20261211-000000-test"
    call.mkdir()
    (call / "events.jsonl").write_text(json.dumps({"t": 1.0, "kind": "vad_start"}))
    assert "Must-ask topics not covered" not in call_report.timeline(call)
    text = call_report.timeline(call, missed=["Delivery and packaging"])
    assert "⚠️  Must-ask topics not covered (from the extracted feedback): Delivery and packaging" in text


def test_the_api_saves_must_ask_and_offers_the_limit():
    from web.app import app
    from web.auth import require_user
    from db.database import assign_unowned, connect
    with connect() as conn:
        assign_unowned(conn, "owner@example.com")
    app.dependency_overrides[require_user] = lambda: {"id": "u", "email": "owner@example.com"}
    try:
        client = TestClient(app)
        got = client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()
        assert got["limits"]["agent"]["must_max"] == {"short": 2, "standard": 4}
        body = {k: got["current"][k] for k in ("company", "agent_name", "triggers")}
        r = client.put(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}", json={**body, "topics": topics("delivery")})
        assert r.json() == {"version": 2, "changed": True}
        saved = client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()["current"]["topics"]
        assert [t["id"] for t in saved if t.get("must")] == ["delivery"]
    finally:
        app.dependency_overrides.clear()
