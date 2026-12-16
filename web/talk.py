"""Browser calls to the agent from the dashboard's Test call page (decision.md D51, D53, D75).

Only signed-in dashboard users reach these routes (the /api router checks the Clerk login),
so strangers can't spend the Sarvam/Gemini credit. Keys stay on the servers; the browser only
gets a Daily room URL and a meeting token for this one call.

    PIPECAT_PUBLIC_KEY  Pipecat Cloud public API key (pk_...). Set = calls go to Pipecat Cloud (D51).
    PIPECAT_AGENT       the agent name from pcc-deploy.toml (default feedback-agent)
    LOCAL_BOT_URL       the local bot (agent/bot.py, e.g. http://localhost:7860). Used when there
                        is no Pipecat key; `python -m web` sets it by default (D53). The browser
                        then starts the call on that bot directly, for the customer chosen here.
    PHONE_SECRETS_KEY, PHONE_PUBLIC_HOST
                        the voice server (agent/phone.py, D74). With neither of the above, the
                        API asks it for a Daily room with the agent in it (D75).

Modes: "cloud" (Pipecat key), "local" (LOCAL_BOT_URL), "server" (the voice server), "off".
"""
import json
import os
import time
import urllib.error
import urllib.request

from fastapi import HTTPException

from telephony import vault

LINK_SECS = 60  # the voice server uses the signed request at once

START_URL = "https://api.pipecat.daily.co/v1/public/{agent}/start"
ROOM_MINUTES = 12  # a little over the bot's own 10-minute limit (pcc-deploy.toml)


def configured() -> bool:
    return bool(os.getenv("PIPECAT_PUBLIC_KEY", "").strip())


def local_bot_url() -> str:
    return os.getenv("LOCAL_BOT_URL", "").strip().rstrip("/")


def mode() -> str:
    if configured():
        return "cloud"
    if local_bot_url():
        return "local"
    return "server" if not vault.missing_settings() else "off"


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


def start_session(customer_id: str, post=_post, *, owner: str | None = None, ask=None) -> dict:
    """Ask Pipecat Cloud for a session: it creates a Daily room and starts the bot in it with
    `{"customer_id": ...}` as its body (agent/bot.py pick_customer). Or the local bot, or the
    voice server, depending on mode()."""
    key = os.getenv("PIPECAT_PUBLIC_KEY", "").strip()
    if not key:
        if local := local_bot_url():
            # The local dev runner takes the customer in /start's body (agent/bot.py pick_customer).
            # It only listens on this machine, so it's trusted like the rest of a local setup.
            return {"mode": "local", "start_url": f"{local}/start", "customer_id": customer_id}
        if mode() == "server":
            return start_on_voice_server(customer_id, owner or "", ask or _ask_voice_server)
        raise HTTPException(503, {"code": "talk_not_configured",
                                  "message": "Browser calls are off: the voice server isn't set up "
                                             "(PHONE_SECRETS_KEY and PHONE_PUBLIC_HOST on the API)."})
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
    return {"mode": "cloud", "url": res["dailyRoom"], "token": res["dailyToken"],
            "session_id": res.get("sessionId")}


# ---------- the voice server's own Daily rooms (D75) ----------

def _ask_voice_server(url: str) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=b"{}", method="POST", headers={
        "Content-Type": "application/json", "ngrok-skip-browser-warning": "1"})
    try:
        with urllib.request.urlopen(req, timeout=25) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


def start_on_voice_server(customer_id: str, owner: str, ask=_ask_voice_server) -> dict:
    """The voice server (agent/phone.py /talk/start) checks the customer again, creates a Daily
    room, starts the agent in it, and answers with the room and the browser's token. The
    request is a link signed with PHONE_SECRETS_KEY that names the customer and workspace,
    expires in a minute and works once."""
    host = vault.public_host()
    link = vault.sign({"c": customer_id, "o": owner}, "talk", LINK_SECS)
    try:
        status, body = ask(f"https://{host}/talk/start/{link}")
    except (urllib.error.URLError, TimeoutError, OSError):
        raise HTTPException(503, {"code": "voice_server_down",
                                  "message": f"Can't reach the voice server at {host}. Is it running?"}) from None
    if status == 200 and body.get("url") and body.get("token"):
        return {"mode": "server", "url": body["url"], "token": body["token"]}
    detail = body.get("detail") if isinstance(body.get("detail"), dict) else None
    if detail and detail.get("message"):
        raise HTTPException(status if 400 <= status < 600 else 502, detail)
    raise HTTPException(502, {"code": "voice_server_error",
                              "message": f"The voice server at {host} answered HTTP {status}."})
