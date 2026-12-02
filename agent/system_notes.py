"""Keep the agent from speaking its notes aloud (decision.md D34, widened in D36).

System notes in the context are wrapped in square brackets ("[call connected]", D18). On
the first real call Gemini Flash-Lite imitated that and wrote its own note before the reply:
"[The customer's reply was cut off or unclear]\n\nSorry Priya, ...". On the third call it
used a different wrapper: "*(Note: The customer made a joke ... so I should respond
playfully.)*\n\nArre, ...". TTS spoke both. Prompt rules didn't stop it, so this guard sits
in code.

What is removed (speech never needs any of it; the prompt bans symbols):
- anything between "[" and "]" or "(" and ")", nested brackets included;
- a line that starts with "Note:", up to the end of that line;
- stray "*" (markdown emphasis), so "*(...)*" leaves nothing behind.

The text reaches us in sentence-sized chunks, and a note can contain a full stop
("[Silent for a while. Check in.]"), so the stripper remembers whether it is inside a note
across chunks, and is reset at the end of every reply and on interruption. An unclosed
note can therefore mute at most the rest of one reply, never the next one.
"""
import re

from loguru import logger
from pipecat.frames.frames import Frame, InterruptionFrame, LLMFullResponseEndFrame
from pipecat.processors.aggregators.llm_text_processor import LLMTextProcessor
from pipecat.processors.frame_processor import FrameDirection

_CLOSER = {"[": "]", "(": ")"}
_NOTE_LINE = "note:"
_NOTE_LINE_END = "\n"


class SystemNoteStripper:
    def __init__(self):
        self.reset()

    def reset(self):
        self.closers: list[str] = []  # what we are waiting for, innermost last
        self.at_line_start = True     # a "Note:" line only counts at the start of a line

    @property
    def in_note(self) -> bool:
        return bool(self.closers)

    def _nothing_to_strip(self, text: str) -> bool:
        if self.in_note or any(c in text for c in "[(*"):
            return False
        return _NOTE_LINE not in text.lower()

    def feed(self, text: str) -> str:
        if self._nothing_to_strip(text):
            if text.strip():
                self.at_line_start = text.rstrip(" \t").endswith("\n")
            elif "\n" in text:
                self.at_line_start = True
            return text  # fast path: leave spacing exactly as the aggregator produced it

        kept, removed = [], []
        i = 0
        while i < len(text):
            ch = text[i]
            if self.closers:
                removed.append(ch)
                if ch in _CLOSER and self.closers[-1] != _NOTE_LINE_END:
                    self.closers.append(_CLOSER[ch])
                elif ch == self.closers[-1]:
                    self.closers.pop()
                if ch == "\n":
                    self.at_line_start = True
                i += 1
                continue
            if ch in _CLOSER:
                self.closers.append(_CLOSER[ch])
                removed.append(ch)
            elif self.at_line_start and text[i:i + len(_NOTE_LINE)].lower() == _NOTE_LINE:
                self.closers.append(_NOTE_LINE_END)
                removed.append(text[i:i + len(_NOTE_LINE)])
                i += len(_NOTE_LINE)
                continue
            elif ch == "*":
                removed.append(ch)
            else:
                kept.append(ch)
                if ch == "\n":
                    self.at_line_start = True
                elif not ch.isspace():
                    self.at_line_start = False
            i += 1

        if any(c != "*" for c in removed):
            logger.warning(f"Dropped system-note text from agent speech: {''.join(removed)!r}")
        out = re.sub(r"\s+", " ", "".join(kept)).strip()
        # Keep one leading space so a cleaned chunk doesn't glue onto the previous sentence.
        return (" " + out) if out and text[:1].isspace() else out


def strip_system_notes(text: str) -> str:
    """One-shot version for a complete reply (text harness)."""
    return SystemNoteStripper().feed(text)


class SystemNoteFilter(LLMTextProcessor):
    """Sits between the LLM and TTS. Its rewrite reaches TTS *and* the context, so the saved
    transcript matches what the customer heard."""

    def __init__(self, **kwargs):
        self._stripper = SystemNoteStripper()

        async def _strip(text: str, _text_type) -> str:
            return self._stripper.feed(text)

        super().__init__(text_transforms=[("*", _strip)], **kwargs)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)  # flushes held text through _strip first
        if isinstance(frame, (LLMFullResponseEndFrame, InterruptionFrame)):
            self._stripper.reset()  # an unclosed note must not mute the next reply
