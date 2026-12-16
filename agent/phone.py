"""Phone-call server: Plivo calls placed from the dashboard (D74), and Telnyx or Twilio calls
placed from the terminal (D52).

    uv run python agent/phone.py     # http://127.0.0.1:7861 (PHONE_PORT to change)
    ngrok http 7861                  # in another terminal; put its host in PHONE_PUBLIC_HOST

Plivo (D74): a business connects its own Plivo sub-account on the Company page, and "Call" on
the Customers page asks Plivo to ring the customer. When they answer, Plivo fetches
/plivo/answer/<link>; this server answers with Stream XML pointing at /ws/<link>, and Plivo
streams the call audio there. The link is signed by the dashboard API (telephony/vault.py,
PHONE_SECRETS_KEY on both), names the workspace, customer and attempt, expires, and opens
the audio stream once. Plivo's callbacks must also carry its signature, made with that
business's Auth Token. /plivo/hangup/<link> records how the call ended (busy, no answer...).

Telnyx and Twilio (D52): `uv run python agent/dial.py c005` rings the customer.

Why not the Pipecat dev runner (agent/bot.py on :7860)? The runner always opens every route,
including the browser-call endpoint and /start, which hands out connection tokens to anyone.
Exposed through ngrok, a stranger could start sessions on your Sarvam/Gemini credit. This
server has only /healthz, /ws/<token>, the two Plivo callbacks, and /telnyx/events, where
Telnyx posts call events (logged, never acted on).
"""
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot as agent_bot  # noqa: E402  agent/bot.py; loads .env and has run_bot()
import dial  # noqa: E402
from call import NotCallable, load_customer  # noqa: E402
from db import database as db  # noqa: E402  (ROOT is on sys.path via call.py)
from fastapi import FastAPI, Request, Response, WebSocket  # noqa: E402
from loguru import logger  # noqa: E402
from pipecat.runner.types import WebSocketRunnerArguments  # noqa: E402
from pipecat.runner.utils import create_transport, parse_telephony_websocket  # noqa: E402
from telephony import plivo, vault  # noqa: E402

HOST = "127.0.0.1"  # ngrok connects locally; nothing else on the network needs this port
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
_used_tokens: dict[str, int] = {}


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
    await agent_bot.run_bot(transport, customer, handle_sigint=False, channel="plivo")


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
        print("Cannot start - nothing to answer. For Plivo calls from the dashboard (D74):\n  "
              + "\n  ".join(plivo_missing)
              + "\nOr for terminal calls (D52), set TWILIO_* or TELNYX_* in .env.", file=sys.stderr)
        return 1
    port = int(os.getenv("PHONE_PORT", "7861"))
    ways = ([] if plivo_missing else ["Plivo calls from the dashboard"]) + \
           ([f"{terminal.title()} calls from agent/dial.py"] if terminal else [])
    print(f"Phone server on http://{HOST}:{port}: {', '.join(ways)}. Next: ngrok http {port}, "
          "and PHONE_PUBLIC_HOST set to its host.")
    uvicorn.run(app, host=HOST, port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
