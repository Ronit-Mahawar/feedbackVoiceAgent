"""Plivo's REST API, called with a business's own sub-account login (D74).

Standard library only (no Plivo SDK), so the dashboard API's slim image needs nothing new.
Every call goes through `send`, which the tests replace.

What Charcha does with the login: checks it and the number once when it's saved, places calls
from that number, and hangs them up (Pipecat's PlivoFrameSerializer, in agent/phone.py).
Plivo bills the business's account for the calls.
"""
import base64
import hashlib
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from xml.sax.saxutils import escape

API = "https://api.plivo.com/v1/Account/{auth_id}/"
E164 = re.compile(r"^\+[1-9]\d{7,14}$")
AUTH_ID = re.compile(r"^[A-Za-z0-9]{10,40}$")
RING_SECS = 45        # then Plivo gives up and reports "No answer"
TIME_LIMIT_SECS = 720  # a little over the agent's own limit, in case it never hangs up

LOGIN_REFUSED = ("Plivo didn't accept that Auth ID and Auth Token. Copy both again from the "
                 "sub-account's page in the Plivo console (Account > Subaccounts).")


class PlivoError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def digits(number: str) -> str:
    """Plivo writes numbers without the +: +918012345678 -> 918012345678."""
    return number.strip().lstrip("+")


def mask(number: str) -> str:
    return number[:3] + "*" * max(0, len(number) - 5) + number[-2:]


def is_main_account(auth_id: str) -> bool:
    """Main accounts' Auth IDs start with MA; sub-accounts' with SA (D74: sub-accounts only)."""
    return auth_id.upper().startswith("MA")


def send(method: str, url: str, auth_id: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    """One request to Plivo: (HTTP status, JSON body). Raises PlivoError when Plivo can't be reached."""
    headers = {"Authorization": "Basic " + base64.b64encode(f"{auth_id}:{token}".encode()).decode(),
               "Accept": "application/json"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError, ValueError):
        raise PlivoError("Can't reach Plivo right now. Try again in a minute.") from None


def _url(auth_id: str, path: str = "") -> str:
    return API.format(auth_id=urllib.parse.quote(auth_id, safe="")) + path


def check_login(auth_id: str, token: str) -> dict:
    status, body = send("GET", _url(auth_id), auth_id, token)
    if status == 401:
        raise PlivoError(LOGIN_REFUSED, status)
    if status >= 400:
        raise PlivoError(f"Plivo couldn't check the login (HTTP {status}): {body.get('error', '')}".strip(), status)
    return body


def check_number(auth_id: str, token: str, number: str) -> dict:
    status, body = send("GET", _url(auth_id, f"Number/{digits(number)}/"), auth_id, token)
    if status == 401:
        raise PlivoError(LOGIN_REFUSED, status)
    if status == 404:
        raise PlivoError(f"{number} isn't on this sub-account. In the Plivo console, open the number "
                         "and assign it to the sub-account, then save again.", status)
    if status >= 400:
        raise PlivoError(f"Plivo couldn't check the number (HTTP {status}): {body.get('error', '')}".strip(), status)
    return body


def place_call(auth_id: str, token: str, from_number: str, to_number: str,
               answer_url: str, hangup_url: str) -> str:
    """Ask Plivo to ring `to_number` from the business's number. Returns Plivo's request_uuid."""
    status, body = send("POST", _url(auth_id, "Call/"), auth_id, token, {
        "from": digits(from_number), "to": digits(to_number),
        "answer_url": answer_url, "answer_method": "POST",
        "hangup_url": hangup_url, "hangup_method": "POST",
        "ring_timeout": RING_SECS, "time_limit": TIME_LIMIT_SECS,
    })
    if status < 400:
        return str(body.get("request_uuid") or "")
    error = str(body.get("error") or "").strip()
    if status == 401:
        raise PlivoError(LOGIN_REFUSED, status)
    if status == 403:
        raise PlivoError(f"Plivo refused the call: {error or 'not allowed'}. Check in the Plivo console "
                         "that the account's KYC is approved and calling India is enabled.", status)
    if status == 429:
        raise PlivoError("Plivo is limiting calls right now. Try again in a minute.", status)
    if status >= 500:
        raise PlivoError("Plivo had a problem placing the call. Try again in a minute.", status)
    raise PlivoError(f"Plivo refused the call: {error or f'HTTP {status}'}", status)


# ---------- what Plivo sends us ----------

def stream_xml(ws_url: str) -> str:
    """Answer with two-way audio to the voice server: 8 kHz mu-law, what Pipecat's Plivo
    serializer expects. keepCallAlive: the call lasts as long as the stream."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<Response><Stream bidirectional="true" '
            'keepCallAlive="true" contentType="audio/x-mulaw;rate=8000" streamTimeout="900">'
            f"{escape(ws_url)}</Stream></Response>")


def _signed_text(url: str, params: dict[str, str]) -> str:
    """The text Plivo signs (signature V3), as in Plivo's own SDK (plivo/utils/signature_v3.py):
    the URL without its query, the query sorted, then each POST parameter's name and value in
    name order, with nothing between them."""
    parts = urllib.parse.urlsplit(url)
    base = f"{parts.scheme}://{parts.netloc}{urllib.parse.unquote(parts.path)}"
    query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
    q = "&".join(f"{k}={query[k][0]}" for k in sorted(query))
    if not params:
        return base + (f"?{q}" if q else "")
    return base + "?" + q + ("." if q else "") + "".join(f"{k}{params[k]}" for k in sorted(params))


def signature_ok(url: str, params: dict[str, str], nonce: str | None, header: str | None, token: str) -> bool:
    """True if a callback really came from Plivo: X-Plivo-Signature-V3 is the base64
    HMAC-SHA256 of the signed text and the nonce, keyed with the sub-account's Auth Token.
    The header can list several signatures, comma-separated."""
    if not (nonce and header and token):
        return False
    text = f"{_signed_text(url, params)}.{nonce}".encode()
    expected = base64.b64encode(hmac.new(token.encode(), text, hashlib.sha256).digest()).decode()
    return any(hmac.compare_digest(expected, s.strip()) for s in header.split(","))


# Why an unanswered call ended, from Plivo's hang-up callback, in plain words.
_REASONS = {
    "no answer": "No answer", "ring timeout reached": "No answer", "no_answer": "No answer",
    "no_user_response": "No answer",
    "busy line": "Busy", "user_busy": "Busy",
    "rejected": "Declined the call", "declined": "Declined the call", "call_rejected": "Declined the call",
    "unallocated number": "Number not in service", "unallocated_number": "Number not in service",
    "invalid destination address": "Number not in service", "invalid_number_format": "Number not in service",
    "destination out of service": "Number not in service",
    "machine detected": "Voicemail answered",
    "spam block": "Blocked by the network as spam",
    "canceled": "Cancelled before it was answered", "originator_cancel": "Cancelled before it was answered",
}


def hangup_reason(params: dict[str, str]) -> str | None:
    name = (params.get("HangupCauseName") or params.get("HangupCause") or "").strip()
    return _REASONS.get(name.lower(), name or None)
