"""Live feedback call.  Browser mic -> STT -> LLM (Claude or Gemini; goal prompt + tools) -> TTS -> speaker.

Run:   uv run python agent/bot.py             (CUSTOMER_ID in .env picks who we "call")
Open:  http://localhost:7860  in Chrome, click Connect, talk.

Every call writes calls/<call_id>/:
    transcript.json - conversation + call outcome (input for Phase 3 extraction)
    latency.jsonl   - per-reply voice-to-voice latency with a per-stage breakdown
    audio.wav       - the call's audio (D63): left = the customer as VAD and STT hear it
                      (after RNNoise), right = the agent. audio.json says where it starts.
                      RECORD_AUDIO=0 in .env turns it off.
"""
import asyncio
import json
import os
import secrets
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call import TOOLS, CallState, NotCallable, load_campaign, load_customer, run_tool, tools_for  # noqa: E402
import campaigns as cmp  # noqa: E402
import guards  # noqa: E402
import language as lang  # noqa: E402
import llm_provider  # noqa: E402
from prompts import (CALL_CONNECTED, EMPTY_TURN_RESUME, IDLE_NUDGE, time_up,  # noqa: E402
                     build_system_prompt, opener)
from services import check_env, make_llm, make_stt, make_tts, warm_up_llm  # noqa: E402
from reply_filters import EmptyReplyGuard, ThinkFilter  # noqa: E402
from system_notes import SystemNoteFilter  # noqa: E402
from goodbye import looks_like_goodbye  # noqa: E402
from interruptions import StopWordsUserTurnStartStrategy  # noqa: E402
from smart_turn import StrictSmartTurn, TranscriptTurnStop  # noqa: E402
from call_events import CallEventRecorder  # noqa: E402

from extraction.ingest import ingest_call  # noqa: E402  (ROOT is on sys.path via call.py)

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.frames.frames import (EndFrame, EndWorkerFrame,  # noqa: E402
                                   Frame, FunctionCallResultProperties, LLMMessagesAppendFrame,
                                   TranscriptionFrame, TTSSpeakFrame)
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import (PipelineParams, PipelineWorker,  # noqa: E402
                                     ProcessorUnusablePolicy)
from pipecat.frames.frames import LLMContextFrame  # noqa: E402
from pipecat.processors.aggregators.llm_context import LLMContext, LLMSpecificMessage  # noqa: E402
from pipecat.utils.types import NOT_GIVEN, is_given  # noqa: E402
from pipecat.processors.aggregators.llm_response_universal import (  # noqa: E402
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.runner.types import RunnerArguments  # noqa: E402
from pipecat.runner.utils import create_transport  # noqa: E402
from pipecat.services.llm_service import FunctionCallParams  # noqa: E402
from pipecat.transports.base_transport import TransportParams  # noqa: E402
from pipecat.turns.empty_user_turn import EmptyUserTurnConfig  # noqa: E402
from pipecat.turns.user_turn_strategies import UserTurnStrategies  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)

IDLE_SECS = 10          # silence before we check "are you still there?"
GOODBYE_WAIT_SECS = 3   # after a goodbye spoken without end_call, silence this long hangs up (D35)
# The call's soft limit (nudge the agent to wrap up) and hard limit (end no matter what) come
# from the campaign's call length (campaigns.LENGTHS, D68): 240/360 s standard, 120/180 s short.
INTERRUPT_MIN_WORDS = 2  # non-backchannel words to cut the agent off; stop words need one (D38, D40, D58)
INTERRUPT_VOICE_SECS = float(os.getenv("INTERRUPT_VOICE_SECS", "0.8"))  # or this long talking over it (D58)
GOODBYE_CONFIRM_SECS = float(os.getenv("GOODBYE_CONFIRM_SECS", "2.0"))  # end_call can be called off this long (D65)
GOODBYE_CALLED_OFF = ("[The customer kept talking while you were saying goodbye, so the call did not end. "
                      "Listen to what they say now and respond to it; don't say goodbye again until they're done.]")
RECORD_AUDIO = os.getenv("RECORD_AUDIO", "1") != "0"  # calls/<id>/audio.wav, to debug what VAD/STT heard (D63)
RECORD_RATE = 16000     # what VAD and STT get; the agent's 24 kHz voice is resampled down to match

def _daily_params():
    # Imported only when a Daily session starts (Pipecat Cloud's `createDailyRoom`, D45).
    from pipecat.transports.daily.transport import DailyParams
    return DailyParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_filter=RNNoiseFilter())


def _phone_params():
    # Phone calls through agent/phone.py (D52, D74). The provider's serializer (Twilio, Telnyx or
    # Plivo: 8 kHz mu-law <-> the pipeline's rate) is added per call and hangs up on EndFrame.
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketParams
    return FastAPIWebsocketParams(audio_in_enabled=True, audio_out_enabled=True,
                                  audio_in_filter=RNNoiseFilter())


transport_params = {
    # RNNoise cleans steady background noise before VAD and STT hear it (D38).
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True,
                                      audio_in_filter=RNNoiseFilter()),
    "daily": _daily_params,
    "twilio": _phone_params,
    "telnyx": _phone_params,
    "plivo": _phone_params,  # D74: agent/phone.py adds the serializer with the business's own login
}


class CallLog:
    """Per-call artifacts on disk. Plain JSON on purpose: easy to inspect and diff."""

    def __init__(self):
        # The random suffix keeps two calls that start in the same second apart: on Pipecat
        # Cloud they run in separate containers and share one database (D47).
        self.call_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        self.dir = ROOT / "calls" / self.call_id
        self.dir.mkdir(parents=True, exist_ok=True)
        self.started = time.time()

    def latency(self, total_secs: float, breakdown=None):
        row = {"t": round(time.time() - self.started, 2), "total_ms": round(total_secs * 1000)}
        if breakdown is not None:
            row["parts_ms"] = {c.label: round(c.duration_secs * 1000) for c in breakdown.contributions}
            row["ttfb_ms"] = {m.processor: round(m.duration_secs * 1000) for m in breakdown.ttfb}
        with open(self.dir / "latency.jsonl", "a") as f:
            f.write(json.dumps(row) + "\n")

    def audio(self, pcm: bytes, sample_rate: int, num_channels: int, starts_at: float):
        """Save the call's audio (D63). `starts_at` is when recording began, as time.time()."""
        if not pcm:
            return
        with wave.open(str(self.dir / "audio.wav"), "wb") as w:
            w.setnchannels(num_channels)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm)
        (self.dir / "audio.json").write_text(json.dumps({
            # Second 0 of audio.wav is this many seconds into the call, the clock that
            # latency.jsonl and turns.jsonl use for "t".
            "starts_at_t": round(starts_at - self.started, 2),
            "sample_rate": sample_rate,
            "channels": ["customer, as VAD and STT hear it (after RNNoise)", "agent"][:num_channels],
            "seconds": round(len(pcm) / (2 * num_channels * sample_rate), 1),
        }, indent=2))
        logger.info(f"🎙  saved call audio ({len(pcm) / (2 * num_channels * sample_rate):.0f} s)")

    def transcript(self, context: LLMContext, state: CallState, channel: str):
        (self.dir / "transcript.json").write_text(json.dumps({
            "call_id": self.call_id,
            "channel": channel,
            "customer_id": state.customer["id"],
            "duration_s": round(time.time() - self.started),
            "state": state.to_dict(),
            # Drop provider-specific entries (Gemini thought signatures): they're opaque bytes
            # for continuing a Gemini session, not conversation, and default=str would
            # otherwise save them as strings the normalizer can't read (guide.md, Bug 8).
            "messages": [m for m in context.get_messages() if not isinstance(m, LLMSpecificMessage)],
        }, indent=2, ensure_ascii=False, default=str))
        logger.info(f"Saved {self.dir}")


def user_params(on_score=None) -> LLMUserAggregatorParams:
    """How the agent decides the customer has started and finished a turn (D38).

    - Start: a turn starts on transcribed words, not on raw sound, read from partial
      transcripts while the customer is still talking (D40). While the agent is talking,
      a stop word ("ruko", "wait", "ek minute") cuts it off on its own; otherwise it takes
      INTERRUPT_MIN_WORDS words that aren't backchannels, or INTERRUPT_VOICE_SECS of
      continuous speech before any words are recognised (D58), so "haan", "accha" or a
      short noise burst doesn't make it drop its point (agent/interruptions.py). When the
      agent is quiet, one word is enough.
    - Stop: Smart Turn v3 decides when they've finished, with a stricter bar than Pipecat's
      default (agent/smart_turn.py, D57): the turn ends at once only when it's at least 85%
      sure, else after 1.2 s of silence (2.5 s when it's sure they're mid-thought, D58), so a
      fast reply doesn't land in a mid-thought pause. When it's unsure, the final transcript
      decides: a full sentence ends the turn after 0.25 s, a trailing filler waits 2.5 s (D61).
    - A turn with no words at all (noise that slipped through) makes the agent carry on
      where it left off instead of asking them to repeat.
    """
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(
            start=[StopWordsUserTurnStartStrategy(min_words=INTERRUPT_MIN_WORDS, voice_secs=INTERRUPT_VOICE_SECS)],
            stop=[TranscriptTurnStop(turn_analyzer=StrictSmartTurn(on_score=on_score))]),
        empty_user_turn=EmptyUserTurnConfig(interrupted_prompt=EMPTY_TURN_RESUME),
        user_idle_timeout=IDLE_SECS,
    )


def tool_schemas(cv: dict, language: str = lang.ENGLISH) -> ToolsSchema:
    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t["name"], description=t["description"],
                       properties=t["properties"], required=t["required"])
        for t in tools_for(cv, language)
    ])


class LanguageTracker(FrameProcessor):
    """Keeps the call's language from the customer's final transcripts (D54). Sits before the
    user aggregator, so a switch is applied before the LLM sees that turn."""

    def __init__(self, state: CallState, on_change):
        super().__init__()
        self._state, self._on_change = state, on_change

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            heard = lang.detect(frame.text)
            if heard and heard != self._state.language:
                logger.info(f"🗣  call language: {self._state.language} -> {heard} ({frame.text!r})")
                self._state.language = heard
                self._on_change(heard)
        await self.push_frame(frame, direction)


def _message_text(m) -> str | None:
    """The text of a plain user message, or None for anything else (notes, tool results...)."""
    if not isinstance(m, dict) or m.get("role") != "user":
        return None
    c = m.get("content")
    if isinstance(c, list):
        c = " ".join(p.get("text", "") for p in c if isinstance(p, dict) and p.get("type") == "text")
    return c if isinstance(c, str) and c.strip() and not c.strip().startswith("[") else None


class GuardProcessor(FrameProcessor):
    """Applies agent/guards.py before the LLM answers a customer turn (D56): adds the guard's
    note to the context and, for "done" and "safety", forces the tool call. Sits between the
    user aggregator and the LLM, so it sees each turn's context exactly once on its way in
    (a speculative context is a throwaway copy, so a note there doesn't stay)."""

    def __init__(self, state: CallState):
        super().__init__()
        self._state = state

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, LLMContextFrame) and direction == FrameDirection.DOWNSTREAM:
            messages = frame.context.get_messages()
            text = _message_text(messages[-1]) if messages else None
            # the customer's real answers so far, this one included; fragments and questions don't count (D58)
            answers = guards.count_answers(_message_text(m) for m in messages if _message_text(m))
            g = guards.check(text, self._state, answers) if text else guards.Guard()
            if g.note:
                frame.context.add_message({"role": "user", "content": g.note})
                if g.force_tool:
                    frame.context.set_tool_choice({"type": "function", "function": {"name": g.force_tool}})
                if not frame.speculation:
                    self._state.guards_used.append(g.rule)
                    logger.info(f"🛡  guard {g.rule}: {text!r}" + (f" -> must call {g.force_tool}" if g.force_tool else ""))
        await self.push_frame(frame, direction)


async def run_bot(transport, customer: dict, handle_sigint: bool, channel: str = "webrtc"):
    log = CallLog()
    cv = load_campaign(customer)  # fixed for the whole call (D37)
    # How the agent comes across, as the campaign set it (D68): voice, its gender's Hindi verb
    # forms, starting language and call length. Versions from before D68 get the old behaviour.
    agent, length = cmp.agent_of(cv), cmp.length_of(cv)
    state = CallState(customer=customer, campaign_id=cv["campaign_id"], campaign_version=cv["version"],
                      language=lang.start_language(customer, cv), gender=agent["gender"],
                      wrap_at=length["wrap_at"], end_at=length["end_at"],
                      must_ask=[t["name"] for t in cmp.must_ask(cv)],
                      context=cmp.call_context(cv))
    stt, tts = make_stt(), make_tts(sarvam_voice=agent["voice"])
    system_prompt = build_system_prompt(customer, cv)
    llm = make_llm(system_prompt)
    warm_tasks: list[asyncio.Task] = []

    # The context starts with a bracketed system note (Claude and Gemini want a user-role first
    # message); the scripted opener is then appended as the agent's first turn (D18).
    context = LLMContext(messages=[{"role": "user", "content": CALL_CONNECTED}],
                         tools=tool_schemas(cv, state.language))
    output = transport.output()
    # Every step of the call, timestamped, in events.jsonl; evals/call_report.py prints it (D66).
    events = CallEventRecorder(log.dir / "events.jsonl", log.started, stt=stt, llm=llm, tts=tts, output=output)

    def _turn_score(probability: float, finished: bool):  # tuning data for D57
        with open(log.dir / "turns.jsonl", "a") as f:
            f.write(json.dumps({"t": round(time.time() - log.started, 2), "probability": round(probability, 3),
                                "finished": finished}) + "\n")
        events.write("score", probability=round(probability, 3), finished=finished)

    turn_params = user_params(on_score=_turn_score)
    turn_start = turn_params.user_turn_strategies.start[0]  # .close() makes the goodbye uninterruptible (D43)
    aggregators = LLMContextAggregatorPair(context, user_params=turn_params)
    user_agg = aggregators.user()
    assistant_agg = aggregators.assistant()

    # SystemNoteFilter: strips any "[...]" note the LLM writes before TTS and the context see it (D34).
    # LanguageTracker: the goodbye's tool text follows the language the customer speaks (D54).
    tracker = LanguageTracker(state, lambda language: context.set_tools(tool_schemas(cv, language)))
    # GuardProcessor: rules the fast live LLMs (Sarvam, Qwen on Groq) don't keep by themselves (D56, D59).
    guard = [GuardProcessor(state)] if llm_provider.live_needs_guards() else []
    # ThinkFilter: never speak Qwen's thinking text. EmptyReplyGuard: a reply with no text gets a
    # short "could you say that again?" instead of silence (D61).
    # Recorder: after the output, so it gets the customer's audio (already through RNNoise, as
    # VAD and STT got it) and the agent's audio as it was played, lined up in time (D63).
    recorder = (AudioBufferProcessor(sample_rate=RECORD_RATE, num_channels=2, auto_start_recording=True)
                if RECORD_AUDIO else None)
    pipeline = Pipeline([transport.input(), stt, tracker, user_agg, *guard, llm, ThinkFilter(), SystemNoteFilter(),
                         EmptyReplyGuard(state, context), tts, output,
                         *([recorder] if recorder else []), assistant_agg])

    if recorder:
        record_started = {"at": time.time()}

        @recorder.event_handler("on_recording_started")
        async def _on_recording_started(_rec):
            record_started["at"] = time.time()

        @recorder.event_handler("on_audio_data")
        async def _on_audio(_rec, audio, sample_rate, num_channels):
            # buffer_size=0: called once, when the call ends (EndFrame or CancelFrame)
            try:
                log.audio(audio, sample_rate, num_channels, record_started["at"])
            except Exception as e:  # noqa: BLE001  a failed save must never break the call
                logger.warning(f"🎙  couldn't save call audio: {e}")

    latency = UserBotLatencyObserver()
    worker = PipelineWorker(pipeline,
                            params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
                            observers=[latency, events],
                            # Default is CONTINUE: a dead STT/TTS leaves the customer talking to
                            # silence. On a real call it's better to hang up and retry later (Bug 5).
                            processor_unusable_policy=ProcessorUnusablePolicy.END)

    # ---------- tools ----------
    async def handle_tool(params: FunctionCallParams):
        if is_given(context.tool_choice):
            context.set_tool_choice(NOT_GIVEN)  # a forced call is for one reply only (D56)
        result = run_tool(state, params.function_name, dict(params.arguments))
        logger.info(f"🔧 {params.function_name}({dict(params.arguments)}) -> {result}")
        if params.function_name == "end_call":
            if state.language == lang.HINGLISH and lang.detect(state.goodbye) == lang.ENGLISH:
                logger.warning(f"English goodbye in a Hinglish call (D54): {state.goodbye!r}")
            # Don't run the LLM again; speak the goodbye. For GOODBYE_CONFIRM_SECS the customer can
            # still call it off by talking on (D65); then it's spoken in full and the call ends.
            await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=False))
            turn_start.confirm_goodbye()
            await params.llm.push_frame(TTSSpeakFrame(state.goodbye))
            hang_up_pending["task"] = asyncio.create_task(_end_after_goodbye(state.outcome))
        else:
            await params.result_callback(result)

    hang_up_pending: dict[str, asyncio.Task | None] = {"task": None}

    async def _end_after_goodbye(reason: str):
        await asyncio.sleep(GOODBYE_CONFIRM_SECS)
        hang_up_pending["task"] = None
        turn_start.close()  # from here the goodbye is always spoken in full, then the call ends (D43)
        # Queued behind the goodbye's audio, so the worker ends once it has played.
        await worker.queue_frames([EndWorkerFrame(reason=reason)])

    async def _call_off_goodbye():
        """They kept talking over an end_call goodbye (D65): the call goes on."""
        task, hang_up_pending["task"] = hang_up_pending["task"], None
        task.cancel()
        turn_start.confirm_goodbye(False)
        logger.info(f"👋 customer talked over the goodbye; call continues: {state.goodbye!r}")
        state.ended, state.outcome, state.goodbye, state.ended_by = False, None, None, None
        state.goodbyes_called_off += 1
        events.write("note", text="customer talked over the goodbye: hang-up called off (D65)")
        # Hear them out: no wrap or end guard on this answer or the next (guards.check).
        answers = guards.count_answers(_message_text(m) for m in context.get_messages() if _message_text(m))
        state.wrap_not_before = answers + 2
        context.add_message({"role": "developer", "content": GOODBYE_CALLED_OFF})

    for t in TOOLS:
        llm.register_function(t["name"], handle_tool)

    async def hang_up(goodbye: str, outcome: str):
        if state.ended:
            return
        state.ended, state.outcome, state.goodbye = True, outcome, goodbye
        state.ended_by = outcome
        events.write("note", text=f"hanging up: {outcome}")
        turn_start.close()  # D43
        await worker.queue_frames([TTSSpeakFrame(goodbye), EndFrame()])

    # ---------- silence + call length ----------
    idle_count = 0

    @user_agg.event_handler("on_user_turn_idle")
    async def _on_idle(_agg):
        nonlocal idle_count
        idle_count += 1
        if idle_count == 1:
            await worker.queue_frames([LLMMessagesAppendFrame(
                messages=[{"role": "developer", "content": IDLE_NUDGE}], run_llm=True)])
        else:
            await hang_up(lang.no_response_goodbye(state.language, state.gender), "no_response")

    @user_agg.event_handler("on_user_turn_stopped")
    async def _on_user_spoke(_agg, *args):
        nonlocal idle_count
        idle_count = 0
        strategy, message = (list(args) + [None, None])[:2]
        events.write("turn_stop", by=type(strategy).__name__ if strategy else None,
                     text=getattr(message, "content", None))

    async def call_timer():
        await asyncio.sleep(length["soft_secs"])
        await worker.queue_frames([LLMMessagesAppendFrame(
            messages=[{"role": "developer", "content": time_up(cv)}], run_llm=False)])
        await asyncio.sleep(length["hard_secs"] - length["soft_secs"])
        await hang_up(lang.TIME_LIMIT_GOODBYE[state.language], "time_limit")

    timer: asyncio.Task | None = None

    # ---------- latency logging ----------
    pending = {}

    @latency.event_handler("on_latency_measured")
    async def _on_latency(_obs, secs):
        pending["total"] = secs
        logger.info(f"⏱  voice-to-voice latency: {secs * 1000:.0f} ms")

    @latency.event_handler("on_latency_breakdown")
    async def _on_breakdown(_obs, breakdown):
        if breakdown.measured_from == "user_silence" and "total" in pending:
            log.latency(pending.pop("total"), breakdown)

    # ---------- lifecycle ----------
    @transport.event_handler("on_client_connected")
    async def _on_connected(_transport, _client):
        nonlocal timer
        logger.info(f"Call {log.call_id} -> {customer['name']} ({customer['id']})")
        # Scripted opener: spoken instantly (no LLM round-trip) and appended to the
        # context as the agent's first turn, so the disclosure is guaranteed.
        await worker.queue_frames([TTSSpeakFrame(opener(customer, cv))])
        timer = asyncio.create_task(call_timer())
        warm_tasks.append(asyncio.create_task(warm_up_llm(llm, system_prompt)))  # while the opener plays (D61)

    # ---------- goodbye without end_call (D35) ----------
    goodbye_wait: asyncio.Task | None = None

    @assistant_agg.event_handler("on_assistant_turn_stopped")
    async def _on_agent_turn(_agg, message):
        nonlocal goodbye_wait
        text = message.content or ""
        if state.ended or message.interrupted or not looks_like_goodbye(text):
            return
        logger.warning(f"Goodbye spoken without end_call; hanging up after {GOODBYE_WAIT_SECS}s of silence: {text!r}")
        goodbye_wait = asyncio.create_task(_hang_up_if_silent(text))

    async def _hang_up_if_silent(text: str):
        await asyncio.sleep(GOODBYE_WAIT_SECS)
        if state.ended:
            return
        # The goodbye was already spoken, so end without saying anything more.
        state.ended, state.outcome, state.goodbye = True, "completed", text
        state.ended_by = "goodbye_detector"
        events.write("note", text="goodbye spoken without end_call: hanging up (D35)")
        await worker.queue_frames([EndFrame()])

    @user_agg.event_handler("on_user_turn_started")
    async def _on_user_started(_agg, *args):
        events.write("turn_start", by=type(args[0]).__name__ if args else None)
        if hang_up_pending["task"] and not hang_up_pending["task"].done():
            await _call_off_goodbye()
        if goodbye_wait and not goodbye_wait.done():
            goodbye_wait.cancel()  # they're still talking: carry on with the call
            logger.info("Customer spoke after the goodbye; call continues")

    async def _finish(*_args):
        if timer:
            timer.cancel()
        if goodbye_wait:
            goodbye_wait.cancel()
        if hang_up_pending["task"]:
            hang_up_pending["task"].cancel()  # they hung up during the goodbye
        if not log.dir.joinpath("transcript.json").exists():
            log.transcript(context, state, channel)
            ingest_tasks.append(asyncio.create_task(_ingest(log.dir)))

    # Post-call extraction must finish before run_bot returns: on Pipecat Cloud the session
    # (and its container) can be torn down as soon as bot() returns (D45).
    ingest_tasks: list[asyncio.Task] = []

    async def _ingest(call_dir: Path):
        # Off the event loop: extraction is a ~10 s blocking API call.
        try:
            result = await asyncio.to_thread(ingest_call, call_dir)
            logger.info(f"📊 extraction: {result}")
        except Exception as e:  # never crash the server over post-call work
            logger.error(f"Ingest failed for {call_dir.name}: {e} (retry: python -m extraction.ingest)")

    @transport.event_handler("on_client_disconnected")
    async def _on_disconnected(_transport, _client):
        if not state.ended:
            state.outcome = state.outcome or "customer_hung_up"
        await _finish()
        await worker.cancel()

    @worker.event_handler("on_pipeline_finished")
    async def _on_finished(_worker, *_args):
        if not state.ended and not state.outcome:
            state.outcome = "technical_failure"  # ended by ProcessorUnusablePolicy.END
        await _finish()

    runner = WorkerRunner(handle_sigint=handle_sigint)
    await runner.add_workers(worker)
    await runner.run()
    if ingest_tasks:
        await asyncio.gather(*ingest_tasks, return_exceptions=True)


def pick_customer(runner_args: RunnerArguments) -> dict:
    body = getattr(runner_args, "body", None) or {}
    cid = body.get("customer_id") if isinstance(body, dict) else None
    return load_customer(cid or os.getenv("CUSTOMER_ID", "c001"))


async def bot(runner_args: RunnerArguments):
    """Entry point the Pipecat dev runner calls for each new connection."""
    customer = pick_customer(runner_args)  # raises NotCallable before any audio flows
    transport = await create_transport(runner_args, transport_params)
    await run_bot(transport, customer, runner_args.handle_sigint)


if __name__ == "__main__":
    if missing := check_env():
        sys.exit("Cannot start - set these in .env first:\n  " + "\n  ".join(missing))
    try:
        load_customer(os.getenv("CUSTOMER_ID", "c001"))
    except NotCallable as e:
        sys.exit(f"Cannot start - {e}")

    from pipecat.runner.run import main

    main()
