"""Ring a customer's phone through Telnyx or Twilio (decision.md D52).

    uv run python agent/dial.py c005

The provider calls the customer's number. When they pick up, it streams the call audio to
agent/phone.py (running on this Mac, reachable through ngrok) and the usual agent talks.

Provider: PHONE_PROVIDER=telnyx|twilio, or by default Telnyx when TELNYX_API_KEY is set.

Needs in .env:
    PHONE_PUBLIC_HOST      the ngrok host that forwards to agent/phone.py, e.g. abc.ngrok-free.app
  Telnyx (free trial: calls only your one verified number):
    TELNYX_API_KEY         KEY... (Account Settings > API Keys); also signs the call tokens
    TELNYX_CONNECTION_ID   the Call Control application's id
    TELNYX_FROM_NUMBER     your Telnyx number, e.g. +15551234567
  Twilio:
    TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN (also signs the call tokens), TWILIO_FROM_NUMBER

Security: phone.py is on the public internet through ngrok. It only starts the agent for a
URL carrying a token signed here: it names the customer, expires in TOKEN_SECS and works
once. Anyone else who finds the ngrok address gets the connection closed before any
Sarvam/Gemini work starts.

The customer must have consented (D9): load_customer refuses otherwise. Real numbers are set
with `python -m db.set_customer`, never in data/customers.json (it's in git).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from call import NotCallable, load_customer  # noqa: E402

TWILIO_CALLS_URL = "https://api.twilio.com/2010-04-01/Accounts/{sid}/Calls.json"
TELNYX_CALLS_URL = "https://api.telnyx.com/v2/calls"
TOKEN_SECS = 300  # time to ring and answer; the token is spent when the audio connects
E164 = re.compile(r"^\+[1-9]\d{7,14}$")

# Twilio error codes people actually hit on a trial account, in plain words.
TWILIO_ERRORS = {
    20003: "Twilio rejected the Account SID / Auth Token. Check both in .env.",
    21210: "TWILIO_FROM_NUMBER isn't a number on your Twilio account.",
    21211: "Twilio says the customer's phone number is invalid.",
    21212: "TWILIO_FROM_NUMBER is not a valid phone number.",
    21215: "Calls to this country are blocked. In Twilio: Voice > Settings > Geo permissions, "
           "tick India (or the customer's country).",
    21219: "Trial accounts can only call verified numbers. In Twilio: Phone Numbers > "
           "Verified Caller IDs, add this number (its owner gets a code to confirm).",
}
TELNYX_HINT = ("Check in the Telnyx portal: the number is verified (trial accounts call only "
               "that one), the outbound voice profile allows the country (e.g. India), and the "
               "Call Control application uses that profile.")


class DialError(Exception):
    pass


def provider() -> str:
    p = os.getenv("PHONE_PROVIDER", "").strip().lower()
    if not p:
        p = "telnyx" if os.getenv("TELNYX_API_KEY", "").strip() else "twilio"
    if p not in ("telnyx", "twilio"):
        raise DialError(f"PHONE_PROVIDER={p!r}: use telnyx or twilio.")
    return p


# ---------- call tokens: signed, expiring, single-use ----------

def _key() -> bytes:
    p = provider()
    var = "TELNYX_API_KEY" if p == "telnyx" else "TWILIO_AUTH_TOKEN"
    secret = os.getenv(var, "").strip()
    if not secret:
        raise DialError(f"{var} isn't set in .env.")
    # A derived key, so the token in the URL never reveals anything about the provider secret.
    return hashlib.sha256(b"feedback-agent phone stream v1:" + secret.encode()).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def make_token(customer_id: str, now: float | None = None) -> str:
    payload = _b64(json.dumps({"c": customer_id, "exp": int((now or time.time()) + TOKEN_SECS),
                               "n": secrets.token_hex(8)}, separators=(",", ":")).encode())
    return f"{payload}.{hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest()}"


def verify_token(token: str, used: dict[str, int], now: float | None = None) -> str | None:
    """The customer id if `token` is genuine, unexpired and unused (then marks it used)."""
    now = now or time.time()
    for nonce, exp in list(used.items()):  # forget spent tokens once they'd have expired anyway
        if exp < now:
            del used[nonce]
    try:
        payload, sig = token.rsplit(".", 1)
        if not hmac.compare_digest(hmac.new(_key(), payload.encode(), hashlib.sha256).hexdigest(), sig):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        cid, exp, nonce = str(data["c"]), int(data["exp"]), str(data["n"])
    except (ValueError, KeyError, TypeError, DialError):
        return None
    if exp < now or nonce in used:
        return None
    used[nonce] = exp
    return cid


# ---------- placing the call ----------

def public_host() -> str:
    raw = os.getenv("PHONE_PUBLIC_HOST", "").strip()
    host = re.sub(r"^[a-z]+://", "", raw).strip("/")
    if not host or "/" in host:
        raise DialError("Set PHONE_PUBLIC_HOST in .env to the ngrok host, e.g. abc.ngrok-free.app "
                        "(no https://, no path).")
    return host


def stream_url(host: str, token: str) -> str:
    return f"wss://{host}/ws/{token}"


def twiml(host: str, token: str) -> str:
    return f'<Response><Connect><Stream url="{stream_url(host, token)}"/></Connect></Response>'


def mask(phone: str) -> str:
    return phone[:3] + "*" * max(0, len(phone) - 5) + phone[-2:]


def _post(url: str, headers: dict, data: bytes) -> dict:
    req = urllib.request.Request(url, data=data, method="POST", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as res:
        return json.loads(res.read())


def _phone_server_up(host: str) -> bool:
    req = urllib.request.Request(f"https://{host}/healthz",
                                 headers={"ngrok-skip-browser-warning": "1"})
    try:
        with urllib.request.urlopen(req, timeout=10) as res:
            return json.loads(res.read()).get("ok") is True
    except (urllib.error.URLError, TimeoutError, ValueError):
        return False


def _need(*names: str) -> list[str]:
    values = [os.getenv(n, "").strip() for n in names]
    if missing := [n for n, v in zip(names, values) if not v]:
        raise DialError("Set in .env first: " + ", ".join(missing))
    return values


def _error_body(e: urllib.error.HTTPError) -> dict:
    try:
        return json.loads(e.read() or b"{}")
    except ValueError:
        return {}


def _twilio_request(phone: str, host: str, token: str) -> tuple[str, dict, bytes]:
    sid, secret, from_number = _need("TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER")
    auth = base64.b64encode(f"{sid}:{secret}".encode()).decode()
    form = {"To": phone, "From": from_number, "Twiml": twiml(host, token)}
    return (TWILIO_CALLS_URL.format(sid=sid), {"Authorization": f"Basic {auth}"},
            urllib.parse.urlencode(form).encode())


def _telnyx_request(phone: str, host: str, token: str) -> tuple[str, dict, bytes]:
    key, connection, from_number = _need("TELNYX_API_KEY", "TELNYX_CONNECTION_ID", "TELNYX_FROM_NUMBER")
    body = {
        "connection_id": connection, "to": phone, "from": from_number,
        # Start streaming as soon as the call is answered: the customer's audio to us, and our
        # audio back into the call over the same WebSocket (PCMU 8 kHz, what Pipecat expects).
        "stream_url": stream_url(host, token),
        "stream_track": "inbound_track",
        "stream_bidirectional_mode": "rtp",
        "stream_bidirectional_codec": "PCMU",
        "time_limit_secs": 720,  # a little over the bot's own limit, in case it never hangs up
    }
    return (TELNYX_CALLS_URL, {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json.dumps(body).encode())


def _explain(p: str, e: urllib.error.HTTPError) -> str:
    body = _error_body(e)
    if p == "twilio":
        code = body.get("code")
        return TWILIO_ERRORS.get(code) or (f"Twilio refused the call (HTTP {e.code}, error {code}): "
                                           f"{body.get('message', '')}").strip()
    err = (body.get("errors") or [{}])[0]
    if e.code == 401:
        return "Telnyx rejected TELNYX_API_KEY. Create a new key and put it in .env."
    detail = " - ".join(x for x in (err.get("title"), err.get("detail")) if x)
    return f"Telnyx refused the call (HTTP {e.code}, code {err.get('code')}): {detail}. {TELNYX_HINT}"


def place_call(customer_id: str, post=_post, check_server=_phone_server_up) -> dict:
    p = provider()
    try:
        customer = load_customer(customer_id)  # unknown or not consented -> refuses (D9)
    except NotCallable as e:
        raise DialError(str(e)) from None
    phone = (customer.get("phone") or "").replace(" ", "")
    if not E164.match(phone):
        raise DialError(f"{customer['name']}'s phone isn't in +<country><number> form. "
                        f"Set it: uv run python -m db.set_customer {customer_id} --phone +91XXXXXXXXXX")
    host = public_host()
    build = _telnyx_request if p == "telnyx" else _twilio_request
    url, headers, data = build(phone, host, "check")  # fail on missing settings before anything else
    if not check_server(host):
        raise DialError(f"Can't reach the phone server at https://{host}/healthz. Start it "
                        "(uv run python agent/phone.py) and ngrok (ngrok http 7861), and check "
                        "PHONE_PUBLIC_HOST matches the ngrok address.")
    url, headers, data = build(phone, host, make_token(customer_id))
    try:
        res = post(url, headers, data)
    except urllib.error.HTTPError as e:
        raise DialError(_explain(p, e)) from None
    except (urllib.error.URLError, TimeoutError):
        raise DialError(f"Can't reach {p.title()}.") from None
    if p == "telnyx":
        d = res.get("data") or {}
        call_id, status = d.get("call_control_id"), "dialing" if d.get("is_alive", True) else "ended"
    else:
        call_id, status = res.get("sid"), res.get("status")
    return {"provider": p, "call_id": call_id, "status": status, "to": mask(phone),
            "customer": customer["name"]}


def main(argv: list[str]) -> int:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    if len(argv) != 1 or argv[0].startswith("-"):
        print("usage: uv run python agent/dial.py <customer_id>   e.g. c005", file=sys.stderr)
        return 2
    try:
        r = place_call(argv[0])
    except DialError as e:
        print(f"Not calling: {e}", file=sys.stderr)
        return 1
    print(f"Ringing {r['customer']} at {r['to']} via {r['provider'].title()} ({r['status']}).")
    print("Pick up; the agent starts talking. Watch agent/phone.py's output for the call.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
