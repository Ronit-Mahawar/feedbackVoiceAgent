"""D68: a campaign sets how the agent comes across: voice and gender, tone, starting
language and call length. A campaign that never chose keeps the behaviour from before."""
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import campaigns as cmp  # noqa: E402
import guards  # noqa: E402
import language as lang  # noqa: E402
from call import CallState  # noqa: E402

CUSTOMER = {"name": "Priya Sharma", "product": "Acme PowerBlend 600 blender", "order_date": "2026-11-12",
            "delivered_date": "2026-11-18", "delivery_note": "on time", "past_tickets": [], "language_hint": "hindi"}
FEMALE_SHORT = {"gender": "female", "voice": "ishita", "tone": "formal", "language": "english", "length": "short"}


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))


def cv_with(agent=None) -> dict:
    data = {**cmp.DEFAULT_CAMPAIGN, **({"agent": agent} if agent is not None else {})}
    return {**cmp.validate(data), "campaign_id": "x", "version": 1}


# ---------- validation ----------

def test_no_choice_means_the_behaviour_from_before():
    assert cv_with()["agent"] == cmp.DEFAULT_AGENT == {
        "gender": "male", "voice": "shubh", "tone": "warm", "language": "customer", "length": "standard"}
    assert cmp.agent_of({}) == cmp.DEFAULT_AGENT  # a version saved before D68


def test_a_gender_without_a_voice_gets_its_recommended_voice():
    assert cv_with({"gender": "female"})["agent"]["voice"] == "priya"


def test_only_fixed_choices_are_accepted():
    with pytest.raises(cmp.CampaignError) as e:
        cmp.validate({**cmp.DEFAULT_CAMPAIGN, "agent": {
            "gender": "robot", "tone": "pirate", "language": "french", "length": "epic"}})
    text = " ".join(e.value.problems)
    assert "male or female" in text and "Tone must be one of" in text
    assert "Starting language must be one of" in text and "Call length must be one of" in text


def test_a_voice_must_match_the_gender():
    with pytest.raises(cmp.CampaignError) as e:
        cmp.validate({**cmp.DEFAULT_CAMPAIGN, "agent": {"gender": "female", "voice": "shubh"}})
    assert "isn't one of the female voices" in e.value.problems[0]


def test_voices_are_sarvams_by_gender_and_known_to_pipecat():
    from pipecat.services.sarvam.tts import SarvamTTSSpeakerV3
    known = {s.value for s in SarvamTTSSpeakerV3}
    assert set(cmp.VOICES["male"]) <= known and set(cmp.VOICES["female"]) <= known
    assert not set(cmp.VOICES["male"]) & set(cmp.VOICES["female"])
    assert cmp.VOICES["male"][0] == "shubh"  # the voice used before D68


# ---------- storage ----------

def test_agent_settings_are_a_new_version_and_kept_when_not_sent():
    from db.database import connect, latest_campaign_version, save_campaign_version
    with connect() as conn:
        v1 = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
        assert v1["agent"] == cmp.DEFAULT_AGENT
        assert save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**v1, "agent": FEMALE_SHORT}) == 2
        data = {k: v1[k] for k in ("company", "agent_name", "topics", "triggers")}  # the local HTML page
        assert save_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID, {**data, "agent_name": "Asha"}) == 3
        latest = latest_campaign_version(conn, cmp.DEFAULT_CAMPAIGN_ID)
    assert latest["agent"] == FEMALE_SHORT and latest["agent_name"] == "Asha"


# ---------- what the agent says ----------

def test_the_default_prompt_is_unchanged():
    from prompts import build_system_prompt
    p = build_system_prompt(CUSTOMER, cv_with())
    assert "Sound casual and warm, like a friendly support person." in p
    assert 'You are a man: in Hindi use masculine forms for yourself ("samajh gaya"' in p
    assert "relaxed two-to-four minute chat" in p and "about four questions in all" in p
    assert "the call has run about four minutes" in p and "Start in Hinglish" in p


def test_a_female_formal_short_english_agent():
    from prompts import build_system_prompt, time_up
    cv = cv_with(FEMALE_SHORT)
    p = build_system_prompt(CUSTOMER, cv)
    assert 'You are a woman: in Hindi use feminine forms for yourself ("samajh gayi"' in p
    assert "You are a man" not in p and "samajh gaya" not in p.lower().replace("samajh gayi", "")
    assert 'always "aap" and "ji", complete sentences' in p
    assert "relaxed one-to-two minute chat" in p and "about two questions in all" in p
    assert "Start in English" in p  # fixed by the campaign, though the customer's record says Hindi
    assert time_up(cv) == "[The call has run about two minutes. Start wrapping up warmly now.]"


def test_scripted_lines_follow_the_gender():
    from prompts import opener
    from reply_filters import empty_reply
    cv = cv_with({**FEMALE_SHORT, "language": "customer"})
    line = opener(CUSTOMER, cv)
    assert "baat kar rahi hoon" in line and "call kar rahi hoon" in line and "raha" not in line
    assert "karungi" in lang.no_response_goodbye(lang.HINGLISH, lang.FEMALE)
    assert "karunga" in lang.no_response_goodbye(lang.HINGLISH, lang.MALE)
    assert "paayi" in empty_reply(lang.HINGLISH, lang.FEMALE) and "paaya" in empty_reply(lang.HINGLISH)
    assert "kar raha hoon" in opener(CUSTOMER, cv_with())  # unchanged for a male agent


def test_the_starting_language_can_be_fixed_by_the_campaign():
    english_customer = {**CUSTOMER, "language_hint": "english"}
    assert lang.start_language(english_customer, cv_with({"language": "hinglish"})) == lang.HINGLISH
    assert lang.start_language(CUSTOMER, cv_with({"language": "english"})) == lang.ENGLISH
    assert lang.start_language(CUSTOMER, cv_with()) == lang.HINGLISH  # follows the record, as before


def test_a_short_call_wraps_up_sooner():
    short = CallState(customer=CUSTOMER, wrap_at=2, end_at=4)
    assert guards.check("It heats up fast.", short, answers=2).rule == "wrap"
    assert guards.check("Packaging was fine.", short, answers=4).rule == "end"
    standard = CallState(customer=CUSTOMER)  # no length given: the guards' defaults
    assert guards.check("It heats up fast.", standard, answers=2).rule is None
    assert cmp.LENGTHS["standard"]["wrap_at"] == guards.WRAP_AT and cmp.LENGTHS["standard"]["end_at"] == guards.END_AT


def test_the_voice_comes_from_the_campaign(monkeypatch):
    from services import make_tts
    monkeypatch.setenv("TTS_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "test")
    monkeypatch.setenv("SARVAM_SPEAKER", "shubh")
    assert make_tts(sarvam_voice="ishita")._settings.voice == "ishita"  # the campaign wins over .env
    assert make_tts()._settings.voice == "shubh"


def test_the_bot_uses_the_campaigns_agent_settings():
    src = (ROOT / "agent" / "bot.py").read_text()
    assert 'make_tts(sarvam_voice=agent["voice"])' in src and "gender=agent[\"gender\"]" in src
    assert 'length["soft_secs"]' in src and "time_up(cv)" in src
    assert "lang.no_response_goodbye(state.language, state.gender)" in src


# ---------- the dashboard API ----------

def test_the_api_offers_the_choices_and_saves_them():
    from web.app import app
    from web.auth import require_user
    from db.database import assign_unowned, connect
    with connect() as conn:
        assign_unowned(conn, "owner@example.com")
    app.dependency_overrides[require_user] = lambda: {"id": "u", "email": "owner@example.com"}
    try:
        client = TestClient(app)
        got = client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()
        assert got["limits"]["agent"]["voices"]["female"][0] == "priya"
        assert got["current"]["agent"] == cmp.DEFAULT_AGENT
        body = {k: got["current"][k] for k in ("company", "agent_name", "topics", "triggers")}
        r = client.put(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}", json={**body, "agent": FEMALE_SHORT})
        assert r.json() == {"version": 2, "changed": True}
        assert client.get(f"/api/campaigns/{cmp.DEFAULT_CAMPAIGN_ID}").json()["current"]["agent"] == FEMALE_SHORT
    finally:
        app.dependency_overrides.clear()
