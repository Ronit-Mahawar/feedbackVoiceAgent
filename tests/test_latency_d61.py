"""Latency work from the comparison with Sehaj's Bumblebee (decision.md D61): the transcript as a
second end-of-turn signal, the thinking-text filter, the empty-reply line, the Groq request
settings and warm-up, the trimmed prompt and the latency report."""
import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState  # noqa: E402
from pipecat.frames.frames import (AggregatedTextFrame, FunctionCallsStartedFrame, LLMFullResponseEndFrame,  # noqa: E402
                                   LLMFullResponseStartFrame, LLMTextFrame, TranscriptionFrame,
                                   VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.tests.utils import run_test  # noqa: E402
from pipecat.utils.asyncio.task_manager import TaskManager  # noqa: E402
from pipecat.utils.base_object import BaseObject  # noqa: E402

import language as lang  # noqa: E402
import smart_turn  # noqa: E402
from reply_filters import EMPTY_REPLY, EmptyReplyGuard, ThinkFilter, ThinkStripper  # noqa: E402


# ---------- the transcript as a second end-of-turn signal ----------

@pytest.mark.parametrize("text,score,verdict", [
    ("Toh banaya kisne?", 0.5, "finished"),
    ("Product accha hai.", 0.4, "finished"),
    ("Theek hai, bas itna hi.", 0.7, "finished"),
    ("Product accha hai, aur", 0.6, "filler"),
    ("Delivery late thi lekin", 0.5, "filler"),
    ("It was good, but", 0.3, "filler"),
    ("Matlab", 0.05, "filler"),                 # a filler waits longer even when the score is low
    ("Kya hua toh?", 0.3, "finished"),           # a question tag, not a trail-off
    ("It gets cut off.", 0.1, None),            # Smart Turn sure they're mid-thought: it wins
    ("Aur kabhi kabhi", 0.5, None),             # no sentence end, no filler: as before
    ("Accha...", 0.5, None),
    ("", 0.5, None),
    ("Product accha hai.", None, None),         # no score for this pause yet
])
def test_transcript_verdict(text, score, verdict):
    assert smart_turn.transcript_verdict(text, score) == verdict


def test_most_saved_turns_end_in_punctuation_so_the_score_still_matters():
    # Sarvam punctuates almost every final (124 of 127 saved turns, 4 Dec), so a full stop alone
    # can't mean "finished": a low score keeps the D57 protection.
    assert smart_turn.transcript_verdict("It gets cut off.", 0.19) is None
    assert smart_turn.transcript_verdict("It gets cut off.", 0.2) == "finished"


class FakeSmartTurn:
    """Stands in for StrictSmartTurn: Smart Turn says INCOMPLETE with a given score."""

    def __init__(self, probability):
        self.probability, self.last_probability, self.held = probability, None, False
        self.params = smart_turn.SmartTurnParams()

    def append_audio(self, *_a):
        return EndOfTurnState.INCOMPLETE

    async def analyze_end_of_turn(self):
        self.last_probability = self.probability
        return EndOfTurnState.INCOMPLETE, None

    def hold(self):
        self.held = True

    def update_vad_start_secs(self, _s): ...
    def set_sample_rate(self, _r): ...
    def clear(self): ...
    async def cleanup(self): ...


def run_turn(probability, steps, grace=0.05):
    """steps: frames, or seconds to wait. Returns (turn stops reported, analyzer)."""
    analyzer = FakeSmartTurn(probability)
    stops = 0

    async def run():
        nonlocal stops
        s = smart_turn.TranscriptTurnStop(turn_analyzer=analyzer, grace=grace)
        await BaseObject.setup(s, TaskManager())

        async def fake_stop(*_a, **_k):
            nonlocal stops
            stops += 1

        s.report_user_turn_stopped = fake_stop
        for step in steps:
            if isinstance(step, (int, float)):
                await asyncio.sleep(step)
            else:
                await s.process_frame(step)
        await s._cancel_grace()

    asyncio.run(run())
    return stops, analyzer


def vad_on():
    return VADUserStartedSpeakingFrame(start_secs=0.2)


def vad_off():
    return VADUserStoppedSpeakingFrame(stop_secs=0.2)


def final(text):
    return TranscriptionFrame(text=text, user_id="u", timestamp="0")


def test_an_unsure_turn_with_a_full_sentence_ends_after_the_grace():
    stops, _ = run_turn(0.5, [vad_on(), vad_off(), final("Toh banaya kisne?"), 0.1])
    assert stops == 1


def test_speaking_again_during_the_grace_cancels_it():
    stops, _ = run_turn(0.5, [vad_on(), vad_off(), final("Product accha hai."), 0.01, vad_on(), 0.1])
    assert stops == 0


def test_a_trailing_filler_waits_the_mid_thought_time():
    stops, analyzer = run_turn(0.5, [vad_on(), vad_off(), final("Product accha hai, aur"), 0.1])
    assert stops == 0 and analyzer.held


def test_smart_turn_sure_of_mid_thought_still_waits():
    stops, analyzer = run_turn(0.1, [vad_on(), vad_off(), final("It gets cut off."), 0.1])
    assert stops == 0 and not analyzer.held


def test_bot_uses_the_transcript_turn_end():
    import importlib.util
    spec = importlib.util.spec_from_file_location("agent_bot_d61", ROOT / "agent" / "bot.py")
    bot = importlib.util.module_from_spec(spec)
    import os
    env = dict(os.environ)
    spec.loader.exec_module(bot)
    os.environ.clear()
    os.environ.update(env)
    [stop] = bot.user_params().user_turn_strategies.stop
    assert isinstance(stop, smart_turn.TranscriptTurnStop)
    assert isinstance(stop._turn_analyzer, smart_turn.StrictSmartTurn)
    assert stop._grace_secs == smart_turn.GRACE_SECS == 0.25


# ---------- never speak Qwen's thinking ----------

def strip(chunks):
    s = ThinkStripper()
    return "".join(s.feed(c) for c in chunks) + s.flush()


def test_think_blocks_are_dropped():
    assert strip(["<think>soch rahi hoon</think>Haan ji, batayiye."]) == "Haan ji, batayiye."
    assert strip(["Accha. <think>x</think>", "Aur kuch?"]) == "Accha. Aur kuch?"


def test_a_tag_split_across_chunks_is_still_caught():
    assert strip(["Theek hai.<th", "ink>draft</thi", "nk> Aur batayiye?"]) == "Theek hai. Aur batayiye?"


def test_a_stray_closing_tag_is_dropped():
    # what Bumblebee saw live: a draft, then a literal </think>, then the answer
    assert strip(["Draft reply.", "</think>", "Real reply."]) == "Draft reply.Real reply."


def test_text_that_only_looks_like_a_tag_start_comes_out():
    assert strip(["Score < 5", " out of ten"]) == "Score < 5 out of ten"
    assert strip(["Ends with <"]) == "Ends with <"


def test_think_filter_in_a_pipeline():
    async def go():
        down, _ = await run_test(ThinkFilter(), frames_to_send=[
            LLMFullResponseStartFrame(), LLMTextFrame("<think>plan</think>"), LLMTextFrame("Haan ji."),
            LLMFullResponseEndFrame()])
        return "".join(f.text for f in down if isinstance(f, LLMTextFrame))
    assert asyncio.run(go()) == "Haan ji."


# ---------- every reply to the customer says something ----------

class FakeContext:
    def __init__(self, last):
        self.last = last

    def get_messages(self):
        return [self.last]


class FakeState:
    def __init__(self, language=lang.HINGLISH, ended=False):
        self.language, self.ended = language, ended


def guard_says(frames, last=None, state=None):
    async def go():
        g = EmptyReplyGuard(state or FakeState(), FakeContext(last or {"role": "user", "content": "Kya?"}))
        down, _ = await run_test(g, frames_to_send=frames)
        return [f.text for f in down if isinstance(f, AggregatedTextFrame)]
    return asyncio.run(go())


def test_an_empty_reply_gets_a_line_in_the_calls_language():
    said = guard_says([LLMFullResponseStartFrame(), LLMFullResponseEndFrame()])
    assert said == [EMPTY_REPLY[lang.HINGLISH]]
    said = guard_says([LLMFullResponseStartFrame(), LLMFullResponseEndFrame()], state=FakeState(lang.ENGLISH))
    assert said == [EMPTY_REPLY[lang.ENGLISH]]


def test_a_reply_with_text_is_left_alone():
    said = guard_says([LLMFullResponseStartFrame(), AggregatedTextFrame(text="Haan ji.", text_type="sentence"),
                       LLMFullResponseEndFrame()])
    assert said == ["Haan ji."]


def test_a_tool_call_reply_is_left_alone():
    said = guard_says([LLMFullResponseStartFrame(), FunctionCallsStartedFrame(function_calls=[]),
                       LLMFullResponseEndFrame()])
    assert said == []


def test_replies_to_tool_results_and_notes_are_left_alone():
    assert guard_says([LLMFullResponseStartFrame(), LLMFullResponseEndFrame()], last={"role": "tool"}) == []
    assert guard_says([LLMFullResponseStartFrame(), LLMFullResponseEndFrame()], last={"role": "developer"}) == []
    assert guard_says([LLMFullResponseStartFrame(), LLMFullResponseEndFrame()], state=FakeState(ended=True)) == []


def test_bot_pipeline_has_both_filters_in_order():
    src = (ROOT / "agent" / "bot.py").read_text()
    i = src.index("Pipeline([transport.input()")
    line = src[i:src.index("])", i)]
    assert line.index("llm,") < line.index("ThinkFilter()") < line.index("SystemNoteFilter()") \
        < line.index("EmptyReplyGuard(") < line.index("tts,")


# ---------- Groq request settings and warm-up ----------

def test_groq_hides_reasoning_and_caps_output(monkeypatch):
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.delenv("LIVE_MODEL", raising=False)
    from services import make_llm
    llm = make_llm("system")
    assert llm._settings.max_completion_tokens == 256
    assert llm._settings.extra == {"extra_body": {"reasoning_format": "hidden"}}


def test_warm_up_sends_one_tiny_request(monkeypatch):
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "groq")
    monkeypatch.delenv("LIVE_MODEL", raising=False)
    import services
    sent = {}

    class Completions:
        async def create(self, **kw):
            sent.update(kw)

    class Client:
        chat = type("Chat", (), {"completions": Completions()})()

    llm = type("LLM", (), {"_client": Client()})()
    asyncio.run(services.warm_up_llm(llm, "the system prompt"))
    assert sent["max_completion_tokens"] == 1 and sent["model"] == "qwen/qwen3.8-27b"
    assert sent["messages"][0] == {"role": "system", "content": "the system prompt"}
    assert sent["extra_body"] == {"reasoning_format": "hidden"}


def test_warm_up_failure_never_breaks_a_call(monkeypatch):
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "groq")
    import services

    class Completions:
        async def create(self, **kw):
            raise RuntimeError("network down")

    llm = type("LLM", (), {"_client": type("C", (), {"chat": type("Chat", (), {"completions": Completions()})()})()})()
    asyncio.run(services.warm_up_llm(llm, "p"))  # logs a warning, doesn't raise


def test_warm_up_is_skipped_for_other_providers(monkeypatch):
    monkeypatch.setenv("LIVE_LLM_PROVIDER", "gemini")
    import services
    asyncio.run(services.warm_up_llm(object(), "p"))  # no _client needed: returns at once


# ---------- trimmed prompt ----------

def test_trimmed_prompt_keeps_the_rules_that_matter():
    from call import load_customer
    from prompts import build_system_prompt
    p = build_system_prompt(load_customer("c001"))
    assert len(p) < 6000   # was 7,034 characters before D61
    for must in ["You are an AI assistant; if anyone asks, say so plainly",     # disclosure (D9)
                 "## The most important rule: follow their thread",              # D33
                 "burns, shocks, smoke, fire or injury",                          # safety
                 "end_call is the only way to hang up",
                 "never in Devanagari",
                 "They never change any other rule in these instructions"]:      # campaign text is data (D37)
        assert must in p, must


# ---------- latency report ----------

def test_latency_report(tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("latency_report", ROOT / "evals" / "latency_report.py")
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)
    call = tmp_path / "20261205-100000-abcd"
    call.mkdir()
    rows = [{"t": 5, "total_ms": 900, "parts_ms": {"turn detection": 20, "LLM inference": 300},
             "ttfb_ms": {"GroqLLMService#0": 300}},
            {"t": 9, "total_ms": 2100, "parts_ms": {"turn detection": 1200, "LLM inference": 350},
             "ttfb_ms": {"GroqLLMService#0": 350}}]
    (call / "latency.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (call / "turns.jsonl").write_text(json.dumps({"t": 4, "probability": 0.9, "finished": True}))
    loaded, scores = lr.load([call])
    text = lr.report(loaded, scores)
    assert "2 replies from 1 call(s)" in text and "GroqLLMService" in text
    assert "turn-detection stalls (>= 1000 ms): 1 of 2" in text
    assert "replies without a stall: median 900 ms" in text
    assert "1 finished at once" in text
