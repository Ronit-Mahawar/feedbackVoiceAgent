"""Phone-call server for Telnyx and Twilio (decision.md D52).

    uv run python agent/phone.py     # http://127.0.0.1:7861 (PHONE_PORT to change)
    ngrok http 7861                  # in another terminal; put its host in PHONE_PUBLIC_HOST
    uv run python agent/dial.py c005 # rings the customer

Why not the Pipecat dev runner (agent/bot.py on :7860)? The runner always opens every route,
including the browser-call endpoint and /start, which hands out connection tokens to anyone.
Exposed through ngrok, a stranger could start sessions on your Sarvam/Gemini credit. This
server has three routes: /healthz; /ws/<token> for the provider's audio stream, where the
token must come from agent/dial.py (signed, expiring, single-use, names the customer); and
/telnyx/events, where Telnyx posts call events (logged, never acted on).
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot as agent_bot  # noqa: E402  agent/bot.py; loads .env and has run_bot()
import dial  # noqa: E402
from call import NotCallable, load_customer  # noqa: E402
from fastapi import FastAPI, Request, WebSocket  # noqa: E402
from loguru import logger  # noqa: E402
from pipecat.runner.types import WebSocketRunnerArguments  # noqa: E402
from pipecat.runner.utils import create_transport  # noqa: E402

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


@app.websocket("/ws/{token}")
async def phone_stream(websocket: WebSocket, token: str):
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


def main() -> int:
    import uvicorn
    if missing := agent_bot.check_env():
        print("Cannot start - set these in .env first:\n  " + "\n  ".join(missing), file=sys.stderr)
        return 1
    try:
        p = dial.provider()
    except dial.DialError as e:
        print(f"Cannot start - {e}", file=sys.stderr)
        return 1
    for var in (("TELNYX_API_KEY",) if p == "telnyx" else ("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN")):
        if not os.getenv(var, "").strip():
            print(f"Cannot start - set {var} in .env ({p.title()} console).", file=sys.stderr)
            return 1
    port = int(os.getenv("PHONE_PORT", "7861"))
    print(f"Phone server ({p.title()}) on http://{HOST}:{port}. Next: ngrok http {port}, "
          "then uv run python agent/dial.py <customer_id>")
    uvicorn.run(app, host=HOST, port=port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
