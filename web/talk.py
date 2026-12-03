"""Browser calls to the agent on Pipecat Cloud, from the dashboard's Talk page (decision.md D51).

Only signed-in dashboard users reach these routes (the /api router checks the Clerk login),
so strangers can't spend the Sarvam/Gemini credit. The Pipecat key stays on the server; the
browser only gets a Daily room URL and a meeting token for this one call.

    PIPECAT_PUBLIC_KEY  Pipecat Cloud public API key (pk_...). Unset = Talk is turned off.
    PIPECAT_AGENT       the agent name from pcc-deploy.toml (default feedback-agent)
"""
import json
import os
import time
import urllib.error
import urllib.request

from fastapi import HTTPException

START_URL = "https://api.pipecat.daily.co/v1/public/{agent}/start"
ROOM_MINUTES = 12  # a little over the bot's own 10-minute limit (pcc-deploy.toml)


def configured() -> bool:
    return bool(os.getenv("PIPECAT_PUBLIC_KEY", "").strip())


def callable_customers(customers: list[dict]) -> list[dict]:
    """Customers the agent may call: consented ones only (D9), as agent/call.py enforces."""
    return [{"id": c["id"], "name": c["name"], "product": c.get("product"),
             "campaign_id": c.get("campaign_id")}
            for c in customers if c.get("consented")]


def _post(url: str, key: str, payload: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read())


def start_session(customer_id: str, post=_post) -> dict:
    """Ask Pipecat Cloud for a session: it creates a Daily room and starts the bot in it with
    `{"customer_id": ...}` as its body (agent/bot.py pick_customer)."""
    key = os.getenv("PIPECAT_PUBLIC_KEY", "").strip()
    if not key:
        raise HTTPException(503, {"code": "talk_not_configured",
                                  "message": "Browser calls are off: set PIPECAT_PUBLIC_KEY on the API."})
    agent = os.getenv("PIPECAT_AGENT", "feedback-agent").strip()
    payload = {
        "createDailyRoom": True,
        # The room closes itself even if the browser tab is left open.
        "dailyRoomProperties": {"exp": int(time.time()) + ROOM_MINUTES * 60, "eject_at_room_exp": True},
        "body": {"customer_id": customer_id},
    }
    try:
        res = post(START_URL.format(agent=agent), key, payload)
    except urllib.error.HTTPError as e:
        busy = e.code in (409, 429)
        raise HTTPException(503 if busy else 502, {
            "code": "agent_busy" if busy else "pipecat_error",
            "message": ("The agent is starting up or at capacity. Try again in a few seconds."
                        if busy else f"Pipecat Cloud refused the call (HTTP {e.code})."),
        }) from None
    except (urllib.error.URLError, TimeoutError):
        raise HTTPException(502, {"code": "pipecat_unreachable",
                                  "message": "Can't reach Pipecat Cloud."}) from None
    if not res.get("dailyRoom") or not res.get("dailyToken"):
        raise HTTPException(502, {"code": "pipecat_error", "message": "Pipecat Cloud sent no room."})
    return {"url": res["dailyRoom"], "token": res["dailyToken"], "session_id": res.get("sessionId")}
