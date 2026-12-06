"""Stricter end-of-turn detection, so the agent doesn't answer into the customer's pauses (decision.md D57).

Pipecat's default: after 0.2 s of silence, Smart Turn v3 scores how likely the customer has
finished; above 0.5 the turn ends, otherwise it waits, and 3 s of silence ends it anyway.
With Gemini (1.5-4 s to answer) a wrong "finished" rarely mattered: the customer resumed
before the agent spoke and Pipecat dropped the reply. With Sarvam (~0.4 s, D56) the agent
now speaks into the pause. In the 4 Dec demo, "It gets cut off." ... "In between." was split
in two, and two unsure turns sat through the full 3 s fallback (3.6 s and 5.9 s replies).

So:
- the turn ends at once only when Smart Turn is very sure (SMART_TURN_COMPLETE_AT, 0.85);
- when it isn't, SMART_TURN_FALLBACK_SECS (1.2 s) of silence ends the turn instead of 3 s;
- every score is logged (and written to the call's turns.jsonl), so both numbers can be
  tuned from real calls.

D58: when Smart Turn is sure they're mid-thought (score below SMART_TURN_MIDTHOUGHT_BELOW,
0.2), the silence fallback is SMART_TURN_MIDTHOUGHT_SECS (2.5 s) instead. In the 4 Dec 20:46
demo a 0.01 score ("Aur kabhi kabhi...") still ended the turn after 1.2 s and the agent spoke
over the rest of the sentence. Unsure scores (0.2 to 0.85) keep the 1.2 s fallback.

D61: the transcript is a second signal (an idea from Sehaj's Bumblebee). Most turns ended on
the 1.2 s timer (median turn detection 1065 ms), because Smart Turn rarely reaches 0.85. So
when it is unsure (0.2 to 0.85), the final transcript decides (`transcript_verdict`):
- it ends a sentence ("?", ".", "!", "।") and the last word isn't a filler: the turn ends
  after TURN_GRACE_SECS (0.25 s), unless they start speaking again;
- the last word is a filler ("aur", "matlab", "toh", "lekin", "so", "and"...): they're
  mid-thought, so the silence fallback becomes the 2.5 s mid-thought wait.
Sarvam ends almost every final transcript with punctuation (124 of 127 saved turns), so
punctuation alone would end nearly every turn; that's why a score below 0.2 still wins.
"""
import asyncio
import os
import re
from collections.abc import Callable

from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3
from pipecat.frames.frames import TranscriptionFrame, VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy

COMPLETE_AT = 0.85
FALLBACK_SECS = 1.2
MIDTHOUGHT_BELOW = 0.2
MIDTHOUGHT_SECS = 2.5
GRACE_SECS = 0.25   # D61, default chosen by Claude (the value Bumblebee runs with)


def complete_at() -> float:
    return float(os.getenv("SMART_TURN_COMPLETE_AT", COMPLETE_AT))


def fallback_secs() -> float:
    return float(os.getenv("SMART_TURN_FALLBACK_SECS", FALLBACK_SECS))


def midthought_below() -> float:
    return float(os.getenv("SMART_TURN_MIDTHOUGHT_BELOW", MIDTHOUGHT_BELOW))


def midthought_secs() -> float:
    return float(os.getenv("SMART_TURN_MIDTHOUGHT_SECS", MIDTHOUGHT_SECS))


def grace_secs() -> float:
    return float(os.getenv("TURN_GRACE_SECS", GRACE_SECS))


# Words people trail off on when they haven't finished: "product accha hai, aur...".
# Roman (Sarvam translit, our finals), Devanagari (other STT modes) and English. Left out on
# purpose: "ki" (also "did": "baat ki") and "ya" (also "yeah"). English "to" is in because
# "I want to" is unfinished too.
FILLERS = set("""
aur toh to matlab lekin magar par kyunki agar yaani jaise phir jo waise basically
like so and but because or um umm uh hmm er
और तो मतलब लेकिन मगर पर क्योंकि अगर यानी जैसे फिर जो वैसे अं उम हम्म
""".split())
_SENTENCE_END = re.compile(r"[?.!।]\s*$")
_WORDS = re.compile(r"[\w'ऀ-ॿ]+")


def transcript_verdict(text: str, probability: float | None) -> str | None:
    """What a final transcript says about an unsure turn (D61).

    "finished": a full sentence, end the turn after the grace period.
    "filler": they trailed off on a filler word, wait the longer mid-thought time.
    None: no opinion, Smart Turn's score and the silence fallback decide as before.
    `probability` is Smart Turn's score for this pause; below MIDTHOUGHT_BELOW it wins.
    """
    text = (text or "").strip()
    words = _WORDS.findall(text.lower())
    if not words:
        return None
    if words[-1] in FILLERS and not text.endswith("?"):
        return "filler"
    if probability is None or probability < midthought_below():
        return None
    if text.endswith(("...", "…")):
        return None
    return "finished" if _SENTENCE_END.search(text) else None


class StrictSmartTurn(LocalSmartTurnAnalyzerV3):
    """Smart Turn v3 with a higher bar for "finished" and a silence fallback that depends on
    the score: 1.2 s when it's unsure, 2.5 s when it's sure they're mid-thought."""

    def __init__(self, on_score: Callable[[float, bool], None] | None = None, **kwargs):
        super().__init__(params=SmartTurnParams(stop_secs=fallback_secs()), **kwargs)
        self._complete_at = complete_at()
        self._midthought_below = midthought_below()
        self._normal_stop_ms = fallback_secs() * 1000
        self._midthought_stop_ms = midthought_secs() * 1000
        self._on_score = on_score
        self.last_probability: float | None = None  # this pause's score, read by TranscriptTurnStop

    def hold(self):
        """Wait the mid-thought time for this pause (the transcript ended on a filler, D61)."""
        self._stop_ms = self._midthought_stop_ms

    def _clear(self, turn_state):
        super()._clear(turn_state)
        self._stop_ms = self._normal_stop_ms  # each turn starts with the normal fallback

    def _predict_endpoint(self, audio_array):
        result = super()._predict_endpoint(audio_array)
        probability = float(result["probability"])
        self.last_probability = probability
        done = probability >= self._complete_at
        result["prediction"] = 1 if done else 0
        # The base class ends the turn once the silence reaches _stop_ms (append_audio), so this
        # sets the fallback for the pause being scored; speech resets it at the next pause.
        midthought = probability < self._midthought_below
        self._stop_ms = self._midthought_stop_ms if midthought else self._normal_stop_ms
        wait = "finished" if done else f"wait, up to {self._stop_ms / 1000:.1f} s of silence"
        logger.info(f"🔚 smart turn {probability:.2f} -> {wait}"
                    f"{' (mid-thought)' if midthought else ''} (finished needs {self._complete_at:.2f})")
        if self._on_score:
            try:
                self._on_score(probability, done)
            except Exception as e:  # logging must never break turn-taking
                logger.warning(f"smart turn score not saved: {e}")
        return result


class TranscriptTurnStop(TurnAnalyzerUserTurnStopStrategy):
    """Smart Turn's stop strategy, plus the final transcript as a second signal (D61).

    Smart Turn still ends a turn at once when it's sure (0.85). When it isn't, a final
    transcript that ends a sentence ends the turn after a short grace, and one that ends on a
    filler makes it wait longer. New speech cancels the grace.
    """

    def __init__(self, *, turn_analyzer: StrictSmartTurn, grace: float | None = None, **kwargs):
        super().__init__(turn_analyzer=turn_analyzer, **kwargs)
        self._grace_secs = grace_secs() if grace is None else grace
        self._grace_task: asyncio.Task | None = None
        self._final_text = ""

    async def process_frame(self, frame):
        if isinstance(frame, VADUserStartedSpeakingFrame):
            await self._cancel_grace()
            self._turn_analyzer.last_probability = None
            self._final_text = ""
        await super().process_frame(frame)
        if isinstance(frame, TranscriptionFrame):
            self._final_text = frame.text
            await self._consider()
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            await self._consider()  # the final may have come in while Smart Turn was scoring

    async def _consider(self):
        if not (self._vad_stopped and not self._vad_user_speaking and not self._turn_complete
                and self._final_text and self._grace_task is None):
            return
        verdict = transcript_verdict(self._final_text, self._turn_analyzer.last_probability)
        if verdict == "filler":
            self._turn_analyzer.hold()
            logger.info(f"🔚 transcript ends on a filler, waiting longer: {self._final_text!r}")
        elif verdict == "finished":
            self._grace_task = self.create_task(self._end_after_grace(self._final_text), "turn_grace")

    async def _end_after_grace(self, text: str):
        await asyncio.sleep(self._grace_secs)
        self._grace_task = None
        if self._vad_user_speaking or self._turn_complete:
            return
        logger.info(f"🔚 turn ended by transcript after {self._grace_secs:.2f} s "
                    f"(Smart Turn {self._turn_analyzer.last_probability:.2f}): {text!r}")
        self._turn_complete = True
        self._transcript_finalized = True
        await self._maybe_report_user_turn_stopped()

    async def _cancel_grace(self):
        if self._grace_task:
            task, self._grace_task = self._grace_task, None
            await self.cancel_task(task)

    async def _reset(self):
        await self._cancel_grace()
        await super()._reset()
