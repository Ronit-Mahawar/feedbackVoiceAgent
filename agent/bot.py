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
from prompts import (CALL_CONNECTED, EMPTY_TURN_RESUME, IDLE_NUDGE, NO_RESPONSE_GOODBYE, TIME_UP,  # noqa: E402
                     build_system_prompt, opener)
from services import check_env, make_llm, make_stt, make_tts  # noqa: E402
from system_notes import SystemNoteFilter  # noqa: E402
from goodbye import looks_like_goodbye  # noqa: E402
from interruptions import StopWordsUserTurnStartStrategy  # noqa: E402

from extraction.ingest import ingest_call  # noqa: E402  (ROOT is on sys.path via call.py)

from pipecat.adapters.llm.schemas.function_schema import FunctionSchema  # noqa: E402
from pipecat.adapters.llm.schemas.tools_schema import ToolsSchema  # noqa: E402
from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.frames.frames import (EndFrame, EndWorkerFrame,  # noqa: E402
                                   FunctionCallResultProperties, LLMMessagesAppendFrame,
                                   TTSSpeakFrame)
from pipecat.observers.user_bot_latency_observer import UserBotLatencyObserver  # noqa: E402
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import (PipelineParams, PipelineWorker,  # noqa: E402
                                     ProcessorUnusablePolicy)
from pipecat.processors.aggregators.llm_context import LLMContext, LLMSpecificMessage  # noqa: E402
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
SOFT_LIMIT_SECS = 240   # nudge the agent to wrap up
HARD_LIMIT_SECS = 360   # end no matter what
INTERRUPT_MIN_WORDS = 3 # non-backchannel words to cut the agent off; stop words need one (D38, D40)

def _daily_params():
    # Imported only when a Daily session starts (Pipecat Cloud's `createDailyRoom`, D45).
    from pipecat.transports.daily.transport import DailyParams
    return DailyParams(audio_in_enabled=True, audio_out_enabled=True, audio_in_filter=RNNoiseFilter())


transport_params = {
    # RNNoise cleans steady background noise before VAD and STT hear it (D38).
    "webrtc": lambda: TransportParams(audio_in_enabled=True, audio_out_enabled=True,
                                      audio_in_filter=RNNoiseFilter()),
    "daily": _daily_params,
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


def user_params() -> LLMUserAggregatorParams:
    """How the agent decides the customer has started and finished a turn (D38).

    - Start: a turn starts on transcribed words, not on raw sound, read from partial
      transcripts while the customer is still talking (D40). While the agent is talking,
      a stop word ("ruko", "wait", "ek minute") cuts it off on its own; otherwise it takes
      INTERRUPT_MIN_WORDS words that aren't backchannels, so "haan", "accha" or a noise
      burst doesn't make it drop its point (agent/interruptions.py). When the agent is
      quiet, one word is enough.
    - Stop: Smart Turn v3 (the default) still decides when they've finished.
    - A turn with no words at all (noise that slipped through) makes the agent carry on
      where it left off instead of asking them to repeat.
    """
    return LLMUserAggregatorParams(
        vad_analyzer=SileroVADAnalyzer(),
        user_turn_strategies=UserTurnStrategies(
            start=[StopWordsUserTurnStartStrategy(min_words=INTERRUPT_MIN_WORDS)]),
        empty_user_turn=EmptyUserTurnConfig(interrupted_prompt=EMPTY_TURN_RESUME),
        user_idle_timeout=IDLE_SECS,
    )


def tool_schemas(cv: dict) -> ToolsSchema:
    return ToolsSchema(standard_tools=[
        FunctionSchema(name=t["name"], description=t["description"],
                       properties=t["properties"], required=t["required"])
        for t in tools_for(cv)
    ])


async def run_bot(transport, customer: dict, handle_sigint: bool, channel: str = "webrtc"):
    log = CallLog()
    cv = load_campaign(customer)  # fixed for the whole call (D37)
    state = CallState(customer=customer, campaign_id=cv["campaign_id"], campaign_version=cv["version"])
    stt, tts = make_stt(), make_tts()
    llm = make_llm(build_system_prompt(customer, cv))

    # The context starts with a bracketed system note (Claude and Gemini want a user-role first
    # message); the scripted opener is then appended as the agent's first turn (D18).
    context = LLMContext(messages=[{"role": "user", "content": CALL_CONNECTED}], tools=tool_schemas(cv))
    turn_params = user_params()
    turn_start = turn_params.user_turn_strategies.start[0]  # .close() makes the goodbye uninterruptible (D43)
    aggregators = LLMContextAggregatorPair(context, user_params=turn_params)
    user_agg = aggregators.user()
    assistant_agg = aggregators.assistant()

    # SystemNoteFilter: strips any "[...]" note the LLM writes before TTS and the context see it (D34).
    pipeline = Pipeline([transport.input(), stt, user_agg, llm, SystemNoteFilter(), tts,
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
        result = run_tool(state, params.function_name, dict(params.arguments))
        logger.info(f"🔧 {params.function_name}({dict(params.arguments)}) -> {result}")
        if params.function_name == "end_call":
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
            await hang_up(NO_RESPONSE_GOODBYE, "no_response")

    @user_agg.event_handler("on_user_turn_stopped")
    async def _on_user_spoke(_agg, *_args):
        nonlocal idle_count
        idle_count = 0

    async def call_timer():
        await asyncio.sleep(SOFT_LIMIT_SECS)
        await worker.queue_frames([LLMMessagesAppendFrame(
            messages=[{"role": "developer", "content": TIME_UP}], run_llm=False)])
        await asyncio.sleep(HARD_LIMIT_SECS - SOFT_LIMIT_SECS)
        await hang_up("I'm so sorry, I have to wrap up now. Thank you so much for your time!", "time_limit")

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
