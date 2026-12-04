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
"""
import os
from collections.abc import Callable

from loguru import logger
from pipecat.audio.turn.smart_turn.base_smart_turn import SmartTurnParams
from pipecat.audio.turn.smart_turn.local_smart_turn_v3 import LocalSmartTurnAnalyzerV3

COMPLETE_AT = 0.85
FALLBACK_SECS = 1.2
MIDTHOUGHT_BELOW = 0.2
MIDTHOUGHT_SECS = 2.5


def complete_at() -> float:
    return float(os.getenv("SMART_TURN_COMPLETE_AT", COMPLETE_AT))


def fallback_secs() -> float:
    return float(os.getenv("SMART_TURN_FALLBACK_SECS", FALLBACK_SECS))


def midthought_below() -> float:
    return float(os.getenv("SMART_TURN_MIDTHOUGHT_BELOW", MIDTHOUGHT_BELOW))


def midthought_secs() -> float:
    return float(os.getenv("SMART_TURN_MIDTHOUGHT_SECS", MIDTHOUGHT_SECS))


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

    def _clear(self, turn_state):
        super()._clear(turn_state)
        self._stop_ms = self._normal_stop_ms  # each turn starts with the normal fallback

    def _predict_endpoint(self, audio_array):
        result = super()._predict_endpoint(audio_array)
        probability = float(result["probability"])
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
