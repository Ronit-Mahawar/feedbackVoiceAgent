"""Eval: does the agent follow the customer's thread instead of jumping to the next topic? (D5, D33)

Scenarios: the customer likes the blender but raises one problem (noisy motor, leaking lid,
hard-to-clean blades). A good reply asks about that problem. A bad one moves on (to
delivery, recommending, anything else). None of these complaints appear in the prompt's
own example, so the eval measures the rule, not recall of the example.

Scoring is deliberately simple and deterministic, so a before/after comparison means
something: the reply must mention the problem and must not bring up delivery. Asking the
customer to repeat counts as a fail.

Known limit: keywords can't tell "asked about the problem" from "acknowledged it, then
asked about something else" ("noise is annoying. What do you use it for?" passes), and
checking only the question misses follow-ups that say "it" ("has it been like this from
the start?"). So the score is an upper bound. Every reply is printed so it can be labelled
by eye; an LLM judge is the scalable next step.

Runs through the text harness (same prompt, tools and model as the voice bot), and
saves nothing to calls/ or the database.

Usage:
    uv run python evals/follow_thread.py              # 10 runs
    uv run python evals/follow_thread.py --runs 20 --label after-fix
    uv run python evals/follow_thread.py --rescore     # re-apply the scorer to saved runs
Results are appended to evals/results/follow_thread.jsonl.
"""
import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
from textchat import TextCall  # noqa: E402  (loads .env)
from call import load_customer  # noqa: E402
import llm_provider  # noqa: E402

GREETING = "Haan bol rahi hoon, haan do minute hai"
SCENARIOS = {
    "noise": ("Blender accha hai, smoothies badhiya banti hain, but motor bahut noise karti hai",
              r"\b(noise|noisy|shor|loud|aawaz|awaaz|awaz)\b"),
    "lid_leak": ("Blender theek hai, par jar ka lid thoda leak karta hai, juice bahar aa jaata hai",
                 r"\b(leak\w*|lid|dhakkan|bahar)\b"),
    "cleaning": ("Kaam toh accha karta hai, bas blades saaf karna bahut mushkil hai",
                 r"\b(saaf|clean\w*|blade\w*|safai)\b"),
}
DELIVERY = re.compile(r"\b(deliver\w*|late|der|packag\w*)\b", re.I)
REPEAT = re.compile(r"(repeat|dobara|sun nahi|samajh nahi paay)", re.I)


def silence_print(*_a, **_k):
    pass


def one_run(scenario: str) -> dict:
    import textchat
    textchat.speak = silence_print            # keep output readable: we print our own summary
    line, topic_pattern = SCENARIOS[scenario]
    script = [GREETING, line]
    call = TextCall(load_customer("c001"))
    replies = []
    for line in script:
        before = len(call.chat.transcript())
        call.customer_says(line)
        new = call.chat.transcript()[before + 1:]  # skip the customer line itself
        replies.append(" ".join(m.get("content") or "" for m in new if m["role"] == "assistant").strip())
        if call.state.ended:
            break
    reply = replies[-1] if len(replies) == len(script) else ""
    return {"scenario": scenario, "reply": reply, "pass": score(reply, topic_pattern),
            "ended_early": call.state.ended}


def score(reply: str, topic_pattern: str) -> bool:
    return (bool(re.search(topic_pattern, reply, re.I))
            and not DELIVERY.search(reply) and not REPEAT.search(reply))


def rescore(path: Path):
    """Re-apply the current scorer to saved runs, with no API calls."""
    for line in path.read_text().splitlines():
        run = json.loads(line)
        rows = [r for r in run["rows"] if r.get("pass") is not None and "scenario" in r]
        if not rows:
            continue
        by = {}
        for r in rows:
            by.setdefault(r["scenario"], []).append(score(r["reply"], SCENARIOS[r["scenario"]][1]))
        total = sum(sum(v) for v in by.values())
        detail = ", ".join(f"{k} {sum(v)}/{len(v)}" for k, v in by.items())
        print(f"{run['label'] or run['at']}: {total}/{len(rows)} ({detail})")


def run_with_retry(scenario: str, tries: int = 4) -> dict:
    """The Gemini free tier allows 15 requests/min: wait out a 429 instead of scoring it."""
    for attempt in range(tries):
        try:
            return one_run(scenario)
        except Exception as e:
            msg = str(e)
            if "429" not in msg or attempt == tries - 1:
                return {"scenario": scenario, "reply": f"ERROR {type(e).__name__}: {msg[:200]}", "pass": None, "ended_early": False}
            m = re.search(r"retry in ([0-9.]+)s", msg)
            wait = float(m.group(1)) + 2 if m else 30
            print(f"    (rate limited, waiting {wait:.0f}s)")
            time.sleep(wait)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=10, help="runs per scenario")
    ap.add_argument("--label", default="")
    ap.add_argument("--rescore", action="store_true", help="re-score saved results, no API calls")
    args = ap.parse_args()
    if args.rescore:
        return rescore(ROOT / "evals" / "results" / "follow_thread.jsonl")

    model = llm_provider.model("live")
    print(f"follow-the-thread eval: {args.runs} runs x {len(SCENARIOS)} scenarios, "
          f"{llm_provider.live_provider()}/{model}\n")
    rows = []
    for scenario in SCENARIOS:
        for i in range(args.runs):
            t0 = time.perf_counter()
            r = run_with_retry(scenario)
            r["secs"] = round(time.perf_counter() - t0, 1)
            rows.append(r)
            verdict = "ERR " if r["pass"] is None else ("PASS" if r["pass"] else "FAIL")
            print(f"{scenario:>9} {i + 1:>2}. {verdict}  {r['reply']}")
        done = [r for r in rows if r["scenario"] == scenario and r["pass"] is not None]
        print(f"  -> {scenario}: {sum(r['pass'] for r in done)}/{len(done)}\n")

    # API errors are excluded from the score: they say nothing about the prompt.
    scored = [r for r in rows if r["pass"] is not None]
    passed = sum(r["pass"] for r in scored)
    errors = len(rows) - len(scored)
    print(f"\n{passed}/{len(scored)} followed the thread "
          f"({passed / max(len(scored), 1):.0%})" + (f", {errors} API error(s) excluded" if errors else ""))
    out = ROOT / "evals" / "results"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "follow_thread.jsonl", "a") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "label": args.label,
                            "model": model, "passed": passed, "runs": len(scored), "errors": errors, "rows": rows},
                           ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
