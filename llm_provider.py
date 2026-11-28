"""Which LLM vendor runs the agent and the extraction, picked by env var (D32).

    LLM_PROVIDER = anthropic | gemini     (default anthropic)

Same pattern as STT_PROVIDER / TTS_PROVIDER (D14): switching vendors is a config
change, not a code change. Each role keeps its own model so the "fast model live,
stronger model offline" split from D3 holds for either vendor.
"""
import os

PROVIDERS = ("anthropic", "gemini")

API_KEY = {"anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}

# role -> provider -> default model. LIVE_MODEL / EXTRACTION_MODEL / JUDGE_MODEL override.
DEFAULT_MODELS = {
    "live": {"anthropic": "claude-haiku-5-5", "gemini": "gemini-3.5-flash-lite"},
    "extraction": {"anthropic": "claude-sonnet-5-5", "gemini": "gemini-3.8-flash"},
    "judge": {"anthropic": "claude-sonnet-5-5", "gemini": "gemini-3.8-flash"},
}
_OVERRIDE = {"live": "LIVE_MODEL", "extraction": "EXTRACTION_MODEL", "judge": "JUDGE_MODEL"}


def provider() -> str:
    p = os.getenv("LLM_PROVIDER", "anthropic").strip().lower()
    if p not in PROVIDERS:
        raise RuntimeError(f"Unknown LLM_PROVIDER={p} (use one of: {', '.join(PROVIDERS)})")
    return p


def api_key_var() -> str:
    return API_KEY[provider()]


def api_key() -> str | None:
    return os.getenv(api_key_var())


def model(role: str) -> str:
    return os.getenv(_OVERRIDE[role]) or DEFAULT_MODELS[role][provider()]
