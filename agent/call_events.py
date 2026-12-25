"""Every step of a call, timestamped, in calls/<id>/events.jsonl (decision.md D66).

A Pipecat observer: it sees each frame as it passes between processors and writes one row for
the ones that matter for debugging a demo:

    vad_start / vad_stop      the voice detector heard speech start / stop
    stt_partial / stt_final   what speech-to-text heard (partials while they talk, then the final)
    score                     Smart Turn's score for a pause (also in turns.jsonl)
    turn_start / turn_stop    the customer's turn started / ended, with the strategy that decided
                              (written by the bot's turn handlers)
    llm_in                    the messages added to the LLM's context since its last request:
                              the customer's turn, guard notes, tool results, system notes
    llm_out                   the LLM's reply text, and when its first token came
    tool                      a tool call the LLM made, with its arguments
    tts                       each piece of text sent to the voice
    bot_start / bot_stop      the agent's audio started / stopped playing
    interrupt                 a barge-in cut the agent off
    error                     a service error
    note                      anything else the bot wants on the timeline (goodbye called off...)

"t" is seconds since the call started: the same clock as latency.jsonl, turns.jsonl and
audio.json's starts_at_t. evals/call_report.py prints it as a readable timeline.
"""
import json
import time
from pathlib import Path

from loguru import logger
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame, ErrorFrame,
                                   FunctionCallInProgressFrame, InterimTranscriptionFrame, InterruptionFrame,
                                   LLMContextFrame, LLMFullResponseEndFrame, LLMFullResponseStartFrame,
                                   LLMTextFrame, TextFrame, TranscriptionFrame, TTSSpeakFrame,
                                   VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.frame_processor import FrameDirection

# Frames broadcast both ways arrive as two frames; keep one row per moment.
_ONCE_WITHIN = 0.05
_SIMPLE = {
    VADUserStartedSpeakingFrame: "vad_start", VADUserStoppedSpeakingFrame: "vad_stop",
    BotStartedSpeakingFrame: "bot_start", BotStoppedSpeakingFrame: "bot_stop",
    InterruptionFrame: "interrupt",
}
_WATCH = (*_SIMPLE, InterimTranscriptionFrame, TranscriptionFrame, LLMContextFrame, LLMFullResponseStartFrame,
          LLMTextFrame, LLMFullResponseEndFrame, FunctionCallInProgressFrame, TextFrame, TTSSpeakFrame, ErrorFrame)


def message_row(m) -> dict:
    """A context message as plain JSON: role, text, tool calls."""
    if not isinstance(m, dict):
        return {"role": "provider-specific"}
    row = {"role": m.get("role")}
    content = m.get("content")
    if isinstance(content, list):
        content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
    if content:
        row["text"] = content
    if m.get("tool_calls"):
        row["tool_calls"] = [{"name": c.get("function", {}).get("name"), "args": c.get("function", {}).get("arguments")}
                             for c in m["tool_calls"] if isinstance(c, dict)]
    if m.get("role") == "tool":
        row["tool_call_id"] = m.get("tool_call_id")
    return row


class CallEventRecorder(BaseObserver):
    def __init__(self, path: Path, started: float, *, stt, llm, tts, output, **kwargs):
        super().__init__(**kwargs)
        self._path, self._started = path, started
        self._stt, self._llm, self._tts, self._output = stt, llm, tts, output
        self._seen: set[int] = set()
        self._last: dict[str, float] = {}
        self._sent = 0                 # context messages already shown to the LLM
        self._reply: list[str] = []
        self._first_token: float | None = None
        self._reply_started: float | None = None
        self._failed = False

    def now(self) -> float:
        return round(time.time() - self._started, 3)

    def write(self, kind: str, **fields):
        """One row; also used by the bot for its own notes. Never breaks the call."""
        if self._failed:
            return
        try:
            with open(self._path, "a") as f:
                f.write(json.dumps({"t": self.now(), "kind": kind, **fields}, ensure_ascii=False, default=str) + "\n")
        except Exception as e:  # noqa: BLE001
            self._failed = True
            logger.warning(f"📝 couldn't write call events: {e}")

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        # Each frame is seen at every hop; it's recorded once, at the hop that defines it
        # (from the STT, into the LLM, into the voice...), and its id remembered.
        if not isinstance(frame, _WATCH) or frame.id in self._seen:
            return
        src, dst = data.source, data.destination

        kind = next((k for cls, k in _SIMPLE.items() if isinstance(frame, cls)), None)
        if kind:
            if kind in ("bot_start", "bot_stop") and (src is not self._output or data.direction != FrameDirection.DOWNSTREAM):
                return
            t = self.now()
            if t - self._last.get(kind, -1.0) < _ONCE_WITHIN:
                return
            self._last[kind] = t
            self._seen.add(frame.id)
            self.write(kind)
            return

        if isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame)):
            if src is self._stt:
                self._seen.add(frame.id)
                self.write("stt_final" if isinstance(frame, TranscriptionFrame) else "stt_partial", text=frame.text)
        elif isinstance(frame, LLMContextFrame):
            if dst is self._llm:
                self._seen.add(frame.id)
                messages = frame.context.get_messages()
                if len(messages) < self._sent:
                    self._sent = 0  # the context was rebuilt
                new, self._sent = messages[self._sent:], len(messages)
                self.write("llm_in", messages=[message_row(m) for m in new], total=len(messages))
        elif isinstance(frame, LLMFullResponseStartFrame):
            if src is self._llm:
                self._seen.add(frame.id)
                self._reply, self._first_token, self._reply_started = [], None, self.now()
        elif isinstance(frame, LLMTextFrame) and src is self._llm:
            self._seen.add(frame.id)
            if self._first_token is None:
                self._first_token = self.now()
            self._reply.append(frame.text)
        elif isinstance(frame, LLMFullResponseEndFrame):
            if src is self._llm:
                self._seen.add(frame.id)
                first = (round(self._first_token - self._reply_started, 3)
                         if self._first_token is not None and self._reply_started is not None else None)
                self.write("llm_out", text="".join(self._reply), first_token_s=first)
                self._reply = []
        elif isinstance(frame, FunctionCallInProgressFrame):
            self._seen.add(frame.id)
            self.write("tool", name=frame.function_name, args=frame.arguments)
        elif isinstance(frame, (TextFrame, TTSSpeakFrame)):
            if dst is self._tts and not isinstance(frame, LLMTextFrame) and frame.text.strip():
                self._seen.add(frame.id)
                self.write("tts", text=frame.text)
        elif isinstance(frame, ErrorFrame):
            self._seen.add(frame.id)
            self.write("error", error=str(frame.error))
