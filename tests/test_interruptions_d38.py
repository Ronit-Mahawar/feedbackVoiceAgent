"""Interruption handling (decision.md D38): backchannels and noise must not derail the agent."""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter  # noqa: E402
from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,  # noqa: E402
                                   TranscriptionFrame)
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy  # noqa: E402

# bot.py runs load_dotenv(override=True) on import; keep it from clobbering env other tests set.
_env = dict(os.environ)
import bot  # noqa: E402
os.environ.clear()
os.environ.update(_env)
from prompts import EMPTY_TURN_RESUME  # noqa: E402
from system_notes import strip_system_notes  # noqa: E402


def _starts(strategy, frames) -> int:
    """Feed frames to a start strategy; return how many times it started a user turn."""
    started = 0

    async def fake_start(*_a, **_k):
        nonlocal started
        started += 1

    async def noop(*_a, **_k):
        pass

    strategy.report_user_turn_started = fake_start
    strategy.trigger_reset_aggregation = noop

    async def run():
        for f in frames:
            await strategy.process_frame(f)

    asyncio.run(run())
    return started


def _said(text):
    return TranscriptionFrame(text=text, user_id="u", timestamp="0")


def _strategy():
    params = bot.user_params()
    [s] = params.user_turn_strategies.start
    assert isinstance(s, MinWordsUserTurnStartStrategy)
    return s


def test_turn_starts_on_words_not_raw_sound():
    assert len(bot.user_params().user_turn_strategies.start) == 1  # no VAD-only start strategy


def test_backchannel_does_not_interrupt_the_agent():
    for word in ["yeah", "okay", "hmm", "accha", "haan ji"]:
        assert _starts(_strategy(), [BotStartedSpeakingFrame(), _said(word)]) == 0, word


def test_real_sentence_still_interrupts():
    assert _starts(_strategy(), [BotStartedSpeakingFrame(), _said("wait, that's not right")]) == 1


def test_one_word_answer_counts_when_agent_is_quiet():
    frames = [BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), _said("yes")]
    assert _starts(_strategy(), frames) == 1


def test_noise_only_interruption_resumes_instead_of_asking_to_repeat():
    cfg = bot.user_params().empty_user_turn
    assert cfg.interrupted_prompt == EMPTY_TURN_RESUME
    assert cfg.idle_prompt is None  # noise while waiting gets no answer
    assert "repeat" in EMPTY_TURN_RESUME and "Don't ask them to repeat" in EMPTY_TURN_RESUME


def test_resume_note_is_never_spoken():
    assert strip_system_notes(EMPTY_TURN_RESUME) == ""


def test_webrtc_input_is_noise_filtered():
    params = bot.transport_params["webrtc"]()
    assert isinstance(params.audio_in_filter, RNNoiseFilter)
