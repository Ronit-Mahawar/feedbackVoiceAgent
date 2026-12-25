"""D66: every call writes events.jsonl, and evals/call_report.py prints it as a timeline."""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT / "evals"))

from pipecat.frames.frames import (BotStartedSpeakingFrame, FunctionCallInProgressFrame,  # noqa: E402
                                   InterimTranscriptionFrame, LLMContextFrame, LLMFullResponseEndFrame,
                                   LLMFullResponseStartFrame, LLMTextFrame, TranscriptionFrame, TTSSpeakFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.observers.base_observer import FramePushed  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection  # noqa: E402

import call_report  # noqa: E402
from call_events import CallEventRecorder  # noqa: E402

DOWN, UP = FrameDirection.DOWNSTREAM, FrameDirection.UPSTREAM


class P:  # stands in for a processor; only identity matters
    def __init__(self, name):
        self.name = name


STT, AGG, LLM, TTS, OUT, NEXT = (P(n) for n in ("stt", "agg", "llm", "tts", "out", "next"))


def hop(frame, src, dst, direction=DOWN):
    return FramePushed(source=src, destination=dst, frame=frame, direction=direction, timestamp=0)


def record(tmp_path, hops) -> list[dict]:
    rec = CallEventRecorder(tmp_path / "events.jsonl", started=0.0, stt=STT, llm=LLM, tts=TTS, output=OUT)

    async def run():
        for h in hops:
            await rec.on_push_frame(h)

    asyncio.run(run())
    return call_report.read_jsonl(tmp_path / "events.jsonl")


def test_each_step_is_recorded_once_at_the_hop_that_defines_it(tmp_path):
    partial = InterimTranscriptionFrame(text="नहीं कौन", user_id="u", timestamp="0")
    final = TranscriptionFrame(text="Nahi, kaun ho?", user_id="u", timestamp="0")
    context = LLMContext(messages=[{"role": "user", "content": "[call connected]"},
                                   {"role": "user", "content": "Nahi, kaun ho?"}])
    ctx = LLMContextFrame(context=context)
    start, end = LLMFullResponseStartFrame(), LLMFullResponseEndFrame()
    words = [LLMTextFrame("Main Kabir "), LLMTextFrame("hoon.")]
    speak = TTSSpeakFrame("Main Kabir hoon.")
    bot = BotStartedSpeakingFrame()
    rows = record(tmp_path, [
        hop(VADUserStoppedSpeakingFrame(stop_secs=0.2), AGG, NEXT),
        hop(partial, STT, AGG), hop(partial, AGG, NEXT),          # seen twice, recorded once
        hop(final, STT, AGG),
        hop(ctx, AGG, NEXT), hop(ctx, NEXT, LLM),                 # recorded on its way into the LLM
        hop(start, LLM, NEXT), *[hop(w, LLM, NEXT) for w in words], hop(end, LLM, NEXT),
        hop(speak, NEXT, TTS),                                    # recorded on its way into the voice
        hop(bot, OUT, NEXT), hop(BotStartedSpeakingFrame(), OUT, NEXT, UP),  # the upstream copy is skipped
    ])
    kinds = [r["kind"] for r in rows]
    assert kinds == ["vad_stop", "stt_partial", "stt_final", "llm_in", "llm_out", "tts", "bot_start"]
    by = {r["kind"]: r for r in rows}
    assert by["stt_final"]["text"] == "Nahi, kaun ho?"
    assert [m["text"] for m in by["llm_in"]["messages"]] == ["[call connected]", "Nahi, kaun ho?"]
    assert by["llm_out"]["text"] == "Main Kabir hoon." and by["llm_out"]["first_token_s"] is not None
    assert by["tts"]["text"] == "Main Kabir hoon."


def test_only_new_messages_go_into_each_llm_in_row(tmp_path):
    context = LLMContext(messages=[{"role": "user", "content": "a"}])
    first = LLMContextFrame(context=context)
    rec_hops = [hop(first, AGG, LLM)]
    context2 = LLMContext(messages=[{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"},
                                    {"role": "user", "content": "[guard note]"}])
    rec_hops.append(hop(LLMContextFrame(context=context2), AGG, LLM))
    rows = record(tmp_path, rec_hops)
    assert [len(r["messages"]) for r in rows] == [1, 2]
    assert rows[1]["messages"][-1]["text"] == "[guard note]"


def test_tool_calls_are_recorded(tmp_path):
    call = FunctionCallInProgressFrame(function_name="end_call", tool_call_id="1",
                                       arguments={"reason": "completed", "goodbye": "Shukriya!"})
    rows = record(tmp_path, [hop(call, LLM, NEXT), hop(call, NEXT, TTS)])
    assert rows == [{"t": rows[0]["t"], "kind": "tool", "name": "end_call",
                     "args": {"reason": "completed", "goodbye": "Shukriya!"}}]


def test_a_failed_write_never_breaks_the_call(tmp_path):
    rec = CallEventRecorder(tmp_path / "missing-dir" / "events.jsonl", started=0.0,
                            stt=STT, llm=LLM, tts=TTS, output=OUT)
    rec.write("note", text="x")  # logs a warning, no exception
    rec.write("note", text="y")


def test_the_report_prints_a_readable_timeline(tmp_path):
    call = tmp_path / "20261210-000000-test"
    call.mkdir()
    rows = [
        {"t": 10.0, "kind": "vad_start"},
        {"t": 10.3, "kind": "stt_partial", "text": "नहीं"},
        {"t": 10.6, "kind": "stt_partial", "text": "नहीं कौन"},
        {"t": 11.0, "kind": "vad_stop"},
        {"t": 11.2, "kind": "score", "probability": 0.93, "finished": True},
        {"t": 11.36, "kind": "stt_final", "text": "Nahi, kaun ho?"},
        {"t": 11.4, "kind": "turn_stop", "by": "TranscriptTurnStop", "text": "Nahi, kaun ho?"},
        {"t": 11.41, "kind": "llm_in", "total": 4, "messages": [{"role": "user", "text": "Nahi, kaun ho?"}]},
        {"t": 11.6, "kind": "llm_out", "text": "Main Kabir hoon.", "first_token_s": 0.15},
        {"t": 11.62, "kind": "tts", "text": "Main Kabir hoon."},
        {"t": 11.85, "kind": "bot_start"},
    ]
    (call / "events.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
    (call / "latency.jsonl").write_text(json.dumps(
        {"t": 11.85, "total_ms": 850, "parts_ms": {"endpointing wait": 200, "LLM inference": 150}}))
    (call / "audio.json").write_text(json.dumps({"starts_at_t": 2.0}))
    text = call_report.timeline(call)
    assert "STT partial ×2, last: \"नहीं कौन\"" in text
    assert "STT final   \"Nahi, kaun ho?\"  (0.36 s after you stopped)" in text
    assert "Smart Turn 0.93 → finished" in text
    assert "[user] Nahi, kaun ho?" in text
    assert "first token 0.15 s" in text
    assert "reply took 0.85 s  (vad 0.20 · llm 0.15)" in text
    assert "[audio 8.0 s]" in text
    assert "partial  \"नहीं\"" in call_report.timeline(call, show_partials=True)


def test_the_bot_records_events():
    src = (ROOT / "agent" / "bot.py").read_text()
    assert "CallEventRecorder(" in src and "observers=[latency, events]" in src
