"""Gemini provider tests (D32). No API key needed: the Gemini client is replaced by a fake
that returns scripted responses, so only our wiring is tested, not Gemini's quality."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import llm_provider  # noqa: E402
from extraction.normalize import normalize  # noqa: E402
from extraction.schema import CallFeedback  # noqa: E402


@pytest.fixture(autouse=True)
def gemini_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-not-a-real-key")
    for var in ("LIVE_MODEL", "EXTRACTION_MODEL", "JUDGE_MODEL"):
        monkeypatch.delenv(var, raising=False)


def _part(text=None, thought=False, call=None):
    return SimpleNamespace(text=text, thought=thought, function_call=call)


def _resp(*parts, finish="STOP"):
    content = SimpleNamespace(role="model", parts=list(parts))
    return SimpleNamespace(candidates=[SimpleNamespace(content=content, finish_reason=finish)],
                           prompt_feedback=None, text=None)


class FakeModels:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def generate_content(self, model, contents, config):
        # Copy lists: the chat keeps appending to the same history object.
        snapshot = contents if isinstance(contents, str) else list(contents)
        self.requests.append({"model": model, "contents": snapshot, "config": config})
        return self.responses.pop(0)


# ---------- provider selection ----------

def test_gemini_defaults_follow_the_decision():
    assert llm_provider.model("live") == "gemini-3.5-flash-lite"
    assert llm_provider.model("extraction") == "gemini-3.8-flash"
    assert llm_provider.api_key_var() == "GEMINI_API_KEY"


def test_model_override_and_unknown_provider(monkeypatch):
    monkeypatch.setenv("LIVE_MODEL", "gemini-3.6-flash")
    assert llm_provider.model("live") == "gemini-3.6-flash"
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(RuntimeError, match="Unknown LLM_PROVIDER"):
        llm_provider.provider()


def test_check_env_asks_for_the_gemini_key(monkeypatch):
    from services import check_env
    monkeypatch.setenv("STT_PROVIDER", "sarvam")
    monkeypatch.setenv("TTS_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "x")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert check_env() == []
    monkeypatch.delenv("GEMINI_API_KEY")
    assert check_env() == ["GEMINI_API_KEY"]


def test_live_llm_is_pipecat_google_service():
    from pipecat.services.google.llm import GoogleLLMService
    from services import make_llm
    llm = make_llm("system prompt")
    assert isinstance(llm, GoogleLLMService)
    assert llm._settings.model == "gemini-3.5-flash-lite"


# ---------- text chat ----------

def test_text_chat_tool_loop_and_transcript(monkeypatch):
    import google.genai
    from call import load_customer
    from textchat import TextCall

    fake = FakeModels([
        _resp(_part("thinking about noise", thought=True), _part("Accha, motor kitni loud hai?")),
        _resp(_part(call=SimpleNamespace(id="fc-1", name="end_call",
                                         args={"reason": "completed", "goodbye": "Thank you, bye!"}))),
    ])
    monkeypatch.setattr(google.genai, "Client", lambda **kw: SimpleNamespace(models=fake))

    call = TextCall(load_customer("c001"))
    call.customer_says("Blender accha hai but motor bahut noise karti hai")
    call.customer_says("Bas itna hi")

    assert call.state.ended and call.state.outcome == "completed"
    # The model's own turn goes back to Gemini untouched (it carries thought signatures).
    # history: [call connected], opener, customer line, model turn, customer line
    first_model_turn = fake.requests[1]["contents"][3]
    assert first_model_turn.parts[1].text == "Accha, motor kitni loud hai?"
    assert fake.requests[0]["model"] == "gemini-3.5-flash-lite"

    turns = normalize(call.chat.transcript())
    texts = " ".join(t["text"] for t in turns)
    assert "thinking about noise" not in texts                    # thoughts never saved as speech
    assert any(t["text"].startswith("[tool] end_call") for t in turns)
    assert turns[-1] == {"speaker": "agent", "text": "Thank you, bye!"}
    customer = [t for t in turns if t["speaker"] == "customer"]
    assert "motor bahut noise" in customer[0]["text"]
    assert all(t["speaker"] == "system" for t in turns[:1])       # [call connected]


def test_text_chat_sends_function_response_with_call_id(monkeypatch):
    import google.genai
    from call import load_customer
    from textchat import TextCall

    fake = FakeModels([
        _resp(_part(call=SimpleNamespace(id="fc-9", name="schedule_callback", args={"when": "kal 6 baje"}))),
        _resp(_part("Theek hai, kal 6 baje call karenge.")),
    ])
    monkeypatch.setattr(google.genai, "Client", lambda **kw: SimpleNamespace(models=fake))
    call = TextCall(load_customer("c001"))
    call.customer_says("Abhi busy hoon, kal shaam 6 baje call karo")

    sent = fake.requests[1]["contents"][-1]
    resp = sent.parts[0].function_response
    assert (resp.id, resp.name, resp.response["when"]) == ("fc-9", "schedule_callback", "kal 6 baje")
    assert call.state.callback_time == "kal 6 baje"


# ---------- extraction ----------

FEEDBACK_JSON = json.dumps({
    "feedback_depth": "partial", "overall_sentiment": "mixed", "overall_rating": None,
    "would_recommend": "not_asked", "languages_used": ["hinglish"],
    "summary": "Likes the blender, but the motor is loud.",
    "topics": [{"topic": "product", "sentiment": "negative", "summary": "Loud motor.",
                "quote": "motor bahut noise karti hai"}],
    "issues": [], "suggestions": [], "follow_up_needed": False, "follow_up_reason": None,
    "triggers_hit": [],
})
TURNS = [{"speaker": "customer", "text": "Blender accha hai but motor bahut noise karti hai"}]
CUSTOMER = {"name": "Priya", "product": "PowerBlend 600"}


def _extract_with(resp):
    from extraction.extract import extract
    fake = FakeModels([resp])
    fb = extract(TURNS, CUSTOMER, client=SimpleNamespace(models=fake))
    return fb, fake.requests[0]


def test_gemini_extraction_parses_and_uses_schema():
    resp = _resp(finish="STOP")
    resp.text = FEEDBACK_JSON
    fb, req = _extract_with(resp)
    assert isinstance(fb, CallFeedback) and fb.topics[0].quote == "motor bahut noise karti hai"
    assert req["model"] == "gemini-3.8-flash"
    assert req["config"].response_json_schema["title"] == "CallFeedback"
    assert "motor bahut noise" in req["contents"]


def test_gemini_extraction_blocked_and_truncated():
    from extraction.extract import ExtractionRefused
    blocked = _resp(finish="SAFETY")
    with pytest.raises(ExtractionRefused):
        _extract_with(blocked)
    cut = _resp(finish="MAX_TOKENS")
    cut.text = FEEDBACK_JSON[:40]
    with pytest.raises(RuntimeError, match="incomplete"):
        _extract_with(cut)


def test_gemini_config_accepts_feedback_schema():
    """The SDK validates the config; make sure our Pydantic schema goes through."""
    from extraction.extract import gemini_config
    cfg = gemini_config()
    assert cfg.response_mime_type == "application/json"
    assert "topics" in cfg.response_json_schema["required"]


def test_voice_transcript_with_gemini_thought_signatures():
    """Bug 8: Pipecat keeps Gemini thought signatures in the context as LLMSpecificMessage
    objects. The first real voice call saved them as strings and extraction crashed."""
    from pipecat.processors.aggregators.llm_context import LLMContext, LLMSpecificMessage

    sig = LLMSpecificMessage(llm="google", message={"type": "thought_signature", "signature": b"\x12"})
    ctx = LLMContext(messages=[
        {"role": "user", "content": "[call connected]"},
        {"role": "assistant", "content": "Hi, is this Priya?"},
        {"role": "user", "content": "Haan"},
        sig,
        {"role": "assistant", "content": "Accha, blender kaisa chal raha hai?"},
    ])

    # The bot no longer saves them ...
    import bot
    saved = [m for m in ctx.get_messages() if not isinstance(m, bot.LLMSpecificMessage)]
    assert all(isinstance(m, dict) for m in saved) and len(saved) == 4

    # ... and calls saved before the fix (signature stringified by default=str) still normalize.
    old_file = json.loads(json.dumps(ctx.get_messages(), default=str))
    turns = normalize(old_file)
    assert [t["speaker"] for t in turns] == ["system", "agent", "customer", "agent"]
    assert not any("thought_signature" in t["text"] for t in turns)
