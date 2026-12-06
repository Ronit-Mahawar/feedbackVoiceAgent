"""Campaigns: what the business wants to learn and what it wants escalated (decision.md D37).

A campaign is set up by the business in the dashboard. Every save is a new, read-only
version, and each call records the version it used, so calls asked different things are
never mixed.

This module is the single place for:
- the limits on the business's text (it goes into the agent's system prompt),
- the safety base that is always escalated, whatever a campaign says,
- the default campaign that existing calls and customers belong to,
- validation of a campaign version before it is saved.
"""
import re

MAX_TOPICS = 4          # a 4-minute call covers about four topics well (D37)
MAX_TRIGGERS = 6
NAME_MAX = 40           # topic names, company and agent name
TEXT_MAX = 200          # "what to learn" and "escalate when"
SEVERITIES = ("normal", "urgent")

# Always on, shown read-only on the Campaigns page. Its id is reserved.
SAFETY_ID = "safety"
SAFETY_BASE = "Anything involving burns, shocks, smoke, fire or injury"

# Reserved ids: "other" is the catch-all topic and escalation reason.
RESERVED_IDS = {SAFETY_ID, "other"}

DEFAULT_CAMPAIGN_ID = "acme-feedback"
DEFAULT_CAMPAIGN = {
    "name": "Acme post-purchase feedback",
    "company": "Acme",
    "agent_name": "Kabir",  # male, to match the default Sarvam voice "shubh" (D62)
    "topics": [
        {"id": "product", "name": "Product experience",
         "learn": "How the product has been overall, how they use it, what they love and what has "
                  "annoyed or disappointed them."},
        {"id": "delivery", "name": "Delivery and packaging",
         "learn": "How the delivery and packaging went."},
        {"id": "recommend", "name": "Would recommend",
         "learn": "Whether they would recommend it to a friend or family member, and why."},
        {"id": "improve", "name": "One improvement",
         "learn": "One thing the company could do better."},
    ],
    "triggers": [
        {"id": "defect", "when": "The product is faulty, broken or not working properly",
         "severity": "normal"},
        {"id": "refund", "when": "They ask for a refund, replacement or repair", "severity": "normal"},
        {"id": "open-ticket", "when": "A past support ticket is still not sorted out",
         "severity": "normal"},
        {"id": "very-upset", "when": "They are very upset or angry", "severity": "normal"},
    ],
}


class CampaignError(ValueError):
    """Raised with every problem found, so the form can show them all at once."""

    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]


def clean(text) -> str:
    """One line, single spaces. Newlines would let business text start its own prompt section."""
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _unique_id(base: str, taken: set[str]) -> str:
    base = base or "item"
    if base in RESERVED_IDS:
        base = f"{base}-1"
    i, out = 2, base
    while out in taken:
        out, i = f"{base}-{i}", i + 1
    return out


def validate(data: dict) -> dict:
    """Return a cleaned campaign version, or raise CampaignError listing every problem.

    `data` has company, agent_name, topics [{name, learn, id?}], triggers [{when, severity, id?}].
    Empty topic/trigger rows are ignored, so a form can post blank slots.
    """
    problems = []
    out = {"company": clean(data.get("company")), "agent_name": clean(data.get("agent_name"))}
    for key, label in (("company", "Company name"), ("agent_name", "Agent name")):
        if not out[key]:
            problems.append(f"{label} is required.")
        elif len(out[key]) > NAME_MAX:
            problems.append(f"{label} must be {NAME_MAX} characters or fewer.")

    topics, taken = [], set()
    for t in data.get("topics") or []:
        name, learn = clean(t.get("name")), clean(t.get("learn"))
        if not name and not learn:
            continue
        if not name or not learn:
            problems.append("Each topic needs both a name and what to learn.")
            continue
        if len(name) > NAME_MAX:
            problems.append(f"Topic name \"{name[:20]}…\" is over {NAME_MAX} characters.")
        if len(learn) > TEXT_MAX:
            problems.append(f"What to learn for \"{name}\" is over {TEXT_MAX} characters.")
        tid = _unique_id(slugify(t.get("id") or name), taken)
        taken.add(tid)
        topics.append({"id": tid, "name": name, "learn": learn})
    if not topics:
        problems.append("Add at least one topic.")
    if len(topics) > MAX_TOPICS:
        problems.append(f"At most {MAX_TOPICS} topics: a short call can't cover more.")

    triggers, taken = [], set()
    for t in data.get("triggers") or []:
        when = clean(t.get("when"))
        if not when:
            continue
        severity = t.get("severity") or "normal"
        if severity not in SEVERITIES:
            problems.append(f"Severity must be one of {', '.join(SEVERITIES)}.")
            severity = "normal"
        if len(when) > TEXT_MAX:
            problems.append(f"Trigger \"{when[:20]}…\" is over {TEXT_MAX} characters.")
        tid = _unique_id(slugify(t.get("id") or when), taken)
        taken.add(tid)
        triggers.append({"id": tid, "when": when, "severity": severity})
    if len(triggers) > MAX_TRIGGERS:
        problems.append(f"At most {MAX_TRIGGERS} escalation triggers.")

    if problems:
        raise CampaignError(problems)
    out["topics"], out["triggers"] = topics, triggers
    return out


def content_of(version: dict) -> dict:
    """The fields that define a version, for "did anything change?" checks."""
    return {k: version[k] for k in ("company", "agent_name", "topics", "triggers")}


def default_version() -> dict:
    """The default campaign as a version dict, for code paths with no database (tests)."""
    return {"campaign_id": DEFAULT_CAMPAIGN_ID, "version": 1, **validate(DEFAULT_CAMPAIGN)}
