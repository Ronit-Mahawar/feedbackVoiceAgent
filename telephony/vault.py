"""Secrets for phone calls (D74): one key, set on both the dashboard API and the voice server.

PHONE_SECRETS_KEY is 32 random bytes, base64. From it come two separate keys:
- one encrypts each business's Plivo Auth Token in the database (AES-GCM), so a copy of the
  database alone doesn't give anyone their Plivo account;
- one signs the links Plivo uses for a call (answer, audio stream, hang-up). A link names the
  workspace, the customer and the attempt, and expires. The voice server spends the audio
  link once (agent/phone.py), as in D52.

Make a key (and keep it: changing it means every business connects its number again):
    python -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

KEY_VAR = "PHONE_SECRETS_KEY"
HOST_VAR = "PHONE_PUBLIC_HOST"
MAKE_KEY = 'python -c "import base64,os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'
STREAM_SECS = 300    # time to ring and answer; the voice server spends the link when audio connects
HANGUP_SECS = 3600   # Plivo reports the hang-up after the call, up to the call's own time limit


class VaultError(Exception):
    pass


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _master() -> bytes:
    raw = os.getenv(KEY_VAR, "").strip()
    if not raw:
        raise VaultError(f"{KEY_VAR} isn't set. Make one with: {MAKE_KEY}")
    try:
        key = _unb64(raw)
    except ValueError:
        key = b""
    if len(key) != 32:
        raise VaultError(f"{KEY_VAR} must be 32 bytes in base64. Make one with: {MAKE_KEY}")
    return key


def _derive(purpose: str) -> bytes:
    return hmac.new(_master(), b"charcha phone v1:" + purpose.encode(), hashlib.sha256).digest()


def public_host() -> str:
    """The voice server's public host name, e.g. abc.ngrok-free.app or voice.example.com."""
    raw = os.getenv(HOST_VAR, "").strip()
    host = re.sub(r"^[a-z]+://", "", raw).strip("/")
    if not host or "/" in host:
        raise VaultError(f"Set {HOST_VAR} to the voice server's host, e.g. abc.ngrok-free.app "
                         "(no https://, no path).")
    return host


def missing_settings() -> list[str]:
    """What the server still needs before it can place or answer Plivo calls, in plain words."""
    out = []
    for check in (_master, public_host):
        try:
            check()
        except VaultError as e:
            out.append(str(e))
    return out


# ---------- the Plivo Auth Token at rest ----------

def encrypt(text: str) -> str:
    nonce = os.urandom(12)
    return "v1." + _b64(nonce + AESGCM(_derive("encrypt")).encrypt(nonce, text.encode(), b"plivo-token"))


def decrypt(blob: str) -> str:
    try:
        version, body = blob.split(".", 1)
        raw = _unb64(body)
        if version != "v1" or len(raw) < 13:
            raise ValueError
        return AESGCM(_derive("encrypt")).decrypt(raw[:12], raw[12:], b"plivo-token").decode()
    except (ValueError, InvalidTag):
        raise VaultError(f"Can't read the stored Plivo token: {KEY_VAR} may have changed since it "
                         "was saved. Connect the number again on the Company page.") from None


# ---------- signed links for one call ----------

def sign(data: dict, purpose: str, secs: int, now: float | None = None) -> str:
    payload = _b64(json.dumps({**data, "exp": int((now or time.time()) + secs), "n": secrets.token_hex(8)},
                              separators=(",", ":")).encode())
    return f"{payload}.{hmac.new(_derive('link:' + purpose), payload.encode(), hashlib.sha256).hexdigest()}"


def read(token: str, purpose: str, now: float | None = None) -> dict | None:
    """The link's data if it was signed here for this purpose and hasn't expired, else None.
    Spending a link once is the caller's job (it has the list of spent nonces)."""
    try:
        payload, sig = token.rsplit(".", 1)
        good = hmac.new(_derive("link:" + purpose), payload.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, sig):
            return None
        data = json.loads(_unb64(payload))
        if not isinstance(data, dict) or int(data["exp"]) < (now or time.time()):
            return None
        return data
    except (ValueError, KeyError, TypeError, VaultError):
        return None
