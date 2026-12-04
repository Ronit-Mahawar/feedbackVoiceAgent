"""Calls made on Pipecat Cloud keep working once their files are gone (decision.md D47).

The bot's container, and with it calls/<id>/, is deleted when the session ends. So latency
is stored in the database, a failed extraction can be retried from the database, and call
ids don't collide between containers.
"""
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from db.database import connect  # noqa: E402
from extraction.ingest import ingest_call, reextract_from_db  # noqa: E402
from tests.test_phase3 import fake_feedback  # noqa: E402
from web import queries as q  # noqa: E402
from web.app import latency_stats  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))


def _call_dir(tmp_path, latency_ms=(700, 900, 1500)) -> Path:
    d = tmp_path / "call_voice_hinglish"
    shutil.copytree(FIX / "call_voice_hinglish", d)
    (d / "latency.jsonl").write_text("".join(json.dumps({"t": i, "total_ms": ms}) + "\n"
                                             for i, ms in enumerate(latency_ms)))
    return d


def test_latency_is_stored_with_the_call_and_survives_the_files(tmp_path):
    d = _call_dir(tmp_path)
    res = ingest_call(d, extractor=lambda t, c: fake_feedback())
    shutil.rmtree(d)  # the cloud session ends
    with connect() as conn:
        call = q.call_detail(conn, res["call_id"])
    stats = latency_stats(call)
    assert stats["n"] == 3 and stats["median"] == 900 and stats["max"] == 1500


def test_reingesting_without_latency_keeps_the_stored_latency(tmp_path):
    d = _call_dir(tmp_path)
    call_id = ingest_call(d, extractor=lambda t, c: fake_feedback())["call_id"]
    (d / "latency.jsonl").unlink()
    ingest_call(d, extractor=lambda t, c: fake_feedback())
    with connect() as conn:
        assert latency_stats(q.call_detail(conn, call_id))["n"] == 3


def test_a_failed_extraction_is_retried_from_the_database(tmp_path):
    d = _call_dir(tmp_path)

    def boom(*_):
        raise RuntimeError("model overloaded")

    call_id = ingest_call(d, extractor=boom)["call_id"]
    shutil.rmtree(d)
    seen = {}

    def extractor(turns, customer):
        seen["turns"], seen["customer"] = turns, customer["id"]
        return fake_feedback()

    assert reextract_from_db(call_id, extractor=extractor)["status"] == "done"
    assert seen["turns"] and seen["turns"][0]["speaker"] in {"agent", "customer", "system"}
    with connect() as conn:
        call = q.call_detail(conn, call_id)
    assert call["extraction_status"] == "done" and call["feedback"]["summary"]


def test_retry_of_an_unknown_call_says_so():
    with pytest.raises(ValueError, match="not in the database"):
        reextract_from_db("nope", extractor=lambda t, c: fake_feedback())


def test_call_ids_from_the_same_second_differ(monkeypatch, tmp_path):
    import importlib.util
    # agent/bot.py by path: a plain `import bot` may find the Pipecat Cloud entry point instead.
    spec = importlib.util.spec_from_file_location("agent_bot_d47", ROOT / "agent" / "bot.py")
    agent_bot = importlib.util.module_from_spec(spec)
    # bot.py loads .env with override=True; put the environment back so DATABASE_URL from .env
    # can't leak into later tests and send them to the real database.
    env = dict(os.environ)
    try:
        spec.loader.exec_module(agent_bot)
    finally:
        os.environ.clear()
        os.environ.update(env)
    monkeypatch.setattr(agent_bot, "ROOT", tmp_path)
    a, b = agent_bot.CallLog(), agent_bot.CallLog()
    assert a.call_id != b.call_id and a.call_id[:15] == b.call_id[:15]
