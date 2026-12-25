"""Barge-in from partial transcripts, with stop words and backchannels (decision.md D40).

The texts below are the shapes Sarvam's realtime endpoint really sent in a probe on
2026-12-03: Devanagari partials while the speaker was talking, a romanized final after.
"""
import asyncio
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import (BotStartedSpeakingFrame, BotStoppedSpeakingFrame,  # noqa: E402
                                   InterimTranscriptionFrame, TranscriptionFrame)

from interruptions import (StopWordsUserTurnStartStrategy, content_words, has_stop,  # noqa: E402
                           words_of)


def _starts(frames, min_words=3) -> int:
    s = StopWordsUserTurnStartStrategy(min_words=min_words)
    started = 0

    async def fake_start(*_a, **_k):
        nonlocal started
        started += 1

    async def noop(*_a, **_k):
        pass

    s.report_user_turn_started = fake_start
    s.trigger_reset_aggregation = noop

    async def run():
        for f in frames:
            await s.process_frame(f)

    asyncio.run(run())
    return started


def _agent_bot():
    """agent/bot.py by path: a plain `import bot` may find the Pipecat Cloud entry point instead."""
    mod = sys.modules.get("bot")
    if mod is not None and hasattr(mod, "user_params"):
        return mod
    import importlib.util
    env = dict(os.environ)
    spec = importlib.util.spec_from_file_location("agent_bot_d58", ROOT / "agent" / "bot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    os.environ.clear()
    os.environ.update(env)  # bot.py loads .env
    return mod


def partial(text):
    return InterimTranscriptionFrame(text=text, user_id="u", timestamp="0")


def final(text):
    return TranscriptionFrame(text=text, user_id="u", timestamp="0")


TALKING = BotStartedSpeakingFrame()


@pytest.mark.parametrize("text", ["रुको", "रुक", "Ruko", "wait,", "वेट", "स्टॉप", "Stop.",
                                  "एक मिनट", "ek minute", "nahi nahi", "नहीं नहीं", "hello?"])
def test_a_stop_word_alone_cuts_the_agent_off(text):
    assert _starts([TALKING, partial(text)]) == 1


@pytest.mark.parametrize("text", ["Kya?", "क्या", "Kaun?", "कौन", "kaise?", "कहाँ", "क्यों",
                                  "What?", "huh?", "accha kya?", "हाँ कौन"])
def test_a_short_question_cuts_the_agent_off(text):
    # D64: in the 7 Dec demo a lone "Kya?" over the agent was thrown away
    assert _starts([TALKING, partial(text)]) == 1


@pytest.mark.parametrize("text", ["haan", "accha ji", "ठीक है", "Ya."])
def test_backchannels_still_dont_interrupt_after_d64(text):
    assert _starts([TALKING, partial(text), final(text)]) == 0


def test_the_first_partial_with_a_stop_word_is_enough():
    # Probe: "रुक" arrived 1.1 s into a 3 s "Ruko ruko, ek minute, meri baat suniye."
    assert _starts([TALKING, partial("रुक")]) == 1


@pytest.mark.parametrize("text", ["हाँ हाँ अच्छा ठीक है", "Haan haan, achha theek hai.", "हाँ",
                                  "mm-hmm", "uh-huh okay yeah", "ओके ओके", "accha ji"])
def test_backchannels_never_interrupt_however_many(text):
    assert _starts([TALKING, partial(text), final(text)]) == 0


def test_a_real_sentence_interrupts_from_its_partial():
    # Three non-backchannel words, still mid-sentence.
    assert _starts([TALKING, partial("लहंगा बहुत टाइट")]) == 1


def test_two_content_words_are_not_enough():
    assert _starts([TALKING, partial("लहंगा बहुत")]) == 0


def test_the_bot_needs_two_content_words_now():
    # D58: 3 words took 0.7-1.7 s to come through in the 4 Dec demos
    bot = _agent_bot()
    assert bot.INTERRUPT_MIN_WORDS == 2
    assert _starts([TALKING, partial("आपको किसने")], min_words=bot.INTERRUPT_MIN_WORDS) == 1
    assert _starts([TALKING, partial("haan accha लहंगा")], min_words=bot.INTERRUPT_MIN_WORDS) == 0


def test_backchannels_dont_pad_the_count():
    assert _starts([TALKING, partial("haan accha lehenga tight")]) == 0  # 2 content words


def test_one_word_starts_a_turn_when_the_agent_is_quiet():
    assert _starts([TALKING, BotStoppedSpeakingFrame(), partial("हाँ")]) == 1


def test_word_helpers():
    assert words_of("Wait, wait! Mm-hmm। ठीक है.") == ["wait", "wait", "mmhmm", "ठीक", "है"]
    assert has_stop(words_of("एक मिनट मेरी बात")) and not has_stop(words_of("एक बात"))
    assert content_words(["haan", "lehenga", "हाँ", "टाइट"]) == ["lehenga", "टाइट"]


def test_sarvam_uses_the_realtime_endpoint_with_partials(monkeypatch):
    monkeypatch.setenv("STT_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "test")
    monkeypatch.delenv("SARVAM_STT_ENDPOINT", raising=False)
    from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
    from pipecat.transcriptions.language import Language
    from services import make_stt
    from sarvam_stt import PrerollSarvamRealtimeSTTService
    stt = make_stt()
    assert isinstance(stt, PrerollSarvamRealtimeSTTService)  # D41: keeps pre-speech audio
    assert isinstance(stt, SarvamRealtimeSTTService)
    assert stt._endpointing == "manual"  # our VAD + Smart Turn still end the turn
    assert stt._preroll_s == 1.0
    assert stt._settings.model == "saaras:v4"
    assert stt._settings.mode == "translit"
    assert stt._settings.language in (Language.HI_IN, "hi-IN")


def test_legacy_endpoint_is_still_selectable(monkeypatch):
    monkeypatch.setenv("STT_PROVIDER", "sarvam")
    monkeypatch.setenv("SARVAM_API_KEY", "test")
    monkeypatch.setenv("SARVAM_STT_ENDPOINT", "legacy")
    from pipecat.services.sarvam.stt import SarvamRealtimeSTTService, SarvamSTTService
    from services import make_stt
    stt = make_stt()
    assert isinstance(stt, SarvamSTTService) and not isinstance(stt, SarvamRealtimeSTTService)


def test_bot_uses_the_stop_word_strategy():
    [s] = _agent_bot().user_params().user_turn_strategies.start
    assert isinstance(s, StopWordsUserTurnStartStrategy)


def _starts_closing(frames) -> int:
    """Like _starts, but the agent is saying goodbye (decision.md D43)."""
    s = StopWordsUserTurnStartStrategy(min_words=3)
    s.close()
    started = 0

    async def fake_start(*_a, **_k):
        nonlocal started
        started += 1

    async def noop(*_a, **_k):
        pass

    s.report_user_turn_started = fake_start
    s.trigger_reset_aggregation = noop

    async def run():
        for f in frames:
            await s.process_frame(f)

    asyncio.run(run())
    return started


@pytest.mark.parametrize("text", ["रुको", "wait", "ek minute", "lehenga bahut tight tha yaar"])
def test_nothing_interrupts_the_goodbye(text):
    assert _starts_closing([TALKING, partial(text), final(text)]) == 0


def test_nothing_starts_a_turn_after_the_goodbye_either():
    assert _starts_closing([TALKING, BotStoppedSpeakingFrame(), final("haan bye")]) == 0


def test_bot_closes_turn_starts_on_every_hang_up_path():
    src = (ROOT / "agent" / "bot.py").read_text()
    # end_call (the LLM's goodbye) and hang_up (no response / time limit) both close it.
    assert src.count("turn_start.close()") == 2


# ---- D58: talking over the agent for voice_secs interrupts before any words come through ----

def _voice_starts(steps, voice_secs=0.3, closing=False) -> int:
    """steps: frames, or a number of seconds to wait."""
    from pipecat.utils.asyncio.task_manager import TaskManager
    started = 0

    async def run():
        nonlocal started
        s = StopWordsUserTurnStartStrategy(min_words=2, voice_secs=voice_secs)
        from pipecat.utils.base_object import BaseObject
        await BaseObject.setup(s, TaskManager())
        if closing:
            s.close()

        async def fake_start(*_a, **_k):
            nonlocal started
            started += 1
            await s.handle_user_turn_started()

        async def noop(*_a, **_k):
            pass

        s.report_user_turn_started = fake_start
        s.trigger_reset_aggregation = noop
        for step in steps:
            if isinstance(step, (int, float)):
                await asyncio.sleep(step)
            else:
                await s.process_frame(step)
        await s.cleanup()

    asyncio.run(run())
    return started


def vad_on():
    from pipecat.frames.frames import VADUserStartedSpeakingFrame
    return VADUserStartedSpeakingFrame(start_secs=0.1)


def vad_off():
    from pipecat.frames.frames import VADUserStoppedSpeakingFrame
    return VADUserStoppedSpeakingFrame(stop_secs=0.2)


def test_talking_over_the_agent_interrupts_without_words():
    assert _voice_starts([TALKING, vad_on(), 0.35]) == 1


def test_a_short_sound_does_not():
    assert _voice_starts([TALKING, vad_on(), 0.1, vad_off(), 0.35]) == 0


def test_voice_timer_only_while_the_agent_talks():
    # agent quiet: words start the turn as before, the timer stays off
    assert _voice_starts([TALKING, BotStoppedSpeakingFrame(), vad_on(), 0.35]) == 0


def test_agent_stopping_on_its_own_cancels_the_timer():
    assert _voice_starts([TALKING, vad_on(), 0.05, BotStoppedSpeakingFrame(), 0.35]) == 0


def test_voice_never_interrupts_the_goodbye():
    assert _voice_starts([TALKING, vad_on(), 0.35], closing=True) == 0


def test_words_first_then_no_second_start_from_the_timer():
    assert _voice_starts([TALKING, vad_on(), partial("आपको किसने"), 0.35]) == 1


def test_bot_turns_on_the_voice_timer():
    bot = _agent_bot()
    [s] = bot.user_params().user_turn_strategies.start
    assert s._voice_secs == bot.INTERRUPT_VOICE_SECS == 0.8
