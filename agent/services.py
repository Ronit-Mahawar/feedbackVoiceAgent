"""Provider factories. Which STT/TTS runs is picked by env vars, so Phase 0 results
(or a provider outage) never require code changes - see decision.md D14.

    STT_PROVIDER = deepgram | sarvam          (default deepgram)
    TTS_PROVIDER = cartesia | elevenlabs | sarvam  (default cartesia)
"""
import os

from loguru import logger


def _need(name: str) -> str:
    val = os.getenv(name)
    if not val:
        raise RuntimeError(f"Missing env var {name} (see .env.example)")
    return val


REQUIRED = {
    ("STT_PROVIDER", "deepgram"): ["DEEPGRAM_API_KEY"],
    ("STT_PROVIDER", "sarvam"): ["SARVAM_API_KEY"],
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
    missing = [] if os.getenv("ANTHROPIC_API_KEY") else ["ANTHROPIC_API_KEY"]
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
    if provider == "sarvam":
        from pipecat.services.sarvam.stt import SarvamSTTService

        return SarvamSTTService(
            api_key=_need("SARVAM_API_KEY"),
            model=os.getenv("SARVAM_STT_MODEL", "saaras:v3"),
            # translit = everything romanized, matching how the LLM is told to write (D15)
            mode=os.getenv("SARVAM_STT_MODE", "translit"),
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
    from pipecat.services.anthropic.llm import AnthropicLLMService

    return AnthropicLLMService(
        api_key=_need("ANTHROPIC_API_KEY"),
        settings=AnthropicLLMService.Settings(
            model=os.getenv("LIVE_MODEL", "claude-haiku-5-5"),
            system_instruction=system_prompt,
            # Low effort = fastest first token. Not "thinking disabled": with thinking off,
            # Haiku 5.5 tends to *say* its tool decisions out loud (D3, D16).
            effort="low",
            max_tokens=1024,             # headroom for thinking; reply length is set by the prompt
            enable_prompt_caching=True,  # system prompt is identical every turn
        ),
    )
