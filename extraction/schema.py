"""Structured feedback schema. The LLM's output (Claude or Gemini) is constrained to this via structured
outputs, then validated by Pydantic (decision.md D23).

Design rules baked into the field descriptions (the model reads them):
  - numbers only if the customer *said* one; never inferred from tone
  - 'not_asked' / 'unknown' are first-class values, so the model never has to guess
  - summaries in English; quotes verbatim in the customer's own language

The topic and trigger lists come from the call's campaign version (D37), so the schema is
built per version: `feedback_models(cv)`. A topic outside the campaign goes under "other".
The module-level classes are the default campaign's, for tests and demo data.
"""
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, Field

import campaigns as cmp

Sentiment = Literal["positive", "neutral", "negative", "mixed"]


def feedback_models(cv: dict) -> SimpleNamespace:
    """Pydantic models for one campaign version: CallFeedback, TopicFeedback, Issue, TriggerHit.

    Only the ids shape the schema, so versions with the same ids share the same classes.
    """
    key = (tuple(t["id"] for t in cv["topics"]), tuple(t["id"] for t in cv["triggers"]))
    if key not in _CACHE:
        _CACHE[key] = _build(*key)
    return _CACHE[key]


_CACHE: dict[tuple, SimpleNamespace] = {}


def _build(topic_ids: tuple[str, ...], trigger_ids: tuple[str, ...]) -> SimpleNamespace:
    TopicId = Literal[topic_ids + ("other",)]
    TriggerId = Literal[(cmp.SAFETY_ID,) + trigger_ids]

    class TopicFeedback(BaseModel):
        topic: TopicId
        sentiment: Sentiment
        summary: str = Field(description="One English sentence: what the customer said about this topic.")
        quote: str | None = Field(
            description="The customer's exact words supporting this, copied verbatim from a CUSTOMER line "
                        "(any language/script, unchanged). null if there is no clear quote.")

    class Issue(BaseModel):
        description: str = Field(description="English, specific: what is wrong and since when if stated.")
        topic: TopicId = Field(description="The campaign topic this issue belongs to, or 'other'.")
        severity: Literal["low", "medium", "high"] = Field(
            description="high = safety risk, product unusable, or customer very upset.")
        resolved: bool = Field(description="True only if the customer says it is already fixed.")

    class TriggerHit(BaseModel):
        trigger: TriggerId = Field(description="The escalation trigger the customer's words match.")
        summary: str = Field(description="One English sentence: what the customer said that matches it.")
        quote: str = Field(description="The customer's exact words, copied verbatim from a CUSTOMER line.")

    class CallFeedback(BaseModel):
        feedback_depth: Literal["full", "partial", "none"] = Field(
            description="full = several topics discussed; partial = a little feedback; "
                        "none = no feedback given (busy, declined, wrong person, dropped).")
        overall_sentiment: Literal["positive", "neutral", "negative", "mixed", "unknown"]
        overall_rating: int | None = Field(
            description="1-10 ONLY if the customer explicitly stated a number (e.g. 'seven out of ten', "
                        "'saat'). Never infer from tone. Otherwise null.")
        would_recommend: Literal["yes", "no", "maybe", "not_asked"]
        languages_used: list[Literal["english", "hindi", "hinglish"]] = Field(
            description="Languages the CUSTOMER spoke in.")
        summary: str = Field(description="2-3 English sentences a product manager can skim.")
        topics: list[TopicFeedback]
        issues: list[Issue]
        suggestions: list[str] = Field(description="Improvement ideas the customer actually voiced, in English.")
        follow_up_needed: bool = Field(
            description="True if a human should contact the customer (unresolved problem, refund request, "
                        "escalation, or explicit request).")
        follow_up_reason: str | None
        triggers_hit: list[TriggerHit] = Field(
            description="Every escalation trigger the CUSTOMER's own words clearly match, whether or not "
                        "the agent escalated it. Empty if none.")

    return SimpleNamespace(CallFeedback=CallFeedback, TopicFeedback=TopicFeedback, Issue=Issue,
                           TriggerHit=TriggerHit)


_default = feedback_models(cmp.default_version())
CallFeedback = _default.CallFeedback
TopicFeedback = _default.TopicFeedback
Issue = _default.Issue
TriggerHit = _default.TriggerHit
