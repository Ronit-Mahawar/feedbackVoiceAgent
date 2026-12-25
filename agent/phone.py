"""Voice server: Plivo calls placed from the dashboard (D74), browser test calls through Daily
(D75), and Telnyx or Twilio calls placed from the terminal (D52).

    uv run python agent/phone.py     # http://127.0.0.1:7861 (PHONE_PORT to change)
    ngrok http 7861                  # in another terminal; put its host in PHONE_PUBLIC_HOST

Deployed (D75), it runs in Docker on a server in Mumbai behind Caddy, which serves HTTPS on
PHONE_PUBLIC_HOST; PHONE_BIND=0.0.0.0 lets Caddy's container reach it (deploy/voice/).

Plivo (D74): a business connects its own Plivo sub-account on the Company page, and "Call" on
the Customers page asks Plivo to ring the customer. When they answer, Plivo fetches
/plivo/answer/<link>; this server answers with Stream XML pointing at /ws/<link>, and Plivo
streams the call audio there. The link is signed by the dashboard API (telephony/vault.py,
PHONE_SECRETS_KEY on both), names the workspace, customer and attempt, expires, and opens
the audio stream once. Plivo's callbacks must also carry its signature, made with that
business's Auth Token. /plivo/hangup/<link> records how the call ended (busy, no answer...).

Browser test calls (D75): the dashboard API posts a signed one-time link to /talk/start/<link>
(same PHONE_SECRETS_KEY). This server checks the customer again, creates a private Daily room
with a token for the browser and one for the agent (DAILY_API_KEY, only here), starts the agent
in it, and answers with the room and the browser's token. At most MAX_CALLS calls at once.

Telnyx and Twilio (D52): `uv run python agent/dial.py c005` rings the customer.

Why not the Pipecat dev runner (agent/bot.py on :7860)? The runner always opens every route,
including the browser-call endpoint and /start, which hands out connection tokens to anyone.
Exposed through ngrok, a stranger could start sessions on your Sarvam/Gemini credit. This
server has only /healthz, /ws/<token>, the two Plivo callbacks, /talk/start/<link>, and
/telnyx/events, where Telnyx posts call events (logged, never acted on).
"""
import asyncio
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot as agent_bot  # noqa: E402  agent/bot.py; loads .env and has run_bot()
import dial  # noqa: E402
from call import NotCallable, load_customer  # noqa: E402
from db import database as db  # noqa: E402  (ROOT is on sys.path via call.py)
from fastapi import FastAPI, Request, Response, WebSocket  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from loguru import logger  # noqa: E402
from pipecat.runner.types import DailyRunnerArguments, WebSocketRunnerArguments  # noqa: E402
from pipecat.runner.utils import create_transport, parse_telephony_websocket  # noqa: E402
from telephony import daily, plivo, vault  # noqa: E402

# Locally ngrok connects on this machine, so nothing else on the network needs the port. In
# Docker (D75), PHONE_BIND=0.0.0.0 lets Caddy's container reach it; only Caddy publishes ports.
HOST = os.getenv("PHONE_BIND", "127.0.0.1").strip() or "127.0.0.1"
MAX_CALLS = int(os.getenv("MAX_CALLS", "3"))  # calls at once, phone and browser; browser calls wait above it
JOIN_SECS = 90  # a browser test call whose browser never joins the room is given up after this
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_used_tokens: dict[str, int] = {}
_active = {"calls": 0}
_background: set[asyncio.Task] = set()  # browser calls run after /talk/start has answered


@contextmanager
def _call_slot():
    """Counts the calls in progress, for MAX_CALLS."""
    _active["calls"] += 1
    try:
        yield
    finally:
        _active["calls"] -= 1


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.post("/telnyx/events")
async def telnyx_events(request: Request):
    """The Call Control application's webhook. Telnyx wants a 2xx; the call itself is driven by
    the stream, so events are only logged (call answered, hung up...)."""
    try:
        event = (await request.json()).get("data", {}).get("event_type", "?")
    except ValueError:
        event = "?"
    logger.info(f"Telnyx event: {event}")
    return {"ok": True}


# ---------- Plivo, through each business's own sub-account (D74) ----------

def _plivo_account(owner: str) -> tuple[dict, str] | None:
    """The workspace's Plivo sub-account and its decrypted Auth Token, or None."""
    with db.connect(read_only=True) as conn:
        account = db.get_phone_account(conn, owner)
    if account is None:
        return None
    try:
        return account, vault.decrypt(account["auth_token"])
    except vault.VaultError as e:
        logger.warning(f"Plivo call refused: {e}")
        return None


async def _from_plivo(request: Request, path: str, token: str) -> dict[str, str] | None:
    """The callback's parameters if its signature matches the business's Auth Token. The URL
    Plivo signed is the one the API gave it, on the public host, not what this server sees
    behind ngrok or a proxy."""
    form = await request.form()
    params = {k: v for k, v in form.items() if isinstance(v, str)}
    try:
        url = f"https://{vault.public_host()}{path}"
    except vault.VaultError:
        return None
    if plivo.signature_ok(url, params, request.headers.get("x-plivo-signature-v3-nonce"),
                          request.headers.get("x-plivo-signature-v3"), token):
        return params
    logger.warning(f"Plivo callback refused: its signature doesn't match the sub-account's Auth Token ({path.split('/')[2]})")
    return None


@app.post("/plivo/answer/{link}")
async def plivo_answer(request: Request, link: str):
    """The customer picked up: tell Plivo to stream the call's audio to /ws/<the same link>."""
    data = vault.read(link, "stream")
    found = _plivo_account(str(data["o"])) if data else None
    if not data or not found:
        return Response(status_code=403)
    params = await _from_plivo(request, f"/plivo/answer/{link}", found[1])
    if params is None:
        return Response(status_code=403)
    with db.connect() as conn:
        db.update_dial_attempt(conn, str(data["a"]), status="answered", call_uuid=params.get("CallUUID"))
    return Response(plivo.stream_xml(f"wss://{vault.public_host()}/ws/{link}"), media_type="application/xml")


@app.post("/plivo/hangup/{link}")
async def plivo_hangup(request: Request, link: str):
    """How the call ended: after a conversation, or why it never connected (busy, no answer...)."""
    data = vault.read(link, "hangup")
    found = _plivo_account(str(data["o"])) if data else None
    if not data or not found:
        return Response(status_code=403)
    params = await _from_plivo(request, f"/plivo/hangup/{link}", found[1])
    if params is None:
        return Response(status_code=403)
    with db.connect() as conn:
        attempt = db.get_dial_attempt(conn, str(data["a"]))
        if attempt:
            talked = attempt["status"] == "answered"
            db.update_dial_attempt(conn, attempt["id"], status="ended" if talked else "failed",
                                   reason=None if talked else (plivo.hangup_reason(params) or "Not answered"),
                                   call_uuid=params.get("CallUUID") or attempt.get("call_uuid"))
    return {"ok": True}


def _spend(data: dict | None) -> dict | None:
    """A Plivo audio link opens one stream, like D52's tokens (same list of spent nonces)."""
    now = time.time()
    for nonce, exp in list(_used_tokens.items()):
        if exp < now:
            del _used_tokens[nonce]
    if not data or data.get("n") in _used_tokens:
        return None
    _used_tokens[str(data["n"])] = int(data["exp"])
    return data


async def plivo_transport(websocket: WebSocket, auth_id: str, auth_token: str):
    """Reads Plivo's "start" message and builds the transport with Pipecat's Plivo serializer,
    given this business's login (create_transport would read one login from the environment),
    so the agent hangs up through their account when the call is over."""
    from pipecat.serializers.plivo import PlivoFrameSerializer
    from pipecat.transports.websocket.fastapi import FastAPIWebsocketTransport
    kind, call = await parse_telephony_websocket(websocket)
    if kind != "plivo":
        raise ValueError(f"expected a Plivo stream, got {kind!r}")
    params = agent_bot.transport_params["plivo"]()
    params.add_wav_header = False
    params.serializer = PlivoFrameSerializer(stream_id=call["stream_id"], call_id=call["call_id"],
                                             auth_id=auth_id, auth_token=auth_token)
    return FastAPIWebsocketTransport(websocket=websocket, params=params)


async def _plivo_stream(websocket: WebSocket, data: dict) -> None:
    customer_id, owner = str(data["c"]), str(data["o"])
    try:
        customer = load_customer(customer_id)  # consent may have been withdrawn since dialing
    except NotCallable as e:
        logger.warning(f"Plivo stream refused: {e}")
        await websocket.close(code=4003)
        return
    with db.connect(read_only=True) as conn:
        _, who = db.customer_owner(conn, customer_id)
    found = _plivo_account(owner) if who == owner else None
    if found is None:
        logger.warning("Plivo stream refused: the customer or the Plivo account isn't this workspace's")
        await websocket.close(code=4003)
        return
    account, auth_token = found
    await websocket.accept()
    try:
        transport = await plivo_transport(websocket, account["auth_id"], auth_token)
    except Exception as e:  # not a Plivo stream, or it closed before saying who it is
        logger.warning(f"Plivo stream refused: {e}")
        await websocket.close()
        return
    with _call_slot():
        await agent_bot.run_bot(transport, customer, handle_sigint=False, channel="plivo")


# ---------- browser test calls through Daily (D75) ----------

def _refuse(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, "message": message}}, status_code=status)


@app.post("/talk/start/{link}")
async def talk_start(link: str):
    """Called by the dashboard API (web/talk.py) with a link it signed for this customer and
    workspace. Answers with a Daily room and the browser's token; the agent joins it too."""
    data = _spend(vault.read(link, "talk"))
    if not data:
        return _refuse(403, "bad_link", "The call request expired or was already used. Try again.")
    customer_id, owner = str(data["c"]), str(data["o"])
    try:
        customer = load_customer(customer_id)
    except NotCallable as e:
        return _refuse(400, "not_consented", str(e))
    with db.connect(read_only=True) as conn:
        _, who = db.customer_owner(conn, customer_id)
    if who != owner:
        return _refuse(403, "not_yours", "That customer isn't in your workspace.")
    key = daily.api_key()
    if not key:
        return _refuse(503, "daily_not_set", "Browser calls are off: DAILY_API_KEY isn't set on the voice server.")
    if _active["calls"] >= MAX_CALLS:
        return _refuse(503, "agent_busy", f"The agent is already on {_active['calls']} calls. "
                                          "Try again in a minute.")
    _active["calls"] += 1  # held from now, so two calls starting together can't both pass the limit
    try:  # off the event loop: other calls' audio keeps flowing meanwhile
        room = await asyncio.to_thread(daily.create_room, key)
        browser = await asyncio.to_thread(daily.meeting_token, key, room["name"], "You")
        agent = await asyncio.to_thread(daily.meeting_token, key, room["name"], "Agent", True)
    except daily.DailyError as e:
        _active["calls"] -= 1
        return _refuse(502, "daily", str(e))
    task = asyncio.create_task(_run_talk(room["url"], agent, customer, held=True))
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"url": room["url"], "token": browser}


async def _run_talk(room_url: str, token: str, customer: dict, held: bool = False) -> None:
    """The agent's side of a browser test call. `held`: /talk/start already counted this call."""
    if held:
        _active["calls"] -= 1  # _call_slot counts it again, at once
    with _call_slot():
        try:
            args = DailyRunnerArguments(room_url=room_url, token=token, body={"customer_id": customer["id"]})
            transport = await create_transport(args, agent_bot.transport_params)
            joined = asyncio.Event()

            @transport.event_handler("on_client_connected")
            async def _joined(*_args):
                joined.set()

            run = asyncio.create_task(agent_bot.run_bot(transport, customer, handle_sigint=False,
                                                        channel="daily"))
            waiting = asyncio.create_task(joined.wait())
            await asyncio.wait({run, waiting}, timeout=JOIN_SECS, return_when=asyncio.FIRST_COMPLETED)
            waiting.cancel()
            if not joined.is_set() and not run.done():
                logger.warning(f"Nobody joined the test call for {customer['id']} in {JOIN_SECS} s; leaving")
                run.cancel()
            await asyncio.gather(run, return_exceptions=True)
        except Exception:  # never take the server down over one test call
            logger.exception("Browser test call failed")


# ---------- the audio stream ----------

@app.websocket("/ws/{token}")
async def phone_stream(websocket: WebSocket, token: str):
    if data := _spend(vault.read(token, "stream")):
        await _plivo_stream(websocket, data)
        return
    customer_id = dial.verify_token(token, _used_tokens)
    if customer_id is None:
        logger.warning("Phone stream rejected: bad, expired or reused token")
        await websocket.close(code=4003)
        return
    try:
        customer = load_customer(customer_id)  # consent may have been withdrawn since dialing
    except NotCallable as e:
        logger.warning(f"Phone stream rejected: {e}")
        await websocket.close(code=4003)
        return
    await websocket.accept()
    runner_args = WebSocketRunnerArguments(websocket=websocket, body={"customer_id": customer_id})
    # Reads the provider's "start" message, then builds the transport with its serializer;
    # create_transport also records which provider it was in runner_args.transport_type.
    transport = await create_transport(runner_args, agent_bot.transport_params)
    with _call_slot():
        await agent_bot.run_bot(transport, customer, handle_sigint=False,
                                channel=runner_args.transport_type or "phone")


def _terminal_provider() -> str | None:
    """Telnyx or Twilio for agent/dial.py (D52), when its keys are in .env."""
    try:
        p = dial.provider()
    except dial.DialError:
        return None
    need = ("TELNYX_API_KEY",) if p == "telnyx" else ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN")
    return p if all(os.getenv(v, "").strip() for v in need) else None


def main() -> int:
    import uvicorn
    if missing := agent_bot.check_env():
        print("Cannot start - set these in .env first:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    plivo_missing = vault.missing_settings()
    terminal = _terminal_provider()
    if plivo_missing and not terminal:
        print("Cannot start - nothing to answer. For Plivo calls and browser test calls from the "
              "dashboard (D74, D75):\n  " + "\n  ".join(plivo_missing)
              + "\nOr for terminal calls (D52), set TWILIO_* or TELNYX_* in .env.", file=sys.stderr)
        return 1
    port = int(os.getenv("PHONE_PORT", "7861"))
    ways = ([] if plivo_missing else ["Plivo calls from the dashboard"]) + \
           ([] if plivo_missing or not daily.api_key() else ["browser test calls through Daily"]) + \
           ([f"{terminal.title()} calls from agent/dial.py"] if terminal else [])
    where = ("Caddy serves it on https://" + vault.public_host() if HOST != "127.0.0.1" and not plivo_missing
             else f"Next: ngrok http {port}, and PHONE_PUBLIC_HOST set to its host.")
    print(f"Voice server on http://{HOST}:{port}: {', '.join(ways)}, up to {MAX_CALLS} calls at once. {where}")
    uvicorn.run(app, host=HOST, port=port, proxy_headers=True, forwarded_allow_ips="*")
    return 0


if __name__ == "__main__":
    sys.exit(main())
