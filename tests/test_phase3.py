"""Phase 3 tests: normalization, quote verification, DB ingest. No API keys needed -
extraction is injected with a fake so the pipeline logic is tested deterministically."""
import json
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from extraction.normalize import customer_word_count, normalize  # noqa: E402
from extraction.schema import CallFeedback, Issue, TopicFeedback  # noqa: E402

FIX = ROOT / "tests" / "fixtures"


def load(name):
    return json.loads((FIX / name / "transcript.json").read_text())


@pytest.fixture(autouse=True)
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("FEEDBACK_DB", str(tmp_path / "test.db"))
    return tmp_path / "test.db"


def fake_feedback(**over) -> CallFeedback:
    base = dict(
        feedback_depth="full", overall_sentiment="mixed", overall_rating=None, would_recommend="maybe",
        languages_used=["hinglish"], summary="Likes smoothies; motor is loud; delivery was late.",
        topics=[TopicFeedback(topic="product_quality", sentiment="negative",
                              summary="Motor is very noisy.", quote="motor bahut noise karti hai")],
        issues=[Issue(description="Loud motor since day one", category="product_defect",
                      severity="medium", resolved=False)],
        suggestions=["Offer a quieter model"], follow_up_needed=False, follow_up_reason=None)
    base.update(over)
    return CallFeedback(**base)


# ---------- normalize ----------

def test_normalize_pipecat_format():
    turns = normalize(load("call_voice_hinglish")["messages"])
    speakers = [t["speaker"] for t in turns]
    assert turns[0] == {"speaker": "system", "text": "[call connected]"}
    # Two consecutive STT fragments from the customer are merged into one turn
    merged = [t for t in turns if "smoothie" in t["text"]][0]
    assert "motor bahut noise" in merged["text"] and merged["speaker"] == "customer"
    # Bracketed developer note is system, not customer; tool call surfaces as a system event
    assert any(t["speaker"] == "system" and "wrapping up" in t["text"] for t in turns)
    assert any(t["text"].startswith("[tool] end_call") for t in turns)
    # Tool result payloads never appear
    assert not any("hanging_up" in t["text"] for t in turns)
    assert speakers[-1] == "agent"


def test_normalize_anthropic_format():
    turns = normalize(load("call_text_escalation")["messages"])
    texts = " ".join(t["text"] for t in turns)
    assert "sig-abc" not in texts                       # thinking blocks dropped
    assert "ticket_created" not in texts                # tool_result dropped
    assert any(t["text"].startswith("[tool] escalate_to_human") for t in turns)
    customer = [t for t in turns if t["speaker"] == "customer"]
    assert len(customer) == 2 and "STILL leaking" in customer[0]["text"]


def test_customer_word_count_ignores_system_notes():
    turns = normalize(load("call_voice_busy")["messages"])
    assert customer_word_count(turns) == 7  # only "I'm driving, call me tomorrow after 6"


# ---------- quote verification ----------

def test_verify_quotes_drops_invented_quotes():
    from extraction.extract import verify_quotes
    turns = normalize(load("call_voice_hinglish")["messages"])
    fb = fake_feedback(topics=[
        TopicFeedback(topic="product_quality", sentiment="negative", summary="noisy",
                      quote="Motor bahut NOISE karti hai!"),          # real (case/punct differ)
        TopicFeedback(topic="delivery", sentiment="negative", summary="late",
                      quote="delivery was terrible and slow"),        # invented
        TopicFeedback(topic="product_overall", sentiment="positive", summary="ok",
                      quote="Hi, is this Priya?"),                    # agent's words, not customer's
    ])
    assert verify_quotes(fb, turns) == 2
    assert fb.topics[0].quote is not None
    assert fb.topics[1].quote is None and fb.topics[2].quote is None


# ---------- ingest ----------

def copy_fixture(name, tmp_path) -> Path:
    dst = tmp_path / name
    shutil.copytree(FIX / name, dst)
    return dst


def test_ingest_full_call(tmp_path):
    from db.database import connect
    from extraction.ingest import ingest_call
    calls = []

    def extractor(turns, customer):
        calls.append(customer["id"])
        return fake_feedback()

    res = ingest_call(copy_fixture("call_voice_hinglish", tmp_path), extractor=extractor)
    assert res["status"] == "done" and calls == ["c001"]
    with connect() as conn:
        call = dict(conn.execute("SELECT * FROM calls").fetchone())
        fb = dict(conn.execute("SELECT * FROM feedback").fetchone())
    assert call["extraction_status"] == "done" and call["outcome"] == "completed"
    assert fb["overall_sentiment"] == "mixed"
    assert json.loads(fb["topics"])[0]["quote"] == "motor bahut noise karti hai"


def test_ingest_stores_escalations(tmp_path):
    from db.database import connect
    from extraction.ingest import ingest_call
    ingest_call(copy_fixture("call_text_escalation", tmp_path),
                extractor=lambda t, c: fake_feedback(overall_rating=4, follow_up_needed=True,
                                                     follow_up_reason="leak"))
    with connect() as conn:
        esc = dict(conn.execute("SELECT * FROM escalations").fetchone())
        rating = conn.execute("SELECT overall_rating FROM feedback").fetchone()[0]
    assert esc["ticket"] == "ESC-4217" and esc["status"] == "open"
    assert rating == 4


def test_busy_call_is_skipped_without_model_call(tmp_path):
    from db.database import connect
    from extraction.ingest import ingest_call

    def must_not_run(*_):
        raise AssertionError("extractor called for a call with no conversation")

    res = ingest_call(copy_fixture("call_voice_busy", tmp_path), extractor=must_not_run)
    assert res["status"] == "skipped"
    with connect() as conn:
        row = conn.execute("SELECT outcome, callback_time FROM calls").fetchone()
    assert tuple(row) == ("customer_busy", "tomorrow after 6")


def test_failed_extraction_is_retryable_and_idempotent(tmp_path):
    from db.database import calls_needing_extraction, connect
    from extraction.ingest import ingest_call
    d = copy_fixture("call_voice_hinglish", tmp_path)

    def boom(*_):
        raise TimeoutError("API timed out")

    assert ingest_call(d, extractor=boom)["status"] == "failed"
    with connect() as conn:
        assert calls_needing_extraction(conn) == ["fx-voice-hinglish"]
    assert ingest_call(d, extractor=lambda t, c: fake_feedback())["status"] == "done"
    assert ingest_call(d, extractor=lambda t, c: fake_feedback())["status"] == "done"
    with connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] == 1
        assert calls_needing_extraction(conn) == []


def test_out_of_range_rating_is_nulled(tmp_path):
    from db.database import connect
    from extraction.ingest import ingest_call
    ingest_call(copy_fixture("call_voice_hinglish", tmp_path),
                extractor=lambda t, c: fake_feedback(overall_rating=42))
    with connect() as conn:
        assert conn.execute("SELECT overall_rating FROM feedback").fetchone()[0] is None


# ---------- consent + schema ----------

def test_consent_enforced_from_db():
    from call import NotCallable, load_customer
    assert load_customer("c001")["name"] == "Priya Sharma"
    with pytest.raises(NotCallable):
        load_customer("c004")


def test_schema_is_accepted_by_sdk_transform():
    """The SDK rewrites Pydantic schemas for structured outputs; make sure ours survives."""
    from anthropic.lib._parse._transform import transform_schema
    from pydantic import TypeAdapter
    schema = transform_schema(TypeAdapter(CallFeedback).json_schema())
    assert schema["additionalProperties"] is False
    assert "topics" in schema["required"]
