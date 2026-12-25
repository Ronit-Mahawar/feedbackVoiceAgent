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

# About the product (D67): facts the agent answers from. Every field is optional.
DESCRIPTION_MAX = 400   # what the product is and its main features
MAX_ISSUES = 4          # known issues, each with what to say about it
MAX_FAQS = 6            # questions customers ask, with the answer
MAX_NEVER = 4           # things the agent must never promise or claim
PRODUCT_LIMITS = {"description": DESCRIPTION_MAX, "issues": MAX_ISSUES, "faqs": MAX_FAQS, "never": MAX_NEVER}

# How the agent comes across (D68). Fixed choices, never free text: tone and length change the
# agent's instructions, so only wordings written and tested here can get into them.
# Sarvam bulbul:v3 voices by gender, from Sarvam's voice list (docs.sarvam.ai, text-to-speech/voices),
# keeping only names Pipecat also knows. The first of each is the default.
VOICES = {
    "male": ("shubh", "aditya", "rahul", "rohan", "amit", "dev", "ratan", "varun", "manan", "sumit",
             "kabir", "aayan", "ashutosh", "advait"),
    "female": ("priya", "ishita", "ritu", "neha", "pooja", "simran", "kavya", "shreya", "roopa"),
}
TONES = {
    "friendly": "Friendly: relaxed and chatty",
    "warm": "Warm-professional (as before)",
    "formal": "Formal: polite, no slang",
}
LANGUAGES = {
    "customer": "Follow each customer's record",
    "hinglish": "Always start in Hinglish",
    "english": "Always start in English",
}
# Real answers before the wrap-up note and before end_call is forced (agent/guards.py), when the
# agent is told to wrap up and when it must hang up, and the numbers the prompt quotes.
LENGTHS = {
    "short": {"label": "Short: about 2 minutes", "wrap_at": 2, "end_at": 4, "soft_secs": 120, "hard_secs": 180,
              "questions": "two", "minutes": "one-to-two", "max_minutes": "two"},
    "standard": {"label": "Standard: about 4 minutes (as before)", "wrap_at": 4, "end_at": 6, "soft_secs": 240,
                 "hard_secs": 360, "questions": "four", "minutes": "two-to-four", "max_minutes": "four"},
}
DEFAULT_AGENT = {"gender": "male", "voice": "shubh", "tone": "warm", "language": "customer", "length": "standard"}
AGENT_OPTIONS = {  # for the dashboard's dropdowns
    "genders": ["male", "female"],
    "voices": {g: list(v) for g, v in VOICES.items()},
    "tones": TONES, "languages": LANGUAGES,
    "lengths": {k: v["label"] for k, v in LENGTHS.items()},
    "must_max": {k: min(v["wrap_at"], MAX_TOPICS) for k, v in LENGTHS.items()},  # must-ask topics per length (D69)
}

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

    `data` has company, agent_name, topics [{name, learn, id?, must?}], triggers [{when, severity, id?}],
    and optionally product {description, issues [{issue, reply}], faqs [{q, a}], never [str]} (D67).
    Empty rows are ignored, so a form can post blank slots.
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
        topic = {"id": tid, "name": name, "learn": learn}
        if t.get("must"):
            topic["must"] = True  # must ask (D69); left out when false, so older versions compare equal
        topics.append(topic)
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

    product = validate_product(data.get("product"), problems)
    # D72: a campaign can use the company's agent settings (stored as None) or its own.
    agent = None if data.get("use_company_agent") else validate_agent(data.get("agent"), problems)
    musts = sum(1 for t in topics if t.get("must"))
    room = LENGTHS[(agent or data.get("company_agent") or DEFAULT_AGENT)["length"]]["wrap_at"]
    if musts > room:
        problems.append(f"A {agent['length']} call wraps up after about {room} answers, so at most {room} "
                        f"topics can be must-ask.")

    if problems:
        raise CampaignError(problems)
    out["topics"], out["triggers"], out["product"], out["agent"] = topics, triggers, product, agent
    return out


def validate_agent(data: dict | None, problems: list[str]) -> dict:
    """How the agent comes across (D68). Missing fields take the default (how it was before D68)."""
    data = {k: v for k, v in (data or {}).items() if v not in (None, "")}
    out = {**DEFAULT_AGENT, **{k: data[k] for k in DEFAULT_AGENT if k in data}}
    if out["gender"] not in VOICES:
        problems.append("The agent's voice must be male or female.")
        out["gender"] = DEFAULT_AGENT["gender"]
    if "voice" not in data:
        out["voice"] = VOICES[out["gender"]][0]  # no voice picked: the gender's default
    elif out["voice"] not in VOICES[out["gender"]]:
        problems.append(f"\"{out['voice']}\" isn't one of the {out['gender']} voices.")
        out["voice"] = VOICES[out["gender"]][0]
    for key, options, what in (("tone", TONES, "Tone"), ("language", LANGUAGES, "Starting language"),
                               ("length", LENGTHS, "Call length")):
        if out[key] not in options:
            problems.append(f"{what} must be one of: {', '.join(options)}.")
            out[key] = DEFAULT_AGENT[key]
    return out


def agent_of(version: dict | None) -> dict:
    """A version's agent settings, defaults filled in (versions from before D68 have none)."""
    return {**DEFAULT_AGENT, **((version or {}).get("agent") or {})}


def length_of(version: dict | None) -> dict:
    return LENGTHS[agent_of(version)["length"]]


def must_ask(version: dict | None) -> list[dict]:
    """The topics the agent must cover before wrapping up (D69)."""
    return [t for t in (version or {}).get("topics", []) if t.get("must")]


def missed_must_ask(version: dict | None, feedback: dict | None) -> list[str]:
    """Must-ask topics with nothing about them in the call's extracted feedback (D69): the names,
    in campaign order. Only for calls with feedback: a busy or declined customer gave none, and
    its outcome already says why."""
    if not feedback or feedback.get("feedback_depth") == "none":
        return []
    covered = {t.get("topic") for t in feedback.get("topics") or []}
    return [t["name"] for t in must_ask(version) if t["id"] not in covered]


def empty_product() -> dict:
    return {"description": "", "issues": [], "faqs": [], "never": []}


def has_product(product: dict | None) -> bool:
    return bool(product and (product.get("description") or product.get("issues")
                             or product.get("faqs") or product.get("never")))


def validate_product(data: dict | None, problems: list[str]) -> dict:
    """About the product (D67), cleaned like the rest: one line per field, capped lengths.
    Empty rows are ignored; a half-filled pair is a problem."""
    data = data or {}
    out = empty_product()
    out["description"] = clean(data.get("description"))
    if len(out["description"]) > DESCRIPTION_MAX:
        problems.append(f"The product description must be {DESCRIPTION_MAX} characters or fewer.")

    for key, a, b, what, label_a, label_b in (
            ("issues", "issue", "reply", "known issue", "the issue", "what to say"),
            ("faqs", "q", "a", "question", "the question", "the answer")):
        for row in data.get(key) or []:
            first, second = clean(row.get(a)), clean(row.get(b))
            if not first and not second:
                continue
            if not first or not second:
                problems.append(f"Each {what} needs both {label_a} and {label_b}.")
                continue
            if len(first) > TEXT_MAX or len(second) > TEXT_MAX:
                problems.append(f"The {what} \"{first[:20]}…\" is over {TEXT_MAX} characters.")
            out[key].append({a: first, b: second})
        if len(out[key]) > PRODUCT_LIMITS[key]:
            problems.append(f"At most {PRODUCT_LIMITS[key]} {what}s.")

    for line in data.get("never") or []:
        line = clean(line)
        if not line:
            continue
        if len(line) > TEXT_MAX:
            problems.append(f"\"Never promise\" line \"{line[:20]}…\" is over {TEXT_MAX} characters.")
        out["never"].append(line)
    if len(out["never"]) > MAX_NEVER:
        problems.append(f"At most {MAX_NEVER} \"never promise\" lines.")
    return out


def content_of(version: dict) -> dict:
    """The fields that define a version, for "did anything change?" checks."""
    out = {k: version[k] for k in ("company", "agent_name", "topics", "triggers")}
    out["product"] = version.get("product") or empty_product()
    # None = the company's agent settings (D72); a dict = this campaign's own
    out["agent"] = agent_of(version) if version.get("agent") else None
    return out


def default_version() -> dict:
    """The default campaign as a version dict, for code paths with no database (tests)."""
    return {"campaign_id": DEFAULT_CAMPAIGN_ID, "version": 1, **validate(DEFAULT_CAMPAIGN)}


# ---------- the company and its products (D72) ----------
# One company per workspace: its name, a support contact the agent may give out, the agent's
# default settings, and a catalogue of products with their facts (the D67 fields). A campaign
# says what to learn and escalate; each call uses the company's details and the facts of the
# product that customer bought.

SUPPORT_MAX = 120          # "+91 80 4000 1111 or help@acme.in, 10am-7pm"
PRODUCT_NAME_MAX = 80


def validate_company(data: dict) -> dict:
    """{name, support_contact, agent: {name, gender, voice, tone, language, length}}, cleaned."""
    problems: list[str] = []
    name = clean(data.get("name"))
    if not name:
        problems.append("Company name is required.")
    elif len(name) > NAME_MAX:
        problems.append(f"Company name must be {NAME_MAX} characters or fewer.")
    support = clean(data.get("support_contact"))
    if len(support) > SUPPORT_MAX:
        problems.append(f"Support contact must be {SUPPORT_MAX} characters or fewer.")
    raw_agent = data.get("agent") or {}
    agent_name = clean(raw_agent.get("name"))
    if not agent_name:
        problems.append("The agent's name is required.")
    elif len(agent_name) > NAME_MAX:
        problems.append(f"The agent's name must be {NAME_MAX} characters or fewer.")
    agent = validate_agent({k: v for k, v in raw_agent.items() if k != "name"}, problems)
    if problems:
        raise CampaignError(problems)
    return {"name": name, "support_contact": support, "agent": {"name": agent_name, **agent}}


def validate_catalogue_product(data: dict) -> dict:
    """A product in the company's catalogue: {name, facts} (facts as in D67)."""
    problems: list[str] = []
    name = clean(data.get("name"))
    if not name:
        problems.append("Product name is required.")
    elif len(name) > PRODUCT_NAME_MAX:
        problems.append(f"Product name must be {PRODUCT_NAME_MAX} characters or fewer.")
    facts = validate_product(data.get("facts"), problems)
    if problems:
        raise CampaignError(problems)
    return {"name": name, "facts": facts}


def company_agent(company: dict | None) -> dict | None:
    """The company's default agent settings without the name, or None without a company."""
    if not company:
        return None
    return {k: v for k, v in {**DEFAULT_AGENT, **(company.get("agent") or {})}.items() if k in DEFAULT_AGENT}


def effective_version(version: dict, company: dict | None = None, product: dict | None = None) -> dict:
    """What one call runs with (D72): the campaign version, filled in from the company (name,
    support contact, agent settings unless the campaign has its own) and from the customer's
    product in the catalogue. Without a company or product, the version's own fields stay, as
    before D72."""
    v = dict(version)
    if company:
        v["company"] = company["name"]
        v["support_contact"] = company.get("support_contact") or ""
        if not version.get("agent"):
            v["agent"] = company_agent(company)
            v["agent_name"] = (company.get("agent") or {}).get("name") or version.get("agent_name")
    v["agent"] = agent_of(v)
    if product is not None:
        v["product"] = {**empty_product(), **(product.get("facts") or {})}
        v["product_name"] = product["name"]
        v["product_id"] = product.get("id")
    elif company:
        v["product"] = empty_product()  # product facts live in the catalogue now, not the campaign
    return v


def call_context(v: dict) -> dict:
    """The snapshot a call keeps of what the agent was told about the company and product (D72)."""
    return {
        "company": v.get("company"),
        "support_contact": v.get("support_contact") or "",
        "agent_name": v.get("agent_name"),
        "agent": agent_of(v),
        "product_id": v.get("product_id"),
        "product_name": v.get("product_name"),
        "product": v.get("product") or empty_product(),
    }
