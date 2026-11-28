"""Text-mode call: the same prompt, tools and opener as the voice bot, typed in a terminal.

Why: iterating on conversation design through a microphone is slow and costs STT/TTS
money. This needs only ANTHROPIC_API_KEY, and saves transcripts in the same format as
the voice bot, so Phase 3 extraction can be built and tested without making calls.

Usage:
    uv run python agent/textchat.py                    # interactive, customer c001
    uv run python agent/textchat.py --customer c003
    uv run python agent/textchat.py --script lines.txt # one customer line per row (non-interactive)
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import anthropic
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call import TOOLS, CallState, NotCallable, load_customer, run_tool  # noqa: E402
from prompts import CALL_CONNECTED, build_system_prompt, opener  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)
MODEL = os.getenv("LIVE_MODEL", "claude-haiku-5-5")


def anthropic_tools() -> list[dict]:
    return [{
        "name": t["name"],
        "description": t["description"],
        "input_schema": {"type": "object", "properties": t["properties"],
                         "required": t["required"], "additionalProperties": False},
        "strict": True,
    } for t in TOOLS]


def speak(text: str):
    print(f"\n\033[36mMaya:\033[0m {text}")


class TextCall:
    def __init__(self, customer: dict):
        self.client = anthropic.Anthropic()
        self.state = CallState(customer=customer)
        self.system = build_system_prompt(customer)
        self.tools = anthropic_tools()
        first = opener(customer)
        # Same shape as the voice bot's context: bracketed system note, then scripted opener.
        self.messages: list[dict] = [{"role": "user", "content": CALL_CONNECTED},
                                     {"role": "assistant", "content": first}]
        self.started = time.time()
        self.latencies_ms: list[int] = []
        speak(first)

    def customer_says(self, text: str):
        self.messages.append({"role": "user", "content": text})
        while True:
            t0 = time.perf_counter()
            resp = self.client.messages.create(
                model=MODEL, max_tokens=1024, system=self.system, tools=self.tools,
                output_config={"effort": "low"}, messages=self.messages,
            )
            self.latencies_ms.append(round((time.perf_counter() - t0) * 1000))
            # Append the full content (incl. thinking blocks) - required for multi-turn tool use.
            self.messages.append({"role": "assistant", "content": resp.content})
            for block in resp.content:
                if block.type == "text" and block.text.strip():
                    speak(block.text.strip())
            if resp.stop_reason != "tool_use":
                return
            results = []
            for block in resp.content:
                if block.type == "tool_use":
                    result = run_tool(self.state, block.name, block.input)
                    print(f"   \033[33m🔧 {block.name}({json.dumps(block.input, ensure_ascii=False)})"
                          f" -> {result}\033[0m")
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": json.dumps(result)})
            self.messages.append({"role": "user", "content": results})
            if self.state.ended:
                # Voice bot speaks this via TTS and Pipecat appends it to the context;
                # mirror that here so text transcripts have the same shape.
                speak(self.state.goodbye)
                self.messages.append({"role": "assistant", "content": self.state.goodbye})
                return

    def save(self) -> Path:
        call_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-text"
        out = ROOT / "calls" / call_id
        out.mkdir(parents=True, exist_ok=True)
        messages = [m if isinstance(m["content"], str) else
                    {**m, "content": [b if isinstance(b, dict) else b.model_dump(exclude_none=True)
                                      for b in m["content"]]}
                    for m in self.messages]
        (out / "transcript.json").write_text(json.dumps({
            "call_id": call_id, "channel": "text", "customer_id": self.state.customer["id"],
            "duration_s": round(time.time() - self.started), "state": self.state.to_dict(),
            "llm_latency_ms": self.latencies_ms, "messages": messages,
        }, indent=2, ensure_ascii=False))
        return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--customer", default=os.getenv("CUSTOMER_ID", "c001"))
    ap.add_argument("--script", type=Path, help="file with one customer line per row")
    ap.add_argument("--no-extract", action="store_true", help="skip post-call feedback extraction")
    args = ap.parse_args()

    try:
        customer = load_customer(args.customer)
    except NotCallable as e:
        sys.exit(str(e))
    if not os.getenv("ANTHROPIC_API_KEY"):
        sys.exit("Set ANTHROPIC_API_KEY in .env")

    call = TextCall(customer)
    lines = iter(args.script.read_text().splitlines()) if args.script else None
    try:
        while not call.state.ended:
            if lines is not None:
                text = next(lines, None)
                if text is None:
                    break
                print(f"\n\033[32mYou:\033[0m {text}")
            else:
                text = input("\n\033[32mYou:\033[0m ")
            if text.strip():
                call.customer_says(text.strip())
    except (KeyboardInterrupt, EOFError):
        call.state.outcome = call.state.outcome or "customer_hung_up"
    out = call.save()
    print(f"\n--- call ended: outcome={call.state.outcome} callback={call.state.callback_time} "
          f"escalations={len(call.state.escalations)}\n--- saved {out}/transcript.json")
    if call.latencies_ms:
        s = sorted(call.latencies_ms)
        print(f"--- LLM latency (full response, not first token): median {s[len(s)//2]} ms, max {s[-1]} ms")
    if not args.no_extract:
        from extraction.ingest import ingest_call
        print("--- extracting feedback...")
        print(json.dumps(ingest_call(out), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
