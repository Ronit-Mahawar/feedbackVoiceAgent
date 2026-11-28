"""Structured feedback schema. The LLM's output (Claude or Gemini) is constrained to this via structured
outputs, then validated by Pydantic (decision.md D23).

Design rules baked into the field descriptions (the model reads them):
  - numbers only if the customer *said* one; never inferred from tone
  - 'not_asked' / 'unknown' are first-class values, so the model never has to guess
  - summaries in English; quotes verbatim in the customer's own language
"""
from typing import Literal

from pydantic import BaseModel, Field

Sentiment = Literal["positive", "neutral", "negative", "mixed"]


class TopicFeedback(BaseModel):
    topic: Literal["product_overall", "product_quality", "product_usability", "delivery",
                   "packaging", "support_experience", "value_for_money", "other"]
    sentiment: Sentiment
    summary: str = Field(description="One English sentence: what the customer said about this topic.")
    quote: str | None = Field(
        description="The customer's exact words supporting this, copied verbatim from a CUSTOMER line "
                    "(any language/script, unchanged). null if there is no clear quote.")


class Issue(BaseModel):
    description: str = Field(description="English, specific: what is wrong and since when if stated.")
    category: Literal["product_defect", "delivery", "packaging", "support", "usability", "other"]
    severity: Literal["low", "medium", "high"] = Field(
        description="high = safety risk, product unusable, or customer very upset.")
    resolved: bool = Field(description="True only if the customer says it is already fixed.")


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
