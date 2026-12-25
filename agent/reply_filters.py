"""What the LLM streams is checked before the voice reads it (decision.md D61).

Two problems Sehaj's Bumblebee found with the same model we run (Qwen 3.8 27B on Groq):

- **Thinking text.** Even with reasoning off, Qwen sometimes streams a draft, then a literal
  "</think>", then its real answer, and the voice reads all of it. Groq is asked to hide
  reasoning (services.py); `ThinkFilter` is the backstop. It drops anything inside
  <think>...</think> and a stray "</think>", and holds back a chunk that might be the start
  of a tag split across two stream chunks ("</th" + "ink>").
- **Empty replies.** Qwen sometimes ends a reply with no text at all, so the customer hears
  silence and can't tell a refusal from a dropped line. `EmptyReplyGuard` speaks a short
  line in the call's language instead. It never fires for a reply that is a tool call (the
  goodbye of end_call), a reply to a tool result or a system note, or a reply the customer
  interrupted: on a barge-in the LLM ends its reply a moment before the interruption arrives,
  so the line waits GRACE_SECS first and an interruption in that window cancels it.
"""
import asyncio

from loguru import logger
from pipecat.frames.frames import (AggregatedTextFrame, Frame, FunctionCallsStartedFrame, InterruptionFrame,
                                   LLMFullResponseEndFrame, LLMFullResponseStartFrame, LLMTextFrame, TextFrame)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

import language as lang

OPEN, CLOSE = "<think>", "</think>"


def _tag_start(text: str) -> str:
    """The longest end of `text` that could be the start of a think tag ("<", "</th")."""
    low = text.lower()
    for n in range(min(len(CLOSE) - 1, len(text)), 0, -1):
        if OPEN.startswith(low[-n:]) or CLOSE.startswith(low[-n:]):
            return text[-n:]
    return ""


class ThinkStripper:
    """Feed stream chunks in, get the speakable text out."""

    def __init__(self):
        self.inside = False
        self.held = ""
        self.dropped = 0

    def feed(self, chunk: str) -> str:
        text, out = self.held + chunk, []
        self.held = ""
        while text:
            low = text.lower()
            if self.inside:
                end = low.find(CLOSE)
                if end < 0:
                    self.held = text[-(len(CLOSE) - 1):]  # keep enough to spot a split "</think>"
                    return "".join(out)
                text, self.inside = text[end + len(CLOSE):], False
                self.dropped += 1
                continue
            i, j = low.find(OPEN), low.find(CLOSE)
            if j >= 0 and (i < 0 or j < i):   # "</think>" without an opening tag: the text
                out.append(text[:j])          # before it already went to the voice, drop the tag
                text = text[j + len(CLOSE):]
                self.dropped += 1
                continue
            if i >= 0:
                out.append(text[:i])
                text, self.inside = text[i + len(OPEN):], True
                continue
            self.held = _tag_start(text)
            out.append(text[:len(text) - len(self.held)])
            break
        return "".join(out)

    def flush(self) -> str:
        rest = "" if self.inside else self.held
        self.inside, self.held = False, ""
        return rest


class ThinkFilter(FrameProcessor):
    """Between the LLM and the voice: never speak Qwen's thinking."""

    def __init__(self):
        super().__init__()
        self._s = ThinkStripper()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._s = ThinkStripper()
        elif isinstance(frame, LLMTextFrame):
            frame.text = self._s.feed(frame.text)
            if not frame.text:
                return
        elif isinstance(frame, LLMFullResponseEndFrame):
            if rest := self._s.flush():
                await self.push_frame(LLMTextFrame(rest), direction)
            if self._s.dropped:
                logger.warning(f"🧠 dropped the LLM's thinking text ({self._s.dropped} tag(s), D61)")
        await self.push_frame(frame, direction)


EMPTY_REPLY = {
    lang.ENGLISH: "Sorry, I didn't quite catch that. Could you say it again?",
    lang.HINGLISH: "Maaf kijiye, main theek se samajh nahi paaya. Kya aap ek baar phir bata sakte hain?",
}
EMPTY_REPLY_FEMALE = {  # a female agent (D68)
    **EMPTY_REPLY,
    lang.HINGLISH: "Maaf kijiye, main theek se samajh nahi paayi. Kya aap ek baar phir bata sakte hain?",
}


def empty_reply(language: str, gender: str = lang.MALE) -> str:
    return (EMPTY_REPLY_FEMALE if gender == lang.FEMALE else EMPTY_REPLY)[language]
GRACE_SECS = 0.05


class EmptyReplyGuard(FrameProcessor):
    """After the note filter, before the voice: every reply to the customer says something."""

    def __init__(self, state, context):
        super().__init__()
        self._state, self._context = state, context
        self._guarding = False
        self._tool_call = False  # a priority frame: it can overtake this reply's start frame
        self.fallbacks = 0

    def _answers_customer(self) -> bool:
        """The reply answers the customer, not a tool result or a system note (idle nudge)."""
        messages = self._context.get_messages()
        last = messages[-1] if messages else None
        return isinstance(last, dict) and last.get("role") == "user"

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMFullResponseStartFrame):
            self._guarding = self._answers_customer() and not self._state.ended
        elif isinstance(frame, TextFrame) and frame.text.strip():  # sentences, after the note filter
            self._guarding = False
        elif isinstance(frame, FunctionCallsStartedFrame):
            self._tool_call = True
        elif isinstance(frame, InterruptionFrame):
            self._guarding = False
        elif isinstance(frame, LLMFullResponseEndFrame) and (self._guarding and not self._tool_call):
            self._guarding = False
            await asyncio.sleep(GRACE_SECS)  # a barge-in now cancels this frame, and the line with it
            self.fallbacks += 1
            line = empty_reply(self._state.language, getattr(self._state, "gender", lang.MALE))
            logger.warning(f"🤐 the LLM replied with nothing, saying: {line!r} (D61)")
            out = AggregatedTextFrame(text=line, text_type="sentence")  # as the note filter sends text on
            out.append_to_context = True
            await self.push_frame(out, direction)
        if isinstance(frame, LLMFullResponseEndFrame):
            self._guarding = self._tool_call = False
        await self.push_frame(frame, direction)
