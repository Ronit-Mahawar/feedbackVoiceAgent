"""Daily rooms for browser test calls from the dashboard (decision.md D75).

The voice server creates one private room per test call, plus two meeting tokens: one for the
browser and one for the agent. Nobody without a token can join, and the room closes itself
after ROOM_SECS, throwing out whoever is still in it. Daily's REST API with the standard
library only, like plivo.py; `send` is the one function tests replace.

    DAILY_API_KEY   from the Daily dashboard, Developers page. Only on the voice server.
"""
import json
import os
import time
import urllib.error
import urllib.request

API = "https://api.daily.co/v1"
KEY_VAR = "DAILY_API_KEY"
ROOM_SECS = 12 * 60  # a little over the agent's own limit (HARD_LIMIT_SECS in agent/bot.py)


class DailyError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def api_key() -> str:
    return os.getenv(KEY_VAR, "").strip()


def send(method: str, url: str, key: str, body: dict | None = None) -> tuple[int, dict]:
    """One Daily request. Returns (HTTP status, JSON body); raises DailyError if Daily can't be reached."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.status, json.loads(res.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}
    except (urllib.error.URLError, TimeoutError):
        raise DailyError("Can't reach Daily right now. Try again in a minute.") from None


def _check(status: int, body: dict) -> dict:
    if status == 200:
        return body
    said = body.get("info") or body.get("error") or f"HTTP {status}"
    if status == 401:
        raise DailyError("Daily didn't accept DAILY_API_KEY. Copy it again from the Daily dashboard "
                         "(Developers page) into the voice server's settings.", status)
    if status == 429:
        raise DailyError("Daily is limiting requests. Try again in a minute.", status)
    if status >= 500:
        raise DailyError(f"Daily had a problem ({said}). Try again in a minute.", status)
    raise DailyError(f"Daily refused: {said}", status)


def create_room(key: str, secs: int = ROOM_SECS, now: float | None = None) -> dict:
    """A private room that ends itself after `secs`. Returns {"name", "url"}."""
    exp = int((now or time.time()) + secs)
    status, body = send("POST", f"{API}/rooms", key, {
        "privacy": "private",
        "properties": {"exp": exp, "eject_at_room_exp": True, "enable_chat": False,
                       "enable_prejoin_ui": False, "start_video_off": True},
    })
    room = _check(status, body)
    if not room.get("name") or not room.get("url"):
        raise DailyError("Daily sent no room.")
    return {"name": room["name"], "url": room["url"]}


def meeting_token(key: str, room_name: str, user_name: str, owner: bool = False,
                  secs: int = ROOM_SECS, now: float | None = None) -> str:
    """A token that lets one participant into `room_name` until it expires."""
    status, body = send("POST", f"{API}/meeting-tokens", key, {"properties": {
        "room_name": room_name, "user_name": user_name, "is_owner": owner,
        "exp": int((now or time.time()) + secs), "eject_at_token_exp": True,
        "start_video_off": True,
    }})
    token = _check(status, body).get("token")
    if not token:
        raise DailyError("Daily sent no meeting token.")
    return token
