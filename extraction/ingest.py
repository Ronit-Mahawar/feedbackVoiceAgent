"""Ingest finished calls: calls/<id>/transcript.json -> SQLite (calls, feedback, escalations).

Idempotent and retryable: the call row is written *before* extraction, so a failed or
interrupted extraction leaves status 'failed'/'pending' and the next run picks it up.

Post-call check (D37): extraction lists the escalation triggers the customer's words
matched. Any matched trigger the agent didn't escalate live gets a `post_call` ticket.

Usage:
    uv run python -m extraction.ingest                 # every call not yet extracted (files or database)
    uv run python -m extraction.ingest calls/<id>      # one call
    uv run python -m extraction.ingest --no-extract    # store calls only (no API key needed)
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Callable

import campaigns as cmp
from db.database import (calls_needing_extraction, connect, get_campaign_version, get_customer,
                         latest_campaign_version, save_escalations, save_feedback,
                         set_extraction_status, upsert_call)
from extraction.normalize import customer_word_count, normalize

ROOT = Path(__file__).resolve().parent.parent
CALLS = ROOT / "calls"

# Outcomes where no conversation happened - nothing to extract, don't pay for a model call.
NO_CONVERSATION = {"customer_busy", "customer_declined", "wrong_person", "no_response",
                   "technical_failure"}
MIN_CUSTOMER_WORDS = 5


def call_campaign(conn, state: dict, customer: dict) -> dict:
    """The campaign version the agent was given. Transcripts from before campaigns existed
    have none, so they get the customer's campaign, version 1 (what the migration assumes)."""
    if state.get("campaign_id") and state.get("campaign_version"):
        cv = get_campaign_version(conn, state["campaign_id"], state["campaign_version"])
        if cv:
            return cv
    cid = customer.get("campaign_id") or cmp.DEFAULT_CAMPAIGN_ID
    return get_campaign_version(conn, cid, 1) or latest_campaign_version(conn, cid) or cmp.default_version()


def missed_escalations(call_id: str, hits: list[dict], live: list[dict], cv: dict) -> list[dict]:
    """Tickets for triggers the customer's words matched but the agent didn't escalate.

    One ticket per trigger, with a ticket id derived from the call and trigger, so
    re-ingesting never creates a second one. A live escalation saved without a trigger
    (transcripts from before D37) is assumed to have covered everything.
    """
    if any(not e.get("trigger") for e in live):
        return []
    escalated = {e["trigger"] for e in live}
    severity = {t["id"]: t["severity"] for t in cv["triggers"]} | {cmp.SAFETY_ID: "urgent"}
    out, seen = [], set()
    for h in hits:
        if h["trigger"] in escalated or h["trigger"] in seen:
            continue
        seen.add(h["trigger"])
        out.append({"ticket": f"PC-{call_id}-{h['trigger']}", "issue": h["summary"],
                    "severity": severity.get(h["trigger"], "normal"), "trigger": h["trigger"]})
    return out


def ingest_call(call_dir: Path, extractor: Callable | None = None, do_extract: bool = True) -> dict:
    """Store one call and (optionally) extract its feedback. Returns a short status dict.

    `extractor(turns, customer) -> CallFeedback` is injectable so tests run without the API.
    """
    raw = json.loads((call_dir / "transcript.json").read_text())
    turns = normalize(raw["messages"])
    state = raw.get("state", {})
    call_id = raw["call_id"]
    lat_path = call_dir / "latency.jsonl"
    latency = ([json.loads(line) for line in lat_path.read_text().splitlines() if line.strip()]
               if lat_path.exists() else None)

    with connect() as conn:
        customer = get_customer(conn, raw["customer_id"])
        if customer is None:
            raise ValueError(f"{call_id}: unknown customer {raw['customer_id']}")
        cv = call_campaign(conn, state, customer)
        if (state.get("context") or {}).get("company"):
            cv = {**cv, "company": state["context"]["company"]}  # the name the agent used (D72)
        upsert_call(conn, {
            "id": call_id, "customer_id": customer["id"], "channel": raw.get("channel", "unknown"),
            "duration_s": raw.get("duration_s"), "outcome": state.get("outcome"),
            "callback_time": state.get("callback_time"), "turns": turns,
            "campaign_id": cv["campaign_id"], "campaign_version": cv["version"],
            "latency": latency,
            "context": state.get("context") or None,  # what the agent was told (D72)
        })
        save_escalations(conn, call_id, state.get("escalations", []))

        words = customer_word_count(turns)
        if state.get("outcome") in NO_CONVERSATION or words < MIN_CUSTOMER_WORDS:
            set_extraction_status(conn, call_id, "skipped",
                                  f"outcome={state.get('outcome')}, customer_words={words}")
            return {"call_id": call_id, "status": "skipped"}
        if not do_extract:
            return {"call_id": call_id, "status": "pending"}

    return _extract(call_id, turns, customer, cv, state.get("escalations", []), extractor)


def reextract_from_db(call_id: str, extractor: Callable | None = None) -> dict:
    """Retry extraction for a call that is already stored, using what the database holds.

    On Pipecat Cloud the call's files are deleted with the session (D45), so a failed
    extraction can only be retried from the database (D47).
    """
    with connect() as conn:
        row = conn.execute("SELECT customer_id, campaign_id, campaign_version, turns FROM calls "
                           "WHERE id = ?", (call_id,)).fetchone()
        if row is None:
            raise ValueError(f"{call_id}: not in the database")
        customer = get_customer(conn, row["customer_id"])
        cv = ((get_campaign_version(conn, row["campaign_id"], row["campaign_version"])
               if row["campaign_id"] else None)
              or call_campaign(conn, {}, customer))
        live = [dict(r) for r in conn.execute(
            "SELECT ticket, trigger FROM escalations WHERE call_id = ? AND source = 'live'", (call_id,))]
    return _extract(call_id, json.loads(row["turns"]), customer, cv, live, extractor)


def _extract(call_id: str, turns: list[dict], customer: dict, cv: dict, live: list[dict],
             extractor: Callable | None) -> dict:
    # Model call happens outside the DB transaction - don't hold a write lock for ~10 s.
    try:
        if extractor is None:
            # Falls back to other models when the primary is overloaded (D35); MODEL is
            # whichever one actually answered.
            from extraction.extract import extract_with_fallback
            fb, MODEL = extract_with_fallback(turns, customer, cv=cv)
        else:
            MODEL = getattr(extractor, "model", "injected")
            fb = extractor(turns, customer)
        from extraction.extract import verify_quotes
        dropped = verify_quotes(fb, turns)
        data = fb.model_dump()
        if data["overall_rating"] is not None and not 1 <= data["overall_rating"] <= 10:
            data["overall_rating"] = None
    except Exception as e:  # keep the call; mark it for retry
        with connect() as conn:
            set_extraction_status(conn, call_id, "failed", f"{type(e).__name__}: {e}"[:500])
        return {"call_id": call_id, "status": "failed", "error": str(e)}

    missed = missed_escalations(call_id, data.get("triggers_hit", []), live, cv)
    with connect() as conn:
        save_feedback(conn, call_id, data, MODEL, dropped)
        save_escalations(conn, call_id, missed, source="post_call")
        set_extraction_status(conn, call_id, "done")
    return {"call_id": call_id, "status": "done", "model": MODEL, "sentiment": data["overall_sentiment"],
            "issues": len(data["issues"]), "dropped_quotes": dropped,
            "post_call_tickets": [e["ticket"] for e in missed]}


def main():
    # Run as a CLI, nothing else has loaded .env yet (LLM_PROVIDER, API keys).
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=True)
    ap = argparse.ArgumentParser()
    ap.add_argument("calls", nargs="*", type=Path)
    ap.add_argument("--no-extract", action="store_true")
    args = ap.parse_args()

    dirs = args.calls or sorted(p.parent for p in CALLS.glob("*/transcript.json"))
    if not args.calls:  # skip calls that are already done/skipped
        with connect() as conn:
            done = {r[0] for r in conn.execute(
                "SELECT id FROM calls WHERE extraction_status IN ('done', 'skipped')")}
        dirs = [d for d in dirs if d.name not in done]
    # Stored calls still waiting for extraction whose files aren't here, e.g. calls made on
    # Pipecat Cloud (D47): retry them from the database.
    db_only = []
    if not args.calls and not args.no_extract:
        with connect() as conn:
            have = {d.name for d in dirs}
            db_only = [c for c in calls_needing_extraction(conn) if c not in have]
    if not dirs and not db_only:
        print("Nothing to ingest.")
        return
    for d in dirs:
        result = ingest_call(d, do_extract=not args.no_extract)
        print(json.dumps(result, ensure_ascii=False))
    for call_id in db_only:
        print(json.dumps(reextract_from_db(call_id), ensure_ascii=False))
    with connect() as conn:
        left = calls_needing_extraction(conn)
    if left:
        print(f"{len(left)} call(s) still pending/failed: {', '.join(left)}", file=sys.stderr)


if __name__ == "__main__":
    main()
