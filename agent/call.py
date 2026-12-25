"""Call-level state and tools, shared by the voice bot (bot.py) and the text harness
(textchat.py) so both exercise *exactly* the same conversation logic.

Tools here are control actions only (end, callback, escalate). Feedback itself is
NOT captured by tools - it is extracted from the transcript after the call (D7),
so the live agent never drifts into form-filling.
"""
import copy
import random
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import campaigns as cmp  # noqa: E402
from db.database import (campaign_owner, connect, get_company, get_customer, get_product,  # noqa: E402
                         latest_campaign_version, list_customers)
from language import ENGLISH, HINGLISH, say_digits  # noqa: E402,F401  (say_digits: re-exported)
from language import name as language_name  # noqa: E402


class NotCallable(Exception):
    """Raised when a customer must not be called (compliance, D9)."""


def load_customer(customer_id: str) -> dict:
    with connect() as conn:
        c = get_customer(conn, customer_id)
        if c is None:
            known = ", ".join(x["id"] for x in list_customers(conn))
            raise NotCallable(f"Unknown customer {customer_id!r}. Known: {known}")
    if not c.get("consented"):
        raise NotCallable(f"{c['name']} ({customer_id}) has not consented to calls - refusing to dial.")
    return c


def load_campaign(customer: dict) -> dict:
    """What the call runs with (D37, D72): the latest version of the customer's campaign, kept
    to the end of the call even if the business saves a new one, filled in from the company
    (name, support contact, agent settings) and the customer's product in the catalogue."""
    with connect(read_only=True) as conn:
        cv = latest_campaign_version(conn, customer.get("campaign_id") or cmp.DEFAULT_CAMPAIGN_ID)
        if cv is None:
            raise NotCallable(f"Campaign {customer.get('campaign_id')!r} not found - refusing to dial.")
        _, owner = campaign_owner(conn, cv["campaign_id"])
        company = get_company(conn, owner)
        product = get_product(conn, customer.get("product_id"))
    if product:
        customer["product"] = product["name"]  # the opener and the facts say the catalogue's name
    return cmp.effective_version(cv, company, product)


@dataclass
class CallState:
    customer: dict
    outcome: str | None = None            # set by end_call
    callback_time: str | None = None      # set by schedule_callback
    escalations: list[dict] = field(default_factory=list)
    ended: bool = False
    goodbye: str | None = None
    ended_by: str | None = None           # end_call | goodbye_detector | a guard's outcome (D35)
    campaign_id: str | None = None        # the campaign version the agent was given (D37)
    language: str = ENGLISH               # the call's language, kept by the bot (D54)
    guards_used: list[str] = field(default_factory=list)  # code-enforced rules that fired (D56)
    campaign_version: int | None = None
    goodbyes_called_off: int = 0          # end_call goodbyes the customer talked through (D65)
    wrap_not_before: int = 0              # answers before the wrap/end guards may fire again (D65)
    gender: str = "male"                  # the agent's, for its own Hindi verb forms (D68)
    wrap_at: int | None = None            # the campaign's call length (D68); None = guards' defaults
    end_at: int | None = None
    must_ask: list[str] = field(default_factory=list)  # the campaign's must-ask topic names (D69)
    context: dict = field(default_factory=dict)  # what the agent was told about company and product (D72)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------- tool definitions (provider-neutral JSON schema) ----------

TOOLS = [
    {
        "name": "end_call",
        "description": (
            "Hang up the call. Use when the conversation has naturally finished, the customer is busy "
            "(after offering a callback), declines, is the wrong person, or asks to stop. "
            "Put your spoken goodbye in `goodbye` and write no other text in the same turn."
        ),
        "properties": {
            "reason": {
                "type": "string",
                "enum": ["completed", "customer_busy", "customer_declined", "wrong_person",
                         "customer_requested_end", "no_response"],
            },
            "goodbye": {"type": "string", "description": "Short, warm goodbye spoken before hanging up."},
        },
        "required": ["reason", "goodbye"],
    },
    {
        "name": "schedule_callback",
        "description": (
            "Record a time the customer asked to be called back. Use the customer's own words for the "
            "time (e.g. 'tomorrow 10am', 'kal shaam 6 baje'). Afterwards call end_call and confirm the "
            "time inside its goodbye."
        ),
        "properties": {"when": {"type": "string"}},
        "required": ["when"],
    },
    {
        "name": "escalate_to_human",
        "description": (
            "Create a ticket for a human support agent. Use for a safety issue, for anything matching one "
            "of the campaign's escalation triggers, or for a question you can't answer. Afterwards tell "
            "the customer someone from the support team will contact them, give them the ticket number, "
            "and follow the `next` field of the result."
        ),
        "properties": {
            "issue": {"type": "string", "description": "One-sentence summary of the problem, in English."},
            "severity": {"type": "string", "enum": ["normal", "urgent"],
                         "description": "urgent = safety risk, or the trigger's own severity."},
            "trigger": {"type": "string", "enum": [cmp.SAFETY_ID, "other"],  # filled per campaign
                        "description": "Which escalation trigger this matches: 'safety', a campaign "
                                       "trigger id, or 'other' for a question you can't answer."},
        },
        "required": ["issue", "severity", "trigger"],
    },
]


def tools_for(cv: dict, language: str = ENGLISH) -> list[dict]:
    """The tools with escalate_to_human's `trigger` enum set to this campaign version's triggers,
    and the goodbye told which language the call is in (D54): text written inside a tool call
    drifted to English in a Hinglish call, so the language is named right where it's written."""
    tools = copy.deepcopy(TOOLS)
    for t in tools:
        if t["name"] == "escalate_to_human":
            t["properties"]["trigger"]["enum"] = [cmp.SAFETY_ID, *(x["id"] for x in cv["triggers"]), "other"]
        if t["name"] == "end_call":
            t["properties"]["goodbye"]["description"] += (
                f" The customer is speaking {language_name(language)}, so write it in "
                f"{language_name(language)}.")
            if language == HINGLISH:
                note = (" This call is in Hinglish: the goodbye must be Hinglish in Roman script, not English, "
                        "e.g. 'Bahut shukriya, aapne itna detail mein bataya. Hamari team jaldi contact "
                        "karegi. Take care!'")
                t["description"] += note
                t["properties"]["goodbye"]["description"] += note
    return tools


def run_tool(state: CallState, name: str, args: dict) -> dict:
    """Apply a tool call to the call state and return the result the LLM sees."""
    if name == "end_call":
        state.outcome = args["reason"]
        state.goodbye = args["goodbye"]
        state.ended = True
        state.ended_by = "end_call"
        return {"status": "hanging_up"}
    if name == "schedule_callback":
        state.callback_time = args["when"]
        return {"status": "scheduled", "when": args["when"],
                # Reminder at the moment of decision: the first voice call wrote its goodbye as
                # plain text and never hung up (D34).
                "next": "Call end_call now and confirm the callback time inside its goodbye. "
                        "Never write a goodbye as plain text."}
    if name == "escalate_to_human":
        ticket = f"ESC-{random.randint(1000, 9999)}"
        state.escalations.append({**args, "ticket": ticket})
        # The model only sees the number already written as words. Given "1 0 1 5" it applied
        # the "write numbers as words" voice rule itself and said "ten one five" (D34).
        return {"status": "ticket_created",
                "ticket_number": say_digits(ticket.split("-")[1], state.language),
                "next": (f"Speak {language_name(state.language)}. "
                         "Tell the customer the ticket number exactly as written in ticket_number and "
                         "that the support team will contact them. Then either ask one short follow-up "
                         "about the problem, or say goodbye with end_call; say goodbye if they sound upset "
                         "or want to stop. Never describe the customer's mood to them, and never write a "
                         "goodbye as plain text.")}
    return {"error": f"unknown tool {name}"}
