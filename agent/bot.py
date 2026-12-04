"""Live feedback call.  Browser mic -> STT -> LLM (Claude or Gemini; goal prompt + tools) -> TTS -> speaker.

Run:   uv run python agent/bot.py             (CUSTOMER_ID in .env picks who we "call")
Open:  http://localhost:7860  in Chrome, click Connect, talk.

Every call writes calls/<call_id>/:
    transcript.json - conversation + call outcome (input for Phase 3 extraction)
    latency.jsonl   - per-reply voice-to-voice latency with a per-stage breakdown
"""
import asyncio
import json
import os
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call import TOOLS, CallState, NotCallable, load_campaign, load_customer, run_tool, tools_for  # noqa: E402
import guards  # noqa: E402
import language as lang  # noqa: E402
import llm_provider  # noqa: E402
from prompts import (CALL_CONNECTED, EMPTY_TURN_RESUME, IDLE_NUDGE, TIME_UP,  # noqa: E402
                     build_system_prompt, opener)
from services import check_env, make_llm, make_stt, make_tts  # noqa: E402
from system_notes import SystemNoteFilter  # noqa: E402
from goodbye import looks_like_goodbye  # noqa: E402
from interruptions import StopWordsUserTurnStartStrategy  # noqa: E402
from smart_turn import StrictSmartTurn  # noqa: E402

from extraction.ingest import ingest_call  # noqa: E402  (ROOT is on sys.path via call.py)

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.frames.frames import (EndFrame, EndWorkerFrame,  # noqa: E402
                                   Frame, FunctionCallResultProperties, LLMMessagesAppendFrame,
                                   TranscriptionFrame, TTSSpeakFrame)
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
from pipecat.turns.user_stop.turn_analyzer_user_turn_stop_strategy import TurnAnalyzerUserTurnStopStrategy  # noqa: E402
from pipecat.turns.user_turn_strategies import UserTurnStrategies  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)

IDLE_SECS = 10          # silence before we check "are you still there?"
GOODBYE_WAIT_SECS = 3   # after a goodbye spoken without end_call, silence this long hangs up (D35)
SOFT_LIMIT_SECS = 240   # nudge the agent to wrap up
HARD_LIMIT_SECS = 360   # end no matter what
INTERRUPT_MIN_WORDS = 2  # non-backchannel words to cut the agent off; stop words need one (D38, D40, D58)
INTERRUPT_VOICE_SECS = float(os.getenv("INTERRUPT_VOICE_SECS", "0.8"))  # or this long talking over it (D58)

def _daily_params():
    # Imported only when a Daily session starts (Pipecat Cloud's `createDailyRoom`, D45).
    from pipecat.transports.daily.transport import DailyParams
    return DailyParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_filter=RNNoiseFilter())


def _phone_params():
    # Phone calls through agent/phone.py (D52). create_transport adds the provider's serializer
    # (Twilio or Telnyx: 8 kHz mu-law <-> the pipeline's rate) and hangs up on EndFrame.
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
      fast reply doesn't land in a mid-thought pause.
    - A turn with no words at all (noise that slipped through) makes the agent carry on
      where it left off instead of asking them to repeat.
    """
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(
            start=[StopWordsUserTurnStartStrategy(min_words=INTERRUPT_MIN_WORDS, voice_secs=INTERRUPT_VOICE_SECS)],
            stop=[TurnAnalyzerUserTurnStopStrategy(turn_analyzer=StrictSmartTurn(on_score=on_score))]),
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
    state = CallState(customer=customer, campaign_id=cv["campaign_id"], campaign_version=cv["version"],
                      language=lang.start_language(customer))
    stt, tts = make_stt(), make_tts()
    llm = make_llm(build_system_prompt(customer, cv))

    # The context starts with a bracketed system note (Claude and Gemini want a user-role first
    # message); the scripted opener is then appended as the agent's first turn (D18).
    context = LLMContext(messages=[{"role": "user", "content": CALL_CONNECTED}],
                         tools=tool_schemas(cv, state.language))
    def _turn_score(probability: float, finished: bool):  # tuning data for D57
        with open(log.dir / "turns.jsonl", "a") as f:
            f.write(json.dumps({"t": round(time.time() - log.started, 2), "probability": round(probability, 3),
                                "finished": finished}) + "\n")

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
    pipeline = Pipeline([transport.input(), stt, tracker, user_agg, *guard, llm, SystemNoteFilter(), tts,
                         transport.output(), assistant_agg])

    latency = UserBotLatencyObserver()
    worker = PipelineWorker(pipeline,
                            params=PipelineParams(enable_metrics=True, enable_usage_metrics=True),
                            observers=[latency],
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
            # Don't run the LLM again; speak the goodbye, then end once audio has flushed.
            await params.result_callback(result, properties=FunctionCallResultProperties(run_llm=False))
            turn_start.close()  # the goodbye is always spoken in full, then the call ends (D43)
            await params.llm.push_frame(TTSSpeakFrame(state.goodbye))
            await params.llm.push_frame(EndWorkerFrame(reason=state.outcome))
        else:
            await params.result_callback(result)

    for t in TOOLS:
        llm.register_function(t["name"], handle_tool)

    async def hang_up(goodbye: str, outcome: str):
        if state.ended:
            return
        state.ended, state.outcome, state.goodbye = True, outcome, goodbye
        state.ended_by = outcome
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
            await hang_up(lang.NO_RESPONSE_GOODBYE[state.language], "no_response")

    @user_agg.event_handler("on_user_turn_stopped")
    async def _on_user_spoke(_agg, *_args):
        nonlocal idle_count
        idle_count = 0

    async def call_timer():
        await asyncio.sleep(SOFT_LIMIT_SECS)
        await worker.queue_frames([LLMMessagesAppendFrame(
            messages=[{"role": "developer", "content": TIME_UP}], run_llm=False)])
        await asyncio.sleep(HARD_LIMIT_SECS - SOFT_LIMIT_SECS)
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
        await worker.queue_frames([EndFrame()])

    @user_agg.event_handler("on_user_turn_started")
    async def _on_user_started(_agg, *_args):
        if goodbye_wait and not goodbye_wait.done():
            goodbye_wait.cancel()  # they're still talking: carry on with the call
            logger.info("Customer spoke after the goodbye; call continues")

    async def _finish(*_args):
        if timer:
            timer.cancel()
        if goodbye_wait:
            goodbye_wait.cancel()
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
