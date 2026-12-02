"""Post-call extraction: transcript -> CallFeedback (D3, D7, D23, D32).

Runs after the call, so accuracy matters more than latency: the stronger model of the
selected vendor (Claude Sonnet 5.5 or Gemini 3.8 Flash), medium reasoning, structured
outputs for guaranteed-valid JSON, and a verbatim check on every quote.
"""
import re
import time
import unicodedata

from loguru import logger

import campaigns as cmp
import llm_provider
from extraction.normalize import render
from extraction.schema import CallFeedback, feedback_models

SYSTEM = """\
You analyze transcripts of customer feedback phone calls made by an AI agent ("AGENT") \
on behalf of a business, and extract structured feedback. The business's campaign sets the \
topics to sort feedback into and the escalation triggers to check for.

Rules:
- Only CUSTOMER lines are evidence of the customer's opinion. The AGENT's words (including \
its guesses or summaries) are not feedback. SYSTEM lines are call events (tool calls, notes).
- Transcripts come from speech recognition and may contain mishearings. Interpret obvious \
errors charitably, but never invent content that isn't there.
- Customers may speak English, Hindi or Hinglish. Write all summaries and descriptions in \
English. Copy quotes exactly as written in the CUSTOMER line, without translating or fixing them.
- Prefer null, "unknown", "not_asked" or empty lists over guessing. A short call with little \
feedback should produce little output.
- Negations matter: "nahi" / "not" flips meaning. Read them carefully.
- triggers_hit: list a trigger only when the CUSTOMER's own words clearly match it, with their \
exact words as the quote. List it even if the agent already escalated it. The "safety" trigger \
is anything involving burns, shocks, smoke, fire or injury."""


class ExtractionRefused(Exception):
    pass


def model_name() -> str:
    """The extraction model id, stored with each feedback row."""
    return llm_provider.model("extraction")


def _campaign_context(cv: dict) -> str:
    topics = "\n".join(f"- {t['id']}: {t['name']} ({t['learn']})" for t in cv["topics"])
    triggers = "\n".join(f"- {t['id']}: {t['when']}" for t in cv["triggers"])
    return (f"Business: {cv['company']}\n"
            f"<campaign_topics>\n{topics}\n- other: anything outside these topics\n</campaign_topics>\n"
            f"<escalation_triggers>\n- {cmp.SAFETY_ID}: {cmp.SAFETY_BASE}\n{triggers}\n"
            f"</escalation_triggers>\n")


def _prompt(turns: list[dict], customer: dict, cv: dict | None = None) -> str:
    context = (f"Customer: {customer['name']}\nProduct: {customer['product']}\n"
               f"Delivery note: {customer.get('delivery_note')}\n"
               f"Past tickets: {customer.get('past_tickets') or 'none'}\n")
    return (f"{context}{_campaign_context(cv or cmp.default_version())}"
            f"\n<transcript>\n{render(turns)}\n</transcript>")


def extract(turns: list[dict], customer: dict, client=None, model: str | None = None,
            cv: dict | None = None):
    """Returns the CallFeedback model built for `cv`'s topics and triggers (D37)."""
    cv = cv or cmp.default_version()
    schema = feedback_models(cv).CallFeedback
    model = model or model_name()
    prompt = _prompt(turns, customer, cv)
    if llm_provider.provider() == "gemini":
        return _extract_gemini(prompt, schema, client, model)
    return _extract_anthropic(prompt, schema, client, model)


# HTTP codes that mean "busy, try later or elsewhere": rate limit, unavailable, Anthropic overloaded.
_OVERLOADED = {429, 503, 529}
RETRY_WAIT_SECS = 5


def is_overloaded(e: Exception) -> bool:
    code = getattr(e, "code", None) or getattr(e, "status_code", None)
    return code in _OVERLOADED


def extract_with_fallback(turns: list[dict], customer: dict, client=None,
                          sleep=time.sleep, cv: dict | None = None) -> tuple[CallFeedback, str]:
    """Extract with the primary model; if it's overloaded, retry once, then walk the
    fallback chain (D35). Returns the feedback and the model that actually produced it,
    which is stored per row so mixed-model results can be told apart.

    Only overloads fall through. A refusal, a truncated answer or a schema error would
    likely repeat on another model, and hiding them would hide a real problem.
    """
    chain = llm_provider.model_chain("extraction")
    attempts = [chain[0], chain[0], *chain[1:]]  # primary twice: one retry after a pause
    last: Exception | None = None
    for i, model in enumerate(attempts):
        if i == 1:
            sleep(RETRY_WAIT_SECS)
        try:
            return extract(turns, customer, client, model, cv), model
        except Exception as e:
            if not is_overloaded(e):
                raise
            logger.warning(f"Extraction model {model} overloaded ({getattr(e, 'code', '') or getattr(e, 'status_code', '')}), trying next")
            last = e
    raise last


def _extract_anthropic(prompt: str, schema, client=None, model=None):
    import anthropic
    client = client or anthropic.Anthropic()
    resp = client.beta.messages.parse(
        model=model or model_name(),
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user", "content": prompt}],
        output_format=schema,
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


def gemini_config(schema=CallFeedback):
    from google.genai import types
    return types.GenerateContentConfig(
        system_instruction=SYSTEM,
        max_output_tokens=16000,
        # Structured output: Gemini is constrained to the same JSON schema as Claude.
        response_mime_type="application/json",
        response_json_schema=schema.model_json_schema(),
        # Offline job: spend more reasoning than the live call does (D3).
        thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
    )


def _extract_gemini(prompt: str, schema, client=None, model=None):
    if client is None:
        from google import genai
        client = genai.Client(api_key=llm_provider.api_key())
    resp = client.models.generate_content(
        model=model or model_name(), contents=prompt, config=gemini_config(schema))
    if not resp.candidates:
        raise ExtractionRefused(f"prompt blocked: {resp.prompt_feedback}")
    reason = resp.candidates[0].finish_reason
    reason = getattr(reason, "value", reason)
    if reason in _GEMINI_BLOCKED:
        raise ExtractionRefused(f"finish_reason={reason}")
    if reason == "MAX_TOKENS" or not resp.text:
        raise RuntimeError(f"Extraction incomplete (finish_reason={reason})")
    # The schema constrains the shape; Pydantic re-checks it (enums, types) on our side.
    return schema.model_validate_json(resp.text)


# ---------- hallucination guard ----------

def _squash(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    return re.sub(r"[^\w]+", " ", text).strip()


def verify_quotes(fb: CallFeedback, turns: list[dict]) -> int:
    """Null out any quote that doesn't appear in what the customer actually said.

    A structured-output schema guarantees the *shape* of the answer, not its truth.
    Quotes are what a PM will trust most, so each one must be a real substring of the
    customer's speech (ignoring case/punctuation). Returns how many were dropped.

    A trigger hit without a real quote is removed entirely: it can open a ticket (D37), so it
    needs evidence.
    """
    said = _squash(" ".join(t["text"] for t in turns if t["speaker"] == "customer"))
    dropped = 0
    for topic in fb.topics:
        if topic.quote and _squash(topic.quote) not in said:
            topic.quote = None
            dropped += 1
    kept = [h for h in getattr(fb, "triggers_hit", []) if _squash(h.quote) and _squash(h.quote) in said]
    if hasattr(fb, "triggers_hit"):
        dropped += len(fb.triggers_hit) - len(kept)
        fb.triggers_hit = kept
    return dropped
