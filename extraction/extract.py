"""Post-call extraction: transcript -> CallFeedback, using Claude Sonnet 5.5 (D3, D7, D23).

Runs after the call, so accuracy matters more than latency: Sonnet at medium effort,
structured outputs for guaranteed-valid JSON, and a verbatim check on every quote.
"""
import os
import re
import unicodedata

import anthropic

from extraction.normalize import render
from extraction.schema import CallFeedback

MODEL = os.getenv("EXTRACTION_MODEL", "claude-sonnet-5-5")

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


def extract(turns: list[dict], customer: dict, client: anthropic.Anthropic | None = None) -> CallFeedback:
    client = client or anthropic.Anthropic()
    context = (f"Customer: {customer['name']}\nProduct: {customer['product']}\n"
               f"Delivery note: {customer.get('delivery_note')}\n"
               f"Past tickets: {customer.get('past_tickets') or 'none'}\n")
    resp = client.beta.messages.parse(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM,
        messages=[{"role": "user",
                   "content": f"{context}\n<transcript>\n{render(turns)}\n</transcript>"}],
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
