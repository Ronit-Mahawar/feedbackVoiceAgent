"""Eval: field-level accuracy of post-call extraction against a labelled transcript set.

Gold set: evals/data/extraction_gold.json, 24 transcripts (10 English, 12 Hinglish, 2 Hindi)
written to cover the cases that break extractors: negations ("koi problem nahi", "recommend
nahi karungi"), ratings said in words ("saat", "das mein se nau"), an agent-planted rating
the customer never said, busy / wrong-number / hang-up calls with no feedback, and safety
triggers (smoke, shock). Labels are by hand; review them before quoting the numbers.

Scored fields per call (7): feedback_depth, overall_sentiment, overall_rating,
would_recommend, follow_up_needed, triggers (exact set), topics (exact set, "other" ignored).
"Key fields" (5) drop the two most subjective ones, feedback_depth and topics.

Also reports trigger precision/recall (escalations open tickets, so both matter) and how many
quotes failed the verbatim check (the hallucination guard).

Usage:
    uv run python evals/extraction_accuracy.py              # uses LLM_PROVIDER / EXTRACTION_MODEL
    uv run python evals/extraction_accuracy.py --runs 3     # repeat to see run-to-run variance
    uv run python evals/extraction_accuracy.py --rescore    # re-score the last saved results
Results are appended to evals/results/extraction_accuracy.jsonl.
"""
import argparse
import json
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env", override=True)
import llm_provider  # noqa: E402
from extraction.extract import extract_with_fallback, verify_quotes  # noqa: E402

GOLD = ROOT / "evals" / "data" / "extraction_gold.json"
OUT = ROOT / "evals" / "results" / "extraction_accuracy.jsonl"
FIELDS = ["feedback_depth", "overall_sentiment", "overall_rating", "would_recommend",
          "follow_up_needed", "triggers", "topics"]
KEY_FIELDS = ["overall_sentiment", "overall_rating", "would_recommend", "follow_up_needed", "triggers"]


def predicted(fb) -> dict:
    return {
        "feedback_depth": fb.feedback_depth,
        "overall_sentiment": fb.overall_sentiment,
        "overall_rating": fb.overall_rating,
        "would_recommend": fb.would_recommend,
        "follow_up_needed": fb.follow_up_needed,
        "triggers": sorted({h.trigger for h in fb.triggers_hit}),
        "topics": sorted({t.topic for t in fb.topics if t.topic != "other"}),
    }


def match(field: str, gold, pred) -> bool:
    if field in ("triggers", "topics"):
        return sorted(gold) == sorted(pred)
    return gold == pred


def run_one(case: dict) -> dict:
    for attempt in range(6):
        try:
            t0 = time.time()
            fb, model = extract_with_fallback(case["turns"], case["customer"])
            secs = round(time.time() - t0, 2)
            dropped = verify_quotes(fb, case["turns"])
            return {"id": case["id"], "model": model, "secs": secs, "dropped_quotes": dropped,
                    "quotes": sum(1 for t in fb.topics if t.quote) + len(fb.triggers_hit) + dropped,
                    "pred": predicted(fb)}
        except Exception as e:  # rate limits on free tiers: wait and retry
            msg = str(e)
            if "429" in msg or "RESOURCE_EXHAUSTED" in msg or "503" in msg:
                time.sleep(20 * (attempt + 1))
                continue
            return {"id": case["id"], "error": msg[:300]}
    return {"id": case["id"], "error": "rate limited"}


def score(cases: list[dict], results: list[dict]) -> dict:
    by_id = {c["id"]: c for c in cases}
    field_hits, field_n = defaultdict(int), defaultdict(int)
    lang_hits, lang_n = defaultdict(int), defaultdict(int)
    lang_key_hits, lang_key_n = defaultdict(int), defaultdict(int)
    tp = fp = fn = 0
    misses = []
    quotes = dropped = errors = 0
    for r in results:
        if "error" in r:
            errors += 1
            continue
        c = by_id[r["id"]]
        lang = c["lang"]
        quotes += r.get("quotes", 0)
        dropped += r.get("dropped_quotes", 0)
        g, p = set(c["gold"]["triggers"]), set(r["pred"]["triggers"])
        tp += len(g & p); fp += len(p - g); fn += len(g - p)
        for f in FIELDS:
            ok = match(f, c["gold"][f], r["pred"][f])
            field_hits[f] += ok; field_n[f] += 1
            lang_hits[lang] += ok; lang_n[lang] += 1
            if f in KEY_FIELDS:
                lang_key_hits[lang] += ok; lang_key_n[lang] += 1
            if not ok:
                misses.append((r["id"], f, c["gold"][f], r["pred"][f]))
    tot_h, tot_n = sum(field_hits.values()), sum(field_n.values())
    key_h = sum(field_hits[f] for f in KEY_FIELDS)
    key_n = sum(field_n[f] for f in KEY_FIELDS)
    pct = lambda a, b: round(100 * a / b, 1) if b else None  # noqa: E731
    return {
        "calls_scored": len(results) - errors, "errors": errors,
        "field_accuracy": pct(tot_h, tot_n), "fields": f"{tot_h}/{tot_n}",
        "key_field_accuracy": pct(key_h, key_n),
        "per_field": {f: pct(field_hits[f], field_n[f]) for f in FIELDS},
        "per_language_all_fields": {k: pct(lang_hits[k], lang_n[k]) for k in lang_n},
        "per_language_key_fields": {k: f"{pct(lang_key_hits[k], lang_key_n[k])}% ({lang_key_hits[k]}/{lang_key_n[k]})"
                                    for k in lang_key_n},
        "trigger_precision": pct(tp, tp + fp), "trigger_recall": pct(tp, tp + fn),
        "quotes_total": quotes, "quotes_dropped_by_verbatim_check": dropped,
        "misses": misses,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--label", default="")
    ap.add_argument("--rescore", action="store_true")
    a = ap.parse_args()
    cases = json.loads(GOLD.read_text())

    if a.rescore:
        last = [json.loads(l) for l in OUT.read_text().splitlines() if l.strip()][-1]
        print(json.dumps(score(cases, last["results"]), indent=2, ensure_ascii=False))
        return

    for run in range(a.runs):
        results = []
        for c in cases:
            r = run_one(c)
            results.append(r)
            status = "ERR " + r["error"][:60] if "error" in r else f"{r['model']} {r['secs']}s"
            print(f"  {c['id']:<24} {status}", flush=True)
        s = score(cases, results)
        OUT.parent.mkdir(parents=True, exist_ok=True)
        with OUT.open("a") as f:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "label": a.label,
                                "provider": llm_provider.provider(), "run": run,
                                "summary": {k: v for k, v in s.items() if k != "misses"},
                                "results": results}, ensure_ascii=False) + "\n")
        print(json.dumps(s, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
