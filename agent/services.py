"""Provider factories. Which STT/TTS runs is picked by env vars, so Phase 0 results
(or a provider outage) never require code changes - see decision.md D14.

    STT_PROVIDER = deepgram | sarvam | cartesia   (default deepgram; cartesia: D60)
    TTS_PROVIDER = cartesia | elevenlabs | sarvam  (default cartesia)
    LLM_PROVIDER = anthropic | gemini          (default anthropic, see llm_provider.py)
    LIVE_LLM_PROVIDER = anthropic | gemini | sarvam | groq   (the live agent; default LLM_PROVIDER, D56, D59)
"""
import os
import sys
from pathlib import Path

from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import llm_provider  # noqa: E402


def _need(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise RuntimeError(f"Missing env var {name} (see .env.example)")
    return val


REQUIRED = {
    ("STT_PROVIDER", "deepgram"): ["DEEPGRAM_API_KEY"],
    ("STT_PROVIDER", "sarvam"): ["SARVAM_API_KEY"],
    ("STT_PROVIDER", "cartesia"): ["CARTESIA_API_KEY"],
    ("TTS_PROVIDER", "cartesia"): ["CARTESIA_API_KEY", "CARTESIA_VOICE_ID"],
    ("TTS_PROVIDER", "elevenlabs"): ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"],
    ("TTS_PROVIDER", "sarvam"): ["SARVAM_API_KEY"],
}
DEFAULTS = {"STT_PROVIDER": "deepgram", "TTS_PROVIDER": "cartesia"}


def check_env() -> list[str]:
    """Return missing env vars for the selected providers.

    Called at server startup. Without it, a missing key only explodes inside the
    per-call background task *after* WebRTC connects - the browser UI shows
    "Agent: CONNECTED" while the caller talks to silence (guide.md, Bug 4).
    """
    try:
        missing = [] if llm_provider.api_key() else [llm_provider.api_key_var()]
        live_key = llm_provider.live_api_key_var()
        if not os.getenv(live_key) and live_key not in missing:
            missing.append(live_key)
    except RuntimeError as e:  # unknown LLM_PROVIDER / LIVE_LLM_PROVIDER
        missing = [str(e)]
    for var, default in DEFAULTS.items():
        choice = os.getenv(var, default)
        if (var, choice) not in REQUIRED:
            missing.append(f"{var}={choice} (unknown provider)")
            continue
        missing += [k for k in REQUIRED[(var, choice)] if not os.getenv(k) and k not in missing]
    return missing


def make_stt():
    provider = os.getenv("STT_PROVIDER", "deepgram")
    logger.info(f"STT provider: {provider}")
    if provider == "deepgram":
        from pipecat.services.deepgram.stt import DeepgramSTTService

        return DeepgramSTTService(
            api_key=_need("DEEPGRAM_API_KEY"),
            settings=DeepgramSTTService.Settings(
                model=os.getenv("DEEPGRAM_MODEL", "nova-3"),
                language="multi",          # code-switching: Hindi + English in one utterance
                language_hint=["hi", "en"],
                punctuate=True,
                endpointing=100,           # Deepgram's recommendation for code-switching
            ),
        )
    if provider == "sarvam" and os.getenv("SARVAM_STT_ENDPOINT", "realtime") == "realtime":
        from pipecat.services.sarvam.stt import SarvamRealtimeSTTService
        from pipecat.transcriptions.language import Language

        from sarvam_stt import PrerollSarvamRealtimeSTTService

        # The realtime endpoint sends partial transcripts while the customer is still
        # talking, so a barge-in is noticed mid-sentence instead of after it (D40).
        # Manual endpointing: our Silero VAD + Smart Turn still decide when a turn ends,
        # and the last second of audio before the VAD fires is sent too, or the first
        # word of every phrase is lost (D41, agent/sarvam_stt.py).
        # Partials arrive in Devanagari even in translit mode; only finals are romanized,
        # so the interruption word lists cover both scripts (agent/interruptions.py).
        return PrerollSarvamRealtimeSTTService(
            api_key=_need("SARVAM_API_KEY"),
            settings=SarvamRealtimeSTTService.Settings(
                model=os.getenv("SARVAM_STT_REALTIME_MODEL", "saaras:v4"),
                mode=os.getenv("SARVAM_STT_MODE", "translit"),
                # hi-IN, not auto: auto-detect garbled Hindi partials ("However, the
                # lehenga"), while hi-IN still transcribed English sentences correctly.
                language=Language.HI_IN,
                stream_type="fast",
            ),
        )
    if provider == "sarvam":
        from pipecat.services.sarvam.stt import SarvamSTTService

        # Legacy endpoint (SARVAM_STT_ENDPOINT=legacy): final transcripts only, after the
        # customer stops speaking, so barge-in waits for the whole sentence.
        return SarvamSTTService(
            api_key=_need("SARVAM_API_KEY"),
            settings=SarvamSTTService.Settings(model=os.getenv("SARVAM_STT_MODEL", "saaras:v3")),
            # translit = everything romanized, matching how the LLM is told to write (D15)
            mode=os.getenv("SARVAM_STT_MODE", "translit"),
        )
    if provider == "cartesia":
        from pipecat.services.cartesia.stt import CartesiaSTTService

        # Cartesia Ink (D60, on trial). One language per connection, so Hindi: Whisper-based
        # ink-whisper copes with English inside Hindi sentences; Hindi comes back in
        # Devanagari (the interruption word lists cover it). Ends a transcript on our VAD's stop.
        return CartesiaSTTService(
            api_key=_need("CARTESIA_API_KEY"),
            settings=CartesiaSTTService.Settings(
                model=os.getenv("CARTESIA_STT_MODEL", "ink-whisper"),
                language=os.getenv("CARTESIA_STT_LANGUAGE", "hi"),
            ),
        )
    raise RuntimeError(f"Unknown STT_PROVIDER={provider}")


def make_tts():
    provider = os.getenv("TTS_PROVIDER", "cartesia")
    logger.info(f"TTS provider: {provider}")
    if provider == "cartesia":
        from pipecat.services.cartesia.tts import CartesiaTTSService

        return CartesiaTTSService(
            api_key=_need("CARTESIA_API_KEY"),
            settings=CartesiaTTSService.Settings(
                model=os.getenv("CARTESIA_MODEL", "sonic-3.6"),
                voice=_need("CARTESIA_VOICE_ID"),
                language=os.getenv("TTS_LANGUAGE", "hi"),
            ),
        )
    if provider == "elevenlabs":
        from pipecat.services.elevenlabs.tts import ElevenLabsTTSService

        return ElevenLabsTTSService(
            api_key=_need("ELEVENLABS_API_KEY"),
            settings=ElevenLabsTTSService.Settings(
                model=os.getenv("ELEVENLABS_MODEL", "eleven_flash_v2_5"),
                voice=_need("ELEVENLABS_VOICE_ID"),
            ),
        )
    if provider == "sarvam":
        from pipecat.services.sarvam.tts import SarvamTTSService

        settings = SarvamTTSService.Settings(
            model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v3"), language="hi-IN")
        if os.getenv("SARVAM_SPEAKER"):
            settings.voice = os.getenv("SARVAM_SPEAKER")
        return SarvamTTSService(api_key=_need("SARVAM_API_KEY"), settings=settings)
    raise RuntimeError(f"Unknown TTS_PROVIDER={provider}")


def make_llm(system_prompt: str):
    provider = llm_provider.live_provider()
    model = llm_provider.model("live")
    logger.info(f"LLM provider: {provider} ({model})")
    if provider == "sarvam":
        from pipecat.services.sarvam.llm import SarvamLLMService

        # sarvam-105b-conversations doesn't reason, so its first token comes in ~0.25 s (D55).
        # It breaks call rules more often; agent/guards.py enforces those in code (D56).
        return SarvamLLMService(
            api_key=_need("SARVAM_API_KEY"),
            settings=SarvamLLMService.Settings(model=model, system_instruction=system_prompt, max_tokens=512),
        )
    if provider == "groq":
        from pipecat.services.groq.llm import GroqLLMService

        # Qwen on Groq (D59). Reasoning off: the fastest first token (~0.4 s, D55), and it keeps
        # Qwen's <think> text out of what the agent says. Guards as for Sarvam (D56).
        return GroqLLMService(
            api_key=_need("GROQ_API_KEY"),
            settings=GroqLLMService.Settings(model=model, system_instruction=system_prompt,
                                             max_completion_tokens=512, reasoning_effort="none"),
        )
    if provider == "gemini":
        from pipecat.services.google.llm import GoogleLLMService

        # No explicit thinking config: Pipecat then sends the lowest level Google documents
        # for the model ("minimal" for 3.5 Flash-Lite), the fastest first token (D32).
        return GoogleLLMService(
            api_key=_need("GEMINI_API_KEY"),
            settings=GoogleLLMService.Settings(model=model, system_instruction=system_prompt),
        )

    from pipecat.services.anthropic.llm import AnthropicLLMService

    return AnthropicLLMService(
        api_key=_need("ANTHROPIC_API_KEY"),
        settings=AnthropicLLMService.Settings(
            model=model,
            system_instruction=system_prompt,
            # Low effort = fastest first token. Not "thinking disabled": with thinking off,
            # Haiku 5.5 tends to *say* its tool decisions out loud (D3, D16).
            effort="low",
            max_tokens=1024,             # headroom for thinking; reply length is set by the prompt
            enable_prompt_caching=True,  # system prompt is identical every turn
        ),
    )
