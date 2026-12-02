"""D35: catching a goodbye spoken without end_call, and extraction model fallback."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

import llm_provider  # noqa: E402
from extraction import extract as ex  # noqa: E402
from goodbye import looks_like_goodbye  # noqa: E402


# ---------- goodbye detector ----------

@pytest.mark.parametrize("reply", [
    # Both real misses from the first two voice calls:
    "Accha, theek hai. Agar aapko koi bhi pareshani ho toh aap humein bata sakti hain. "
    "Baaki time dene ke liye shukriya, have a nice day!",
    "Aapka time dene ke liye bahut shukriya!",
    "Thank you so much for your time, Priya. Take care!",
    "Okay, bye!",
    "Shukriya Priya ji, apna khayal rakhiye.",
])
def test_goodbyes_are_caught(reply):
    assert looks_like_goodbye(reply)


@pytest.mark.parametrize("reply", [
    "Thank you for your time so far, can I ask one more thing?",   # ends in a question
    "Thanks for sharing that. Motor kitni loud hai?",
    "Oh, I'm really sorry to hear that. What went wrong with it?",
    "Accha, samajh gayi, shukriya batane ke liye.",                # thanks, but not a farewell
    "Main ek AI hoon, toh meri shaadi toh nahi ho sakti!",
    "",
])
def test_normal_replies_are_not_goodbyes(reply):
    assert not looks_like_goodbye(reply)


def test_only_the_end_of_the_reply_counts():
    # An early "have a nice day"-style phrase followed by more conversation isn't a goodbye.
    assert not looks_like_goodbye(
        "Take care while using it near water. Waise aap isme zyadatar kya banati hain. "
        "Mujhe batayiye.")


# ---------- extraction fallback ----------

class Overloaded(Exception):
    def __init__(self, code=503):
        super().__init__(f"{code} UNAVAILABLE")
        self.code = code


def _fake_extract(outcomes):
    """outcomes: model -> exception to raise, or anything else to return."""
    calls = []

    def fake(turns, customer, client=None, model=None, cv=None):
        calls.append(model)
        out = outcomes[model]
        if isinstance(out, Exception):
            raise out
        return out
    return fake, calls


def test_falls_back_down_the_chain_and_reports_the_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)
    monkeypatch.delenv("EXTRACTION_FALLBACK_MODELS", raising=False)
    assert llm_provider.model_chain("extraction") == [
        "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]

    fake, calls = _fake_extract({"gemini-3.8-flash": Overloaded(503),
                                 "gemini-3.6-flash": Overloaded(429),
                                 "gemini-3.5-flash-lite": "FEEDBACK"})
    monkeypatch.setattr(ex, "extract", fake)
    waits = []
    fb, model = ex.extract_with_fallback([], {}, sleep=waits.append)
    assert (fb, model) == ("FEEDBACK", "gemini-3.5-flash-lite")
    # primary tried twice (one retry after a pause), then each fallback once
    assert calls == ["gemini-3.8-flash", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
    assert waits == [ex.RETRY_WAIT_SECS]


def test_primary_recovering_on_retry_needs_no_fallback(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("EXTRACTION_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)
    state = {"n": 0}

    def flaky(turns, customer, client=None, model=None, cv=None):
        state["n"] += 1
        if state["n"] == 1:
            raise Overloaded()
        return model
    monkeypatch.setattr(ex, "extract", flaky)
    assert ex.extract_with_fallback([], {}, sleep=lambda s: None) == ("gemini-3.8-flash", "gemini-3.8-flash")


def test_non_overload_errors_do_not_fall_back(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.delenv("EXTRACTION_FALLBACK_MODELS", raising=False)
    fake, calls = _fake_extract({"gemini-3.8-flash": ex.ExtractionRefused("SAFETY")})
    monkeypatch.setattr(ex, "extract", fake)
    with pytest.raises(ex.ExtractionRefused):
        ex.extract_with_fallback([], {}, sleep=lambda s: None)
    assert len(calls) == 1


def test_everything_overloaded_raises_the_last_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("EXTRACTION_FALLBACK_MODELS", "")   # env can switch fallbacks off
    monkeypatch.delenv("EXTRACTION_MODEL", raising=False)
    fake, calls = _fake_extract({"gemini-3.8-flash": Overloaded()})
    monkeypatch.setattr(ex, "extract", fake)
    with pytest.raises(Overloaded):
        ex.extract_with_fallback([], {}, sleep=lambda s: None)
    assert calls == ["gemini-3.8-flash", "gemini-3.8-flash"]


def test_real_google_error_counts_as_overloaded():
    from google.genai import errors
    e = errors.ServerError(503, {"error": {"code": 503, "message": "high demand", "status": "UNAVAILABLE"}})
    assert ex.is_overloaded(e)
    assert not ex.is_overloaded(ValueError("bad json"))
