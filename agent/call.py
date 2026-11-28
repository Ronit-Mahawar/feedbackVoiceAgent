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
            "time (e.g. 'tomorrow 10am', 'kal shaam 6 baje'). Afterwards confirm it and end the call."
        ),
        "properties": {"when": {"type": "string"}},
        "required": ["when"],
    },
    {
        "name": "escalate_to_human",
        "description": (
            "Create a ticket for a human support agent. Use for unresolved complaints, refund/replacement "
            "requests, safety issues, or an upset customer. Afterwards tell the customer someone from the "
            "support team will contact them, and give them the ticket number."
        ),
        "properties": {
            "issue": {"type": "string", "description": "One-sentence summary of the problem, in English."},
            "severity": {"type": "string", "enum": ["normal", "urgent"],
                         "description": "urgent = safety risk or very upset customer."},
        },
        "required": ["issue", "severity"],
    },
]


def run_tool(state: CallState, name: str, args: dict) -> dict:
    """Apply a tool call to the call state and return the result the LLM sees."""
    if name == "end_call":
        state.outcome = args["reason"]
        state.goodbye = args["goodbye"]
        state.ended = True
        return {"status": "hanging_up"}
    if name == "schedule_callback":
        state.callback_time = args["when"]
        return {"status": "scheduled", "when": args["when"]}
    if name == "escalate_to_human":
        ticket = f"ESC-{random.randint(1000, 9999)}"
        state.escalations.append({**args, "ticket": ticket})
        # Spell the digits out so TTS reads "four two one seven", not "four thousand...".
        return {"status": "ticket_created", "ticket_id": ticket,
                "say_ticket_as": " ".join(ticket.split("-")[1])}
    return {"error": f"unknown tool {name}"}
