"""One call, step by step: what was heard, decided, sent, answered and spoken, with timings (D66).

Reads the call's folder (calls/<id>/):
    events.jsonl   every step (agent/call_events.py): VAD, STT partials and finals, Smart Turn
                   scores, turn start/stop and why, what went into the LLM, what came out,
                   tool calls, text sent to the voice, when the agent spoke, interruptions
    latency.jsonl  each reply's time split by stage
    audio.json     where each moment is in audio.wav, so you can listen to it
    transcript.json  the call's outcome

Usage (from the project folder):
    uv run python evals/call_report.py                 # the latest call
    uv run python evals/call_report.py 20261210-221500-ab12
    uv run python evals/call_report.py --partials      # every STT partial, not just the last
    uv run python evals/call_report.py --list          # recent calls that have a timeline
"""
import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CALLS = ROOT / "calls"
STAGES = {"endpointing wait": "vad", "transcription": "stt", "turn detection": "turn",
          "LLM inference": "llm", "speech synthesis": "tts", "pipeline": "other"}


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def clock(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:05.2f}"


def short(text, n=160) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[:n - 1] + "…"


def reply_breakdown(row: dict) -> str:
    parts = row.get("parts_ms", {})
    split = " · ".join(f"{STAGES.get(k, k)} {v / 1000:.2f}" for k, v in parts.items())
    return f"reply took {row['total_ms'] / 1000:.2f} s" + (f"  ({split})" if split else "")


def timeline(call: Path, show_partials: bool = False, missed: list[str] | None = None) -> str:
    """`missed`: must-ask topics the call didn't cover (D69), looked up by main()."""
    events = read_jsonl(call / "events.jsonl")
    if not events:
        return f"{call.name}: no events.jsonl (calls made before D66 don't have one)"
    latency = read_jsonl(call / "latency.jsonl")
    audio = json.loads((call / "audio.json").read_text()) if (call / "audio.json").exists() else None
    meta = json.loads((call / "transcript.json").read_text()) if (call / "transcript.json").exists() else {}
    state = meta.get("state", {})

    def at_audio(t):
        return f"  [audio {t - audio['starts_at_t']:.1f} s]" if audio else ""

    out = [(f"Call {call.name}  ·  {meta.get('duration_s', '?')} s  ·  {meta.get('channel', '?')}  ·  "
            f"outcome: {state.get('outcome')} (ended by {state.get('ended_by')})")]
    if audio:
        out.append(f"Audio: {call / 'audio.wav'}  (left = you as STT heard it, right = agent)")
    out.append("")

    last_stop = None           # when VAD last said they stopped, for STT timing
    partials: list[dict] = []  # held until the final, unless --partials
    used_latency: set[int] = set()

    def flush_partials():
        if partials and not show_partials:
            p = partials[-1]
            out.append(f"[{clock(p['t'])}]   STT partial ×{len(partials)}, last: \"{short(p['text'])}\"")
        partials.clear()

    for e in events:
        t, kind = e["t"], e["kind"]
        line = None
        if kind == "stt_partial":
            if show_partials:
                line = f"  STT partial  \"{short(e['text'])}\""
            else:
                partials.append(e)
                continue
        elif kind == "stt_final":
            flush_partials()
            after = f"  ({t - last_stop:.2f} s after you stopped)" if last_stop is not None and t >= last_stop else ""
            line = f"📝 STT final   \"{e['text']}\"{after}"
        else:
            flush_partials()
            if kind == "vad_start":
                line = f"🎤 you started talking{at_audio(t)}"
            elif kind == "vad_stop":
                last_stop = t
                line = "🎤 you stopped"
            elif kind == "score":
                line = f"   Smart Turn {e['probability']:.2f} → {'finished' if e['finished'] else 'not sure, waiting'}"
            elif kind == "turn_start":
                line = f"▶  YOUR TURN starts  (by {e.get('by')})"
            elif kind == "turn_stop":
                line = f"⏹  YOUR TURN ends  (by {e.get('by')})" + (f": \"{short(e['text'])}\"" if e.get("text") else "")
            elif kind == "llm_in":
                rows = [f"→  to LLM ({e.get('total')} messages in context, {len(e['messages'])} new):"]
                for m in e["messages"]:
                    if m.get("tool_calls"):
                        rows.append(f"      [{m['role']}] tool call " + ", ".join(
                            f"{c['name']}({short(c['args'], 120)})" for c in m["tool_calls"]))
                    if m.get("text"):
                        rows.append(f"      [{m['role']}] {short(m['text'], 300)}")
                line = "\n".join(rows)
            elif kind == "llm_out":
                first = f"  (first token {e['first_token_s']:.2f} s)" if e.get("first_token_s") is not None else ""
                line = f"←  from LLM \"{short(e['text'], 300)}\"{first}" if e.get("text") else f"←  from LLM (no text){first}"
            elif kind == "tool":
                line = f"🔧 tool {e['name']}({short(json.dumps(e.get('args'), ensure_ascii=False), 200)})"
            elif kind == "tts":
                line = f"🔊 to voice  \"{short(e['text'], 200)}\""
            elif kind == "bot_start":
                line = f"🗣  AGENT speaking{at_audio(t)}"
                for i, row in enumerate(latency):
                    if i not in used_latency and abs(row["t"] - t) < 0.5:
                        used_latency.add(i)
                        line += f"\n            ⏱  {reply_breakdown(row)}"
                        break
            elif kind == "bot_stop":
                line = "🗣  agent stopped"
            elif kind == "interrupt":
                line = "✋ interruption: the agent was cut off / its reply dropped"
            elif kind == "error":
                line = f"❌ error: {e.get('error')}"
            elif kind == "note":
                line = f"📌 {e.get('text')}"
            else:
                line = f"{kind} {e}"
        indent = "\n" + " " * 11
        out.append(f"[{clock(t)}] " + line.replace("\n", indent))
    flush_partials()

    if missed:
        out += ["", f"⚠️  Must-ask topics not covered (from the extracted feedback): {', '.join(missed)}"]
    if latency:
        totals = sorted(r["total_ms"] for r in latency)
        out += ["", (f"Replies timed: {len(latency)}, median {totals[len(totals) // 2] / 1000:.2f} s, "
                     f"slowest {totals[-1] / 1000:.2f} s  (all stages: evals/latency_report.py --calls {call.name} --turns)")]
    return "\n".join(out)


def missed_must_ask(call_id: str) -> list[str]:
    """Must-ask topics the call's extracted feedback says nothing about (D69). Needs the database;
    empty if it can't be reached or the call hasn't been extracted yet."""
    try:
        import sys
        sys.path.insert(0, str(ROOT))
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
        import campaigns as cmp
        from db import database as db
        from web import queries as q
        with db.connect() as conn:
            call = q.call_detail(conn, call_id)
            if not call or not call.get("campaign_id"):
                return []
            cv = db.get_campaign_version(conn, call["campaign_id"], call["campaign_version"])
            return cmp.missed_must_ask(cv, call.get("feedback"))
    except Exception:  # noqa: BLE001  the timeline works without it
        return []


def calls_with_events() -> list[Path]:
    return sorted(d for d in CALLS.glob("*") if (d / "events.jsonl").exists())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("call", nargs="?", help="call id (default: the latest)")
    ap.add_argument("--partials", action="store_true", help="show every STT partial")
    ap.add_argument("--list", action="store_true", help="list recent calls with a timeline")
    args = ap.parse_args()
    calls = calls_with_events()
    if args.list:
        for c in calls[-15:]:
            print(c.name)
        return
    if args.call:
        call = CALLS / args.call
        if not call.exists():
            raise SystemExit(f"No call {args.call} in {CALLS}")
    elif calls:
        call = calls[-1]
    else:
        raise SystemExit("No calls with events.jsonl yet: make a call with the bot first.")
    print(timeline(call, args.partials, missed_must_ask(call.name)))


if __name__ == "__main__":
    main()
