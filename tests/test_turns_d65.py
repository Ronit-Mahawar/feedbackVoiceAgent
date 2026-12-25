"""D65: the agent stops talking over the customer's pauses (7 Dec 02:56 demo).

1. Talking again after their turn ended, before the reply plays, drops the reply (from VAD).
2. However sure Smart Turn is, a turn needs TURN_MIN_SILENCE_SECS (0.4 s) of silence.
4. An end_call goodbye can be called off by real words for GOODBYE_CONFIRM_SECS; thanks
   and goodbyes said over it don't call it off.
"""
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import (BotStartedSpeakingFrame, InterimTranscriptionFrame,  # noqa: E402
                                   VADUserStartedSpeakingFrame, VADUserStoppedSpeakingFrame)
from pipecat.turns.user_stop import TurnAnalyzerUserTurnStopStrategy  # noqa: E402
from pipecat.utils.asyncio.task_manager import TaskManager  # noqa: E402
from pipecat.utils.base_object import BaseObject  # noqa: E402

import guards  # noqa: E402
import smart_turn  # noqa: E402
from call import CallState  # noqa: E402
from interruptions import StopWordsUserTurnStartStrategy  # noqa: E402

TALKING = BotStartedSpeakingFrame()


def vad_on():
    return VADUserStartedSpeakingFrame(start_secs=0.2)


def vad_off():
    return VADUserStoppedSpeakingFrame(stop_secs=0.2)


def partial(text):
    return InterimTranscriptionFrame(text=text, user_id="u", timestamp="0")


# ---------- 1 and 4: when the customer's talking starts a turn ----------

def starts(steps, *, turn_ended=False, confirming=False, voice_secs=0.3) -> int:
    """steps: frames, or seconds to wait. turn_ended: their last turn ended (a reply is on its way)."""
    started = 0

    async def run():
        nonlocal started
        s = StopWordsUserTurnStartStrategy(min_words=2, voice_secs=voice_secs)
        await BaseObject.setup(s, TaskManager())

        async def fake_start(*_a, **_k):
            nonlocal started
            started += 1
            await s.handle_user_turn_started()

        async def noop(*_a, **_k):
            pass

        s.report_user_turn_started = fake_start
        s.trigger_reset_aggregation = noop
        if turn_ended:
            await s.handle_user_turn_stopped()
        if confirming:
            s.confirm_goodbye()
        for step in steps:
            if isinstance(step, (int, float)):
                await asyncio.sleep(step)
            else:
                await s.process_frame(step)
        await s.cleanup()

    asyncio.run(run())
    return started


def test_talking_again_before_the_reply_plays_drops_it_at_once():
    # 7 Dec: "...badhiya chala tha." 0.45 s pause, "Bijli toh..." and the agent spoke over it
    assert starts([vad_on()], turn_ended=True) == 1


def test_when_the_agent_is_just_waiting_a_sound_alone_starts_nothing():
    assert starts([vad_on()]) == 0  # their first word still starts the turn, as before


def test_once_the_reply_is_playing_the_usual_barge_in_rules_apply():
    assert starts([TALKING, vad_on()], turn_ended=True) == 0
    assert starts([TALKING, vad_on(), 0.4], turn_ended=True) == 1  # the D58 voice timer


def test_thanks_over_a_goodbye_dont_call_it_off():
    for text in ["thank you", "Thank you, bye bye", "शुक्रिया", "थैंक यू बाय", "haan ji thank you"]:
        assert starts([TALKING, partial(text)], confirming=True) == 0, text


def test_real_words_over_a_goodbye_call_it_off():
    # 7 Dec: the goodbye started while the customer went on with this
    assert starts([TALKING, partial("बट काटने")], confirming=True) == 1
    assert starts([TALKING, partial("Ruko")], confirming=True) == 1


def test_during_a_goodbye_only_words_count():
    assert starts([vad_on()], turn_ended=True, confirming=True) == 0  # no instant VAD start
    assert starts([TALKING, vad_on(), 0.4], confirming=True) == 0     # no voice timer


def test_closing_ends_the_goodbye_window():
    s = StopWordsUserTurnStartStrategy(min_words=2)
    s.confirm_goodbye()
    s.close()
    assert s.closing and not s.confirming


# ---------- 2: a minimum silence before the turn ends ----------

def stops(steps, min_silence=0.4) -> list[float]:
    """steps: frames, "report" (a stop decision), or seconds to wait. Returns when turns ended."""
    times: list[float] = []

    class FakeSmartTurn:
        last_probability = None
        params = smart_turn.SmartTurnParams()

        def append_audio(self, *_a): ...
        async def analyze_end_of_turn(self):
            from pipecat.audio.turn.base_turn_analyzer import EndOfTurnState
            return EndOfTurnState.INCOMPLETE, None
        def update_vad_start_secs(self, _s): ...
        def set_sample_rate(self, _r): ...
        def clear(self): ...
        async def cleanup(self): ...

    async def run():
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        s = smart_turn.TranscriptTurnStop(turn_analyzer=FakeSmartTurn(), grace=0.05, min_silence=min_silence)
        await BaseObject.setup(s, TaskManager())

        async def fake_report(*_a, **_k):
            times.append(loop.time() - t0)

        original = TurnAnalyzerUserTurnStopStrategy.__dict__.get("report_user_turn_stopped")
        TurnAnalyzerUserTurnStopStrategy.report_user_turn_stopped = fake_report  # what super() calls
        try:
            for step in steps:
                if step == "report":
                    await s.report_user_turn_stopped()
                elif isinstance(step, (int, float)):
                    await asyncio.sleep(step)
                else:
                    await s.process_frame(step)
            await s.cleanup()
        finally:
            if original is None:
                del TurnAnalyzerUserTurnStopStrategy.report_user_turn_stopped
            else:
                TurnAnalyzerUserTurnStopStrategy.report_user_turn_stopped = original

    asyncio.run(run())
    return times


def test_a_sure_turn_still_waits_for_the_minimum_silence():
    # VAD says stopped after 0.2 s; Smart Turn is sure at once; 0.2 s more is held
    times = stops([vad_on(), vad_off(), "report", 0.1, 0.3])
    assert len(times) == 1 and times[0] >= 0.15


def test_a_breath_shorter_than_the_minimum_keeps_the_turn_open():
    # 7 Dec: 0.35 s breaths between sentences
    assert stops([vad_on(), vad_off(), "report", 0.1, vad_on(), 0.4]) == []


def test_a_turn_already_past_the_minimum_ends_at_once():
    times = stops([vad_on(), vad_off(), 0.25, "report"])
    assert len(times) == 1 and times[0] < 0.3


def test_the_minimum_can_be_turned_off():
    times = stops([vad_on(), vad_off(), "report"], min_silence=0)
    assert len(times) == 1


def test_the_default_floor_is_0_4_s():
    assert smart_turn.MIN_SILENCE_SECS == 0.4
    assert smart_turn.min_silence_secs() == float(os.getenv("TURN_MIN_SILENCE_SECS", "0.4"))


# ---------- 4: after a goodbye is called off, no wrap-up on the next answers ----------

def test_wrap_and_end_guards_wait_after_a_called_off_goodbye():
    state = CallState(customer={"id": "c001"})
    text = "Bijli toh pehle din se hi ganda le raha hai."
    assert guards.check(text, state, answers=guards.WRAP_AT).rule == "wrap"
    state.wrap_not_before = guards.WRAP_AT + 2
    assert guards.check(text, state, answers=guards.WRAP_AT + 1).rule is None
    assert guards.check(text, state, answers=guards.END_AT + 1).rule == "end"


def test_safety_and_done_still_apply_after_a_called_off_goodbye():
    state = CallState(customer={"id": "c001"})
    state.wrap_not_before = 99
    assert guards.check("bas itna hi, thank you", state, answers=1).rule == "done"
