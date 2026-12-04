"""Call rules enforced in code for the fast Sarvam LLM (decision.md D56)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import guards  # noqa: E402
import language as lang  # noqa: E402
from call import CallState  # noqa: E402

import llm_provider  # noqa: E402


def state(**kw):
    return CallState(customer={"id": "c1"}, **kw)


def test_done_only_in_a_short_reply_without_a_question():
    for line in ("No, that's all, thanks.", "Nahi, bas itna hi.", "Ok bye", "That's it.", "Aur kuch nahi"):
        assert guards.is_done(line), line
    for line in ("Nahi, sab theek tha.", "Bas itna hi problem hai ki motor garam ho jaata hai aur band ho jaata hai",
                 "Is that all you need?", "Thank you", "Haan, das baje theek hai."):
        assert not guards.is_done(line), line


def test_safety_and_problem_words():
    assert guards.is_safety("The iron sparked at the plug and I got a small burn")
    assert guards.is_safety("Plug se current laga mujhe")
    assert not guards.is_safety("It heats up fast and the steam is strong")
    for line in ("Beech beech mein ruk jaata hai.", "Haan, mujhe red light aati hai.", "The motor stopped after 8 days",
                 "Matlab theek nahi chal raha hai."):
        assert guards.is_problem(line), line
    assert not guards.is_problem("It's been really good, it heats up fast and the steam is strong.")


def test_what_each_rule_does():
    g = guards.check("Nahi, bas itna hi.", state(language=lang.HINGLISH))
    assert (g.rule, g.force_tool) == ("done", "end_call") and "Hinglish" in g.note and g.note.startswith("[")
    g = guards.check("It sparked and burnt my hand", state())
    assert (g.rule, g.force_tool) == ("safety", "escalate_to_human") and '"safety"' in g.note
    # a problem gets a note, not a forced ticket (matching a campaign trigger is the model's call)
    g = guards.check("Beech beech mein ruk jaata hai.", state())
    assert (g.rule, g.force_tool) == ("problem", None)
    # ...on at most two turns per call, and not after a ticket exists
    assert guards.check("Ruk jaata hai", state(guards_used=["problem"])).rule == "problem"
    assert guards.check("Ruk jaata hai", state(guards_used=["problem", "problem"])).rule is None
    assert guards.check("Ruk jaata hai", state(escalations=[{"trigger": "defect"}])).rule is None
    # a safety ticket isn't raised twice; nothing at all once the call has ended
    assert guards.check("It sparked again", state(escalations=[{"trigger": "safety"}])).rule is None
    assert guards.check("bye", state(ended=True)).rule is None


def test_live_agent_can_use_sarvam_while_extraction_stays(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "sarvam")
    monkeypatch.delenv("LIVE_MODEL", raising=False)
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)
    assert llm_provider.live_provider() == "sarvam" and llm_provider.provider() == "gemini"
    assert llm_provider.model("live") == "sarvam-105b-conversations"
    assert llm_provider.model("extraction").startswith("gemini")
    assert llm_provider.live_api_key_var() == "SARVAM_API_KEY"
    monkeypatch.delenv("LIVE_LLM_PROVIDER")
    assert llm_provider.live_provider() == "gemini"  # unset: same as LLM_PROVIDER


def test_long_calls_wrap_up_then_end():
    # `answers` counts real answers only (D58), so the 4th one brings the wrap-up note
    assert guards.check("It heats up fast.", state(), answers=guards.WRAP_AT - 1).rule is None
    g = guards.check("It heats up fast.", state(), answers=guards.WRAP_AT)
    assert (g.rule, g.force_tool) == ("wrap", None) and "Don't open any new topic" in g.note
    g = guards.check("Packaging was fine.", state(language=lang.HINGLISH), answers=guards.END_AT)
    assert (g.rule, g.force_tool) == ("end", "end_call") and "Hinglish" in g.note
    # a ticket that's still needed comes before wrapping up
    assert guards.check("It stopped working", state(), answers=guards.END_AT).rule == "problem"


# What the customer really said in the 4 Dec 20:44 and 20:46 demos (D58)
@pytest.mark.parametrize("text", ["Haan.", "Aur kabhi kabhi", "Aapki. Haan. Aapki.", "Haan haan accha theek hai",
                                  "Toh banaya kisne? Ho.", "Matlab kya hi hota hai?", "Aapko kisne banaya",
                                  "Who made you"])
def test_fragments_and_questions_are_not_answers(text):
    assert not guards.is_answer(text)


@pytest.mark.parametrize("text", ["Aur kabhi kabhi use karta hoon", "Product accha hai lekin delivery late thi",
                                  "It heats up fast and the steam is strong.", "Pata nahi kya hua, band ho gaya"])
def test_real_answers_count(text):
    assert guards.is_answer(text)


def test_the_demo_call_no_longer_wraps_up_in_a_minute():
    said = ["Haan.", "Theek hai.", "Aapko kisne banaya?", "Toh banaya kisne? Ho.", "Aur kabhi kabhi",
            "Aapki. Haan. Aapki."]   # 6 turns, the old count wrapped up at the 5th
    assert guards.count_answers(said) == 0


def test_a_question_is_answered_before_wrapping_up_or_ending():
    assert guards.check("Toh banaya kisne?", state(), answers=guards.WRAP_AT).rule is None
    assert guards.check("Aapko kisne banaya", state(), answers=guards.END_AT).rule is None
    # "done" and "safety" still win over a question mark-free goodbye
    assert guards.check("Bas itna hi, bye", state(), answers=guards.END_AT).rule == "done"


def test_strict_smart_turn_needs_a_high_score(monkeypatch):
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
    import smart_turn
    monkeypatch.delenv("SMART_TURN_COMPLETE_AT", raising=False)
    monkeypatch.delenv("SMART_TURN_FALLBACK_SECS", raising=False)
    scores = []
    st = smart_turn.StrictSmartTurn(on_score=lambda p, done: scores.append((p, done)))
    assert st._params.stop_secs == smart_turn.FALLBACK_SECS == 1.2   # silence fallback, was 3 s
    for p in (0.7, 0.9):
        monkeypatch.setattr(LocalSmartTurnAnalyzerV3, "_predict_endpoint", lambda self, a, p=p: {"prediction": 1, "probability": p})
        assert st._predict_endpoint(None)["prediction"] == (1 if p >= 0.85 else 0)
    assert scores == [(0.7, False), (0.9, True)]   # Pipecat's default would have called 0.7 finished


def test_smart_turn_waits_longer_when_sure_they_are_mid_thought(monkeypatch):
    # D58: a 0.01 score still ended the turn after 1.2 s in the 20:46 demo
    from pipecat.audio.turn.smart_turn.base_smart_turn import EndOfTurnState
    from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
    import smart_turn
    for var in ("SMART_TURN_FALLBACK_SECS", "SMART_TURN_MIDTHOUGHT_BELOW", "SMART_TURN_MIDTHOUGHT_SECS"):
        monkeypatch.delenv(var, raising=False)
    st = smart_turn.StrictSmartTurn()

    def score(p):
        monkeypatch.setattr(LocalSmartTurnAnalyzerV3, "_predict_endpoint", lambda self, a: {"prediction": 0, "probability": p})
        st._predict_endpoint(None)

    score(0.01)
    assert st._stop_ms == 2500
    score(0.5)
    assert st._stop_ms == 1200       # unsure: the normal fallback
    score(0.05)
    st.clear()
    assert st._stop_ms == 1200       # a new turn starts with the normal fallback

    # the silence counter really uses it: 1.5 s of silence ends an unsure turn, not a mid-thought one
    chunk = bytes(2 * 160)           # 10 ms of 16 kHz int16 silence
    def silence_ends_turn(p, ms):
        st.clear()
        st.append_audio(chunk, is_speech=True)
        score(p)
        return any(st.append_audio(chunk, is_speech=False) == EndOfTurnState.COMPLETE for _ in range(ms // 10))
    st._sample_rate = 16000
    assert silence_ends_turn(0.5, 1500)
    assert not silence_ends_turn(0.01, 1500)
    assert silence_ends_turn(0.01, 2600)


def test_groq_qwen_is_a_guarded_live_provider(monkeypatch):
    # D59: the live agent on Qwen via Groq, with the same code guards as Sarvam
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "groq")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("LIVE_MODEL", raising=False)
    assert llm_provider.model("live") == "qwen/qwen3.8-27b"
    assert llm_provider.live_api_key_var() == "GROQ_API_KEY"
    assert llm_provider.live_needs_guards()
    assert llm_provider.model("extraction").startswith("gemini")
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "gemini")
    assert not llm_provider.live_needs_guards()


def test_groq_llm_service_runs_with_reasoning_off(monkeypatch):
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.delenv("LIVE_MODEL", raising=False)
    from pipecat.services.groq.llm import GroqLLMService
    from services import make_llm
    llm = make_llm("system")
    assert isinstance(llm, GroqLLMService)
    assert llm._settings.model == "qwen/qwen3.8-27b"
    assert llm._settings.reasoning_effort == "none"
