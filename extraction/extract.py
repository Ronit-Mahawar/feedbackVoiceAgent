"""Post-call extraction: transcript -> CallFeedback (D3, D7, D23, D32).

Runs after the call, so accuracy matters more than latency: the stronger model of the
selected vendor (Claude Sonnet 5.5 or Gemini 3.8 Flash), medium reasoning, structured
outputs for guaranteed-valid JSON, and a verbatim check on every quote.
"""
import re
import unicodedata

import llm_provider
from extraction.normalize import render
from extraction.schema import CallFeedback

SYSTEM = """\
You analyze transcripts of customer feedback phone calls made by an AI agent ("AGENT") \
for Acme Home Appliances, and extract structured feedback.

Rules:
- Only CUSTOMER lines are evidence of the customer's opinion. The AGENT's words (including \
its guesses or summaries) are not feedback. SYSTEM lines are call events (tool calls, notes).
- Transcripts come from speech recognition and may contain mishearings. Interpret obvious \
errors charitably, but never invent content that isn't there.
- Customers may speak English, Hindi or Hinglish. Write all summaries and descriptions in \
English. Copy quotes exactly as written in the CUSTOMER line, without translating or fixing them.
- Prefer null, "unknown", "not_asked" or empty lists over guessing. A short call with little \
feedback should produce little output.
- Negations matter: "nahi" / "not" flips meaning. Read them carefully."""


class ExtractionRefused(Exception):
    pass


def model_name() -> str:
    """The extraction model id, stored with each feedback row."""
    return llm_provider.model("extraction")


def _prompt(turns: list[dict], customer: dict) -> str:
    context = (f"Customer: {customer['name']}\nProduct: {customer['product']}\n"
               f"Delivery note: {customer.get('delivery_note')}\n"
               f"Past tickets: {customer.get('past_tickets') or 'none'}\n")
    return f"{context}\n<transcript>\n{render(turns)}\n</transcript>"


def extract(turns: list[dict], customer: dict, client=None) -> CallFeedback:
    if llm_provider.provider() == "gemini":
        return _extract_gemini(turns, customer, client)
    return _extract_anthropic(turns, customer, client)


def _extract_anthropic(turns, customer, client=None) -> CallFeedback:
    import anthropic
    client = client or anthropic.Anthropic()
    resp = client.beta.messages.parse(
        model=model_name(),
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user", "content": _prompt(turns, customer)}],
        output_format=CallFeedback,
        output_config={"effort": "medium"},
        # If a safety classifier declines (rare, but transcripts are user-generated
        # text), retry on the fallback model inside the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if resp.stop_reason == "refusal":
        raise ExtractionRefused(str(getattr(resp, "stop_details", None)))
    if resp.stop_reason == "max_tokens" or resp.parsed_output is None:
        raise RuntimeError(f"Extraction incomplete (stop_reason={resp.stop_reason})")
    return resp.parsed_output


# Gemini finish reasons that mean "the model declined", not "something broke".
_GEMINI_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "MODEL_ARMOR"}


def gemini_config():
    from google.genai import types
    return types.GenerateContentConfig(
        system_instruction=SYSTEM,
        max_output_tokens=16000,
        # Structured output: Gemini is constrained to the same JSON schema as Claude.
        response_mime_type="application/json",
        response_json_schema=CallFeedback.model_json_schema(),
        # Offline job: spend more reasoning than the live call does (D3).
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
    )


def _extract_gemini(turns, customer, client=None) -> CallFeedback:
    if client is None:
        from google import genai
        client = genai.Client(api_key=llm_provider.api_key())
    resp = client.models.generate_content(
        model=model_name(), contents=_prompt(turns, customer), config=gemini_config())
    if not resp.candidates:
        raise ExtractionRefused(f"prompt blocked: {resp.prompt_feedback}")
    reason = resp.candidates[0].finish_reason
    reason = getattr(reason, "value", reason)
    if reason in _GEMINI_BLOCKED:
        raise ExtractionRefused(f"finish_reason={reason}")
    if reason == "MAX_TOKENS" or not resp.text:
        raise RuntimeError(f"Extraction incomplete (finish_reason={reason})")
    # The schema constrains the shape; Pydantic re-checks it (enums, types) on our side.
    return CallFeedback.model_validate_json(resp.text)


# ---------- hallucination guard ----------

def _squash(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"[^\w]+", " ", text).strip()


def verify_quotes(fb: CallFeedback, turns: list[dict]) -> int:
    """Null out any quote that doesn't appear in what the customer actually said.

    A structured-output schema guarantees the *shape* of the answer, not its truth.
    Quotes are what a PM will trust most, so each one must be a real substring of the
    customer's speech (ignoring case/punctuation). Returns how many were dropped.
    """
    said = _squash(" ".join(t["text"] for t in turns if t["speaker"] == "customer"))
    dropped = 0
    for topic in fb.topics:
        if topic.quote and _squash(topic.quote) not in said:
            topic.quote = None
            dropped += 1
    return dropped
