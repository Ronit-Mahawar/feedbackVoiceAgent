"""Call-level state and tools, shared by the voice bot (bot.py) and the text harness
(textchat.py) so both exercise *exactly* the same conversation logic.

Tools here are control actions only (end, callback, escalate). Feedback itself is
NOT captured by tools - it is extracted from the transcript after the call (D7),
so the live agent never drifts into form-filling.
"""
import random
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from db.database import connect, get_customer, list_customers  # noqa: E402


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


@dataclass
class CallState:
    customer: dict
    outcome: str | None = None            # set by end_call
    callback_time: str | None = None      # set by schedule_callback
    escalations: list[dict] = field(default_factory=list)
    ended: bool = False
    goodbye: str | None = None
    ended_by: str | None = None           # end_call | goodbye_detector | a guard's outcome (D35)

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
            "Create a ticket for a human support agent. Use for unresolved complaints, refund/replacement "
            "requests, safety issues, or an upset customer. Afterwards tell the customer someone from the "
            "support team will contact them, give them the ticket number, and follow the `next` field "
            "of the result."
        ),
        "properties": {
            "issue": {"type": "string", "description": "One-sentence summary of the problem, in English."},
            "severity": {"type": "string", "enum": ["normal", "urgent"],
                         "description": "urgent = safety risk or very upset customer."},
        },
        "required": ["issue", "severity"],
    },
]


_DIGIT_WORDS = "zero one two three four five six seven eight nine".split()


def say_digits(number: str) -> str:
    """'1015' -> 'one zero one five', so TTS (and the model) read it digit by digit."""
    return " ".join(_DIGIT_WORDS[int(d)] for d in number)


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
                "ticket_number": say_digits(ticket.split("-")[1]),
                "next": ("Tell the customer the ticket number exactly as written in ticket_number and "
                         "that the support team will contact them. Then, if they are calm, carry on "
                         "with the feedback on a topic they haven't covered yet. If they are upset or "
                         "want to stop, call end_call with your goodbye. Never write a goodbye as "
                         "plain text.")}
    return {"error": f"unknown tool {name}"}
