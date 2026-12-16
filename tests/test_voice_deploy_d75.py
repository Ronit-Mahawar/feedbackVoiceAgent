"""D75: the voice server on a Mumbai VM. Browser test calls through Daily rooms it creates, the
deploy files, and moving the database. Daily and the voice pipeline are faked; the signed
links are real. The database move runs against Postgres when TEST_DATABASE_URL is set."""
import asyncio
import base64
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from db import database as db  # noqa: E402
from db import move_postgres  # noqa: E402
from telephony import daily, vault  # noqa: E402
from tests.test_api_auth import api, h, token  # noqa: E402,F401  (fixtures)
from web import talk  # noqa: E402

KEY = base64.urlsafe_b64encode(b"k" * 32).decode()
HOST = "voice.example.com"
OWNER = "owner@example.com"


@pytest.fixture()
def keys(monkeypatch):
    monkeypatch.setenv("PHONE_SECRETS_KEY", KEY)
    monkeypatch.setenv("PHONE_PUBLIC_HOST", HOST)
    for var in ("PIPECAT_PUBLIC_KEY", "LOCAL_BOT_URL"):
        monkeypatch.delenv(var, raising=False)


class FakeDaily:
    def __init__(self):
        self.requests: list[dict] = []
        self.reply: tuple[int, dict] | None = None

    def __call__(self, method, url, key, body=None):
        self.requests.append({"method": method, "url": url, "key": key, "body": body})
        if self.reply:
            return self.reply
        if url.endswith("/rooms"):
            return 200, {"name": "r1", "url": "https://acme.daily.co/r1"}
        return 200, {"token": f"tok-{body['properties']['user_name']}"}


@pytest.fixture()
def fake_daily(monkeypatch):
    fake = FakeDaily()
    monkeypatch.setattr(daily, "send", fake)
    return fake


# ---------- Daily rooms ----------

def test_rooms_are_private_and_close_themselves(fake_daily):
    room = daily.create_room("dk", now=1000)
    assert room == {"name": "r1", "url": "https://acme.daily.co/r1"}
    r = fake_daily.requests[-1]
    assert r["url"] == "https://api.daily.co/v1/rooms" and r["key"] == "dk"
    assert r["body"]["privacy"] == "private"
    assert r["body"]["properties"]["exp"] == 1000 + daily.ROOM_SECS
    assert r["body"]["properties"]["eject_at_room_exp"] is True
    assert daily.meeting_token("dk", "r1", "You", now=1000) == "tok-You"
    props = fake_daily.requests[-1]["body"]["properties"]
    assert props["room_name"] == "r1" and props["is_owner"] is False and props["exp"] == 1000 + daily.ROOM_SECS


@pytest.mark.parametrize("status,words", [
    (401, "didn't accept DAILY_API_KEY"), (429, "limiting"), (500, "had a problem"), (400, "bad room")])
def test_daily_refusals_in_plain_words(fake_daily, status, words):
    fake_daily.reply = (status, {"error": "invalid-request-error", "info": "bad room"})
    with pytest.raises(daily.DailyError, match=words):
        daily.create_room("dk")


# ---------- the dashboard API asks the voice server ----------

def test_test_calls_go_to_the_voice_server_when_it_is_set_up(keys, monkeypatch):
    assert talk.mode() == "server"
    monkeypatch.setenv("LOCAL_BOT_URL", "http://localhost:7860")
    assert talk.mode() == "local"  # `python -m web` on this Mac keeps using the local bot
    monkeypatch.setenv("PIPECAT_PUBLIC_KEY", "pk_test")
    assert talk.mode() == "cloud"
    for var in ("PIPECAT_PUBLIC_KEY", "LOCAL_BOT_URL", "PHONE_SECRETS_KEY"):
        monkeypatch.delenv(var)
    assert talk.mode() == "off"


def test_the_api_signs_a_one_time_request_for_this_customer(keys):
    asked = []

    def ask(url):
        asked.append(url)
        return 200, {"url": "https://acme.daily.co/r1", "token": "tok-You"}

    room = talk.start_on_voice_server("c005", OWNER, ask)
    assert room == {"mode": "server", "url": "https://acme.daily.co/r1", "token": "tok-You"}
    link = asked[0].removeprefix(f"https://{HOST}/talk/start/")
    data = vault.read(link, "talk")
    assert (data["c"], data["o"]) == ("c005", OWNER)
    assert vault.read(link, "stream") is None  # can't open a phone stream
    assert data["exp"] <= vault.time.time() + talk.LINK_SECS


def test_voice_server_refusals_reach_the_page(keys):
    busy = lambda url: (503, {"detail": {"code": "agent_busy", "message": "The agent is already on 3 calls."}})  # noqa: E731
    with pytest.raises(talk.HTTPException) as e:
        talk.start_on_voice_server("c005", OWNER, busy)
    assert e.value.status_code == 503 and e.value.detail["code"] == "agent_busy"

    def down(url):
        raise OSError("connection refused")
    with pytest.raises(talk.HTTPException) as e:
        talk.start_on_voice_server("c005", OWNER, down)
    assert e.value.status_code == 503 and HOST in e.value.detail["message"]
    with pytest.raises(talk.HTTPException) as e:
        talk.start_on_voice_server("c005", OWNER, lambda url: (500, {}))
    assert e.value.status_code == 502


def test_start_call_from_the_dashboard_names_the_workspace(api, h, keys, monkeypatch):
    seen = {}

    def fake(customer_id, owner, ask=None):
        seen.update(customer=customer_id, owner=owner)
        return {"mode": "server", "url": "https://acme.daily.co/r1", "token": "t"}

    monkeypatch.setattr(talk, "start_on_voice_server", fake)
    info = api.get("/api/talk", headers=h).json()
    assert info["mode"] == "server" and info["configured"] is True
    cid = info["customers"][0]["id"]
    r = api.post("/api/talk/start", headers=h, json={"customer_id": cid})
    assert r.status_code == 200 and r.json()["mode"] == "server"
    assert seen == {"customer": cid, "owner": OWNER}


# ---------- the voice server's /talk/start ----------

@pytest.fixture()
def voice(tmp_path, monkeypatch, keys, fake_daily):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("DAILY_API_KEY", "dk")
    saved = dict(os.environ)  # agent/bot.py loads .env with override=True on import
    try:
        import phone as phone_mod
    finally:
        os.environ.clear()
        os.environ.update(saved)
    with db.connect() as conn:  # seeds the sample customers; c005 consents, c004 doesn't
        db.assign_unowned(conn, OWNER)
    started = []

    async def fake_run_talk(room_url, token, customer, held=False):
        started.append({"room": room_url, "token": token, "customer": customer["id"], "held": held})
        phone_mod._active["calls"] -= held

    monkeypatch.setattr(phone_mod, "_run_talk", fake_run_talk)
    phone_mod._used_tokens.clear()
    phone_mod._active["calls"] = 0
    from fastapi.testclient import TestClient
    return TestClient(phone_mod.app), phone_mod, started


def _link(customer="c005", owner=OWNER):
    return vault.sign({"c": customer, "o": owner}, "talk", 60)


def test_a_test_call_gets_a_room_and_the_agent_joins_it(voice, fake_daily):
    client, _, started = voice
    link = _link()
    r = client.post(f"/talk/start/{link}")
    assert r.status_code == 200
    assert r.json() == {"url": "https://acme.daily.co/r1", "token": "tok-You"}
    assert started == [{"room": "https://acme.daily.co/r1", "token": "tok-Agent", "customer": "c005", "held": True}]
    owners = [q["body"]["properties"]["is_owner"] for q in fake_daily.requests if q["url"].endswith("tokens")]
    assert owners == [False, True]  # the browser isn't the room's owner; the agent is
    again = client.post(f"/talk/start/{link}")
    assert again.status_code == 403 and again.json()["detail"]["code"] == "bad_link"  # once only


def test_the_voice_server_refuses_before_making_a_room(voice, fake_daily, monkeypatch):
    client, phone_mod, started = voice
    assert client.post("/talk/start/garbage").status_code == 403
    assert client.post(f"/talk/start/{vault.sign({'c': 'c005', 'o': OWNER}, 'stream', 60)}").status_code == 403
    r = client.post(f"/talk/start/{_link(owner='other@example.com')}")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_yours"
    r = client.post(f"/talk/start/{_link('c004')}")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "not_consented"
    phone_mod._active["calls"] = phone_mod.MAX_CALLS
    r = client.post(f"/talk/start/{_link()}")
    assert r.status_code == 503 and r.json()["detail"]["code"] == "agent_busy"
    phone_mod._active["calls"] = 0
    monkeypatch.delenv("DAILY_API_KEY")
    r = client.post(f"/talk/start/{_link()}")
    assert r.status_code == 503 and "DAILY_API_KEY" in r.json()["detail"]["message"]
    assert fake_daily.requests == [] and started == []


def test_a_daily_refusal_is_explained(voice, fake_daily):
    client, _, started = voice
    fake_daily.reply = (401, {"error": "authentication-error"})
    r = client.post(f"/talk/start/{_link()}")
    assert r.status_code == 502 and "DAILY_API_KEY" in r.json()["detail"]["message"]
    assert started == [] and voice[1]._active["calls"] == 0  # the slot it held is given back


class FakeTransport:
    def __init__(self):
        self.handlers = {}

    def event_handler(self, name):
        def add(fn):
            self.handlers.setdefault(name, []).append(fn)
            return fn
        return add


def _run_talk_with(phone_mod, monkeypatch, joins: bool, held: bool = False):
    transport = FakeTransport()
    ran = {}

    async def fake_create(args, params):
        ran.update(room=args.room_url, token=args.token, body=args.body)
        return transport

    async def fake_run_bot(t, customer, handle_sigint, channel):
        ran.update(channel=channel, calls=phone_mod._active["calls"])
        if joins:
            for fn in transport.handlers["on_client_connected"]:
                await fn(t, {})
            return
        await asyncio.sleep(60)  # nobody comes

    monkeypatch.setattr(phone_mod, "create_transport", fake_create)
    monkeypatch.setattr(phone_mod.agent_bot, "run_bot", fake_run_bot)
    monkeypatch.setattr(phone_mod, "JOIN_SECS", 0.05)
    asyncio.run(phone_mod._run_talk("https://acme.daily.co/r1", "tok-Agent", {"id": "c005", "name": "Ronit"},
                                    held=held))
    return ran


def test_the_agent_runs_in_the_room_and_counts_as_a_call(tmp_path, monkeypatch, keys):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
    import phone as phone_mod
    monkeypatch.setattr(phone_mod, "_active", {"calls": 0})
    ran = _run_talk_with(phone_mod, monkeypatch, joins=True)
    assert ran == {"room": "https://acme.daily.co/r1", "token": "tok-Agent", "body": {"customer_id": "c005"},
                   "channel": "daily", "calls": 1}
    assert phone_mod._active["calls"] == 0
    ran = _run_talk_with(phone_mod, monkeypatch, joins=False)  # given up after JOIN_SECS, not 60 s
    assert ran["channel"] == "daily" and phone_mod._active["calls"] == 0
    phone_mod._active["calls"] = 1  # held by /talk/start: counted once, not twice
    ran = _run_talk_with(phone_mod, monkeypatch, joins=True, held=True)
    assert ran["calls"] == 1 and phone_mod._active["calls"] == 0


def test_the_voice_server_listens_on_this_machine_unless_told(monkeypatch):
    import phone as phone_mod
    assert phone_mod.HOST == "127.0.0.1" or os.getenv("PHONE_BIND")
    assert re.search(r'os\.getenv\("PHONE_BIND"', (ROOT / "agent/phone.py").read_text())


# ---------- the deploy files ----------

def test_voice_image_holds_only_what_the_server_runs():
    df = (ROOT / "Dockerfile.voice").read_text()
    copies = re.findall(r"^COPY (?!--from)(.+?) \S+$", df, re.M)
    assert copies == ["./agent", "./extraction", "./db", "./campaigns.py ./llm_provider.py",
                      "./telephony", "./data/customers.json"]
    assert ".env" not in " ".join(copies) and "COPY . " not in df
    assert "--no-dev" in df and "USER charcha" in df and "PHONE_BIND=0.0.0.0" in df
    assert 'CMD ["python", "agent/phone.py"]' in df


def test_only_caddy_is_reachable_from_outside():
    compose = (ROOT / "deploy/voice/compose.yaml").read_text()
    voice, caddy = compose.split("\n  caddy:")
    voice = voice.split("services:")[1]
    assert "ports:" not in voice and "env_file: /etc/charcha/voice.env" in voice
    assert 'ports: ["80:80", "443:443"]' in caddy
    assert "reverse_proxy voice:7861" in (ROOT / "deploy/voice/Caddyfile").read_text()


def test_secrets_stay_out_of_git_images_and_uploads():
    for name in (".gitignore", ".dockerignore", ".gcloudignore"):
        lines = (ROOT / name).read_text().splitlines()
        assert ".env.*" in lines and "data/backups/" in lines, name
    assert ".env.voice" in subprocess.run(["git", "check-ignore", ".env.voice"], cwd=ROOT,
                                          capture_output=True, text=True).stdout
    script = (ROOT / "deploy/voice.sh").read_text()
    # Secrets go to Secret Manager through stdin or a file, never as command-line values.
    assert script.count("--data-file=-") == 2 and '--data-file="$ENV_FILE"' in script
    startup = (ROOT / "deploy/voice/startup.sh").read_text()
    assert "install -d -m 700 /etc/charcha" in startup and "umask 077" in startup


@pytest.mark.parametrize("script", ["deploy/voice.sh", "deploy/voice/startup.sh", "deploy/cloudrun.sh"])
def test_deploy_scripts_parse(script):
    assert subprocess.run(["bash", "-n", str(ROOT / script)]).returncode == 0


def test_settings_file_keeps_values_as_they_are(tmp_path):
    """The VM's settings file: single-quoted for Compose, inline comments dropped, no $ expansion."""
    startup = (ROOT / "deploy/voice/startup.sh").read_text()
    code = re.search(r"\} \| python3 -c '\n(.*?)\n' > /etc/charcha", startup, re.S).group(1).replace("'\\''", "'")
    src = ("# note\nexport A=\"x$y\"\nB=abc=def\nC=gemini   # comment\nD=   # only a comment\n"
           "E=postgresql://u:p@h/db?sslmode=require&x=1\nF=a#b\n")
    out = subprocess.run([sys.executable, "-c", code], input=src, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines() == ["A='x$y'", "B='abc=def'", "C='gemini'", "D=''",
                                       "E='postgresql://u:p@h/db?sslmode=require&x=1'", "F='a#b'"]
    bad = subprocess.run([sys.executable, "-c", code], input="G=it's\n", capture_output=True, text=True)
    assert bad.returncode == 1 and "single quote" in bad.stderr


def test_the_api_deploy_shares_the_voice_server_settings():
    script = (ROOT / "deploy/cloudrun.sh").read_text()
    assert "PHONE_SECRETS_KEY=${PHONE_SECRET}:latest" in script
    assert 'PHONE_PUBLIC_HOST: "%s"' in script


# ---------- moving the database ----------

def test_urls_reach_pg_dump_without_the_command_line():
    env = move_postgres.libpq_env("postgresql://neondb_owner:p%40ss@ep-x-pooler.ap-southeast-1.aws.neon.tech/neondb"
                                  "?sslmode=require&channel_binding=require")
    assert env["PGPASSWORD"] == "p@ss" and env["PGUSER"] == "neondb_owner" and env["PGDATABASE"] == "neondb"
    assert env["PGSSLMODE"] == "require" and env["PGCHANNELBINDING"] == "require"
    assert move_postgres.direct("postgresql://u:p@ep-x-pooler.ap-south-1.aws.neon.tech/db") == \
        "postgresql://u:p@ep-x.ap-south-1.aws.neon.tech/db"
    assert move_postgres.where("postgresql://u:p@ep-x.ap-south-1.aws.neon.tech/db") == "ap-south-1.aws.neon.tech"
    with pytest.raises(move_postgres.MoveError):
        move_postgres.libpq_env("sqlite:///x.db")


PG = os.getenv("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG, reason="set TEST_DATABASE_URL to a throwaway Postgres server")
def test_move_copies_everything_and_never_overwrites(tmp_path, monkeypatch):
    import psycopg
    names = [f"move_{w}_{uuid.uuid4().hex[:6]}" for w in ("old", "new")]
    with psycopg.connect(PG, autocommit=True) as admin:
        for n in names:
            admin.execute(f'CREATE DATABASE "{n}"')
    old, new = (re.sub(r"/[^/?]*(\?|$)", f"/{n}\\1", PG, count=1) for n in names)
    try:
        monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "t.db"))
        with db.connect(url=old) as conn:  # the demo data, plus a call
            conn.execute("INSERT INTO calls (id, customer_id, channel, turns) VALUES ('call-1', 'c005', 'daily', '[]')")
        with db.connect(url=new):  # the app started on the new one: its demo rows are there
            pass
        with pytest.raises(move_postgres.MoveError, match="already has rows"):
            move_postgres.move(old, new, backups=tmp_path, log=lambda *_: None)
        done = move_postgres.move(old, new, backups=tmp_path, replace=True, log=lambda *_: None)
        assert done["counts"] == move_postgres.counts(old) and done["counts"]["calls"] == 1
        assert done["backup"].exists() and oct(done["backup"].stat().st_mode & 0o777) == "0o600"
        with pytest.raises(move_postgres.MoveError, match="already has rows"):
            move_postgres.move(old, new, backups=tmp_path, log=lambda *_: None)
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            for n in names:
                admin.execute(f'DROP DATABASE IF EXISTS "{n}" WITH (FORCE)')
