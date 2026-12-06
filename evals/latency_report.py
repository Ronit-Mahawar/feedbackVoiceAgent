"""Latency report over real calls: where each reply's time went (decision.md D61).

Every call saves calls/<id>/latency.jsonl: one row per reply, from the moment the customer
stopped speaking to the agent's first audio, split by stage (Pipecat's UserBotLatencyObserver).
This prints, per stage, the median, the slow 1-in-20 reply (p95) and the worst, plus:
- stalls: replies where turn detection took 1 s or more (the silence fallback, D57/D61);
- Smart Turn: how many pauses it called finished at once, from calls/<id>/turns.jsonl;
- the services that ran, read from the TTFB metric names.

Usage:
    uv run python evals/latency_report.py                 # the last 5 calls
    uv run python evals/latency_report.py --last 10
    uv run python evals/latency_report.py --since 20261205-1000
    uv run python evals/latency_report.py --calls 20261205-101500-ab12 --turns   # one row per reply
"""
import argparse
import json
import re
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CALLS = ROOT / "calls"
STAGES = ["endpointing wait", "transcription", "turn detection", "LLM inference", "speech synthesis", "pipeline"]
STALL_MS = 1000


def pct(values: list[float], q: int) -> float:
    values = sorted(values)
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[q - 1]


def services(row: dict) -> set[str]:
    return {re.sub(r"#\d+$", "", name) for name in row.get("ttfb_ms", {})}


def load(call_dirs: list[Path]) -> tuple[list[dict], list[dict]]:
    rows, scores = [], []
    for d in call_dirs:
        for name, out in (("latency.jsonl", rows), ("turns.jsonl", scores)):
            f = d / name
            if f.exists():
                out += [{**json.loads(line), "call": d.name} for line in f.read_text().splitlines() if line.strip()]
    return rows, scores


def pick_calls(args) -> list[Path]:
    dirs = sorted(d for d in CALLS.glob("*") if d.is_dir() and (d / "latency.jsonl").exists())
    if args.calls:
        return [d for d in dirs if d.name in args.calls]
    if args.since:
        return [d for d in dirs if d.name >= args.since]
    return dirs[-args.last:]


def report(rows: list[dict], scores: list[dict]) -> str:
    out = []
    calls = sorted({r["call"] for r in rows})
    out.append(f"{len(rows)} replies from {len(calls)} call(s): {calls[0]} .. {calls[-1]}")
    out.append("services: " + ", ".join(sorted(set().union(*(services(r) for r in rows)))))
    out.append("")
    out.append(f"{'stage':18} {'median':>7} {'p95':>7} {'max':>7} {'replies':>8}")
    for stage in STAGES:
        v = [r["parts_ms"][stage] for r in rows if stage in r.get("parts_ms", {})]
        if v:
            out.append(f"{stage:18} {statistics.median(v):7.0f} {pct(v, 95):7.0f} {max(v):7.0f} {len(v):8}")
    totals = [r["total_ms"] for r in rows]
    out.append(f"{'TOTAL':18} {statistics.median(totals):7.0f} {pct(totals, 95):7.0f} {max(totals):7.0f} {len(totals):8}")
    out.append("")
    stalls = [r for r in rows if r.get("parts_ms", {}).get("turn detection", 0) >= STALL_MS]
    out.append(f"turn-detection stalls (>= {STALL_MS} ms): {len(stalls)} of {len(rows)}")
    fast = [r["total_ms"] for r in rows if r not in stalls]
    if fast:
        out.append(f"replies without a stall: median {statistics.median(fast):.0f} ms")
    slow_llm = [r for r in rows if r.get("parts_ms", {}).get("LLM inference", 0) >= 2000]
    if slow_llm:
        out.append(f"LLM over 2 s (likely a rate-limit retry): {len(slow_llm)} "
                   f"({', '.join(str(r['parts_ms']['LLM inference']) for r in slow_llm)} ms)")
    if scores:
        done = sum(1 for s in scores if s.get("finished"))
        low = sum(1 for s in scores if s["probability"] < 0.2)
        out.append(f"Smart Turn: {len(scores)} pauses scored, {done} finished at once, "
                   f"{low} sure they were mid-thought (< 0.2), {len(scores) - done - low} unsure")
    return "\n".join(out)


def per_reply(rows: list[dict]) -> str:
    short = {"endpointing wait": "vad", "transcription": "stt", "turn detection": "turn",
             "LLM inference": "llm", "speech synthesis": "tts"}
    out = [f"{'call':22} {'t (s)':>7} {'total':>6} " + " ".join(f"{v:>5}" for v in short.values())]
    for r in rows:
        p = r.get("parts_ms", {})
        out.append(f"{r['call']:22} {r.get('t', 0):7.1f} {r['total_ms']:6} "
                   + " ".join(f"{p.get(k, ''):>5}" for k in short))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--last", type=int, default=5, help="the last N calls (default 5)")
    ap.add_argument("--since", help="calls from this id on, e.g. 20261205-1000")
    ap.add_argument("--calls", nargs="*", help="these call ids")
    ap.add_argument("--turns", action="store_true", help="also print one row per reply")
    args = ap.parse_args()
    rows, scores = load(pick_calls(args))
    if not rows:
        raise SystemExit("No latency rows in those calls yet.")
    print(report(rows, scores))
    if args.turns:
        print("\n" + per_reply(rows))


if __name__ == "__main__":
    main()
