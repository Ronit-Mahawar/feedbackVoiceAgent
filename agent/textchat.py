"""Text-mode call: the same prompt, tools and opener as the voice bot, typed in a terminal.

Why: iterating on conversation design through a microphone is slow and costs STT/TTS
money. This needs only the LLM key (ANTHROPIC_API_KEY or GEMINI_API_KEY, picked by
LLM_PROVIDER), and saves transcripts in a format extraction/normalize.py reads, so
Phase 3 extraction can be built and tested without making calls.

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

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call import CallState, NotCallable, load_campaign, load_customer, run_tool, tools_for  # noqa: E402
from system_notes import strip_system_notes  # noqa: E402
from goodbye import looks_like_goodbye  # noqa: E402
import campaigns as cmp  # noqa: E402
import guards  # noqa: E402
from reply_filters import ThinkStripper  # noqa: E402
import language as lang  # noqa: E402
from prompts import CALL_CONNECTED, build_system_prompt, opener  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env", override=True)
import llm_provider  # noqa: E402  (ROOT is on sys.path via call.py)


def speak(text: str):
    print(f"\n\033[36mAgent:\033[0m {text}")


# ---------- one backend per vendor ----------
# Each backend keeps the vendor's native message history (needed for multi-turn tool use:
# Anthropic thinking blocks, Gemini thought signatures) and exposes the same four calls.

class AnthropicChat:
    def __init__(self, system: str, first: str, model: str, tools: list[dict]):
        import anthropic
        self.client, self.system, self.model = anthropic.Anthropic(), system, model
        self.tools = [{
            "name": t["name"], "description": t["description"],
            "input_schema": {"type": "object", "properties": t["properties"],
                             "required": t["required"], "additionalProperties": False},
            "strict": True,
        } for t in tools]
        # Same shape as the voice bot's context: bracketed system note, then scripted opener.
        self.messages: list[dict] = [{"role": "user", "content": CALL_CONNECTED},
                                     {"role": "assistant", "content": first}]

    def reply(self, user_text: str | None):
        """Send the customer's line (or nothing, after tool results). Returns (texts, tool_calls)."""
        if user_text is not None:
            self.messages.append({"role": "user", "content": user_text})
        resp = self.client.messages.create(
            model=self.model, max_tokens=1024, system=self.system, tools=self.tools,
            output_config={"effort": "low"}, messages=self.messages,
        )
        # Append the full content (incl. thinking blocks) - required for multi-turn tool use.
        self.messages.append({"role": "assistant", "content": resp.content})
        texts = [b.text.strip() for b in resp.content if b.type == "text" and b.text.strip()]
        calls = [(b.id, b.name, b.input) for b in resp.content if b.type == "tool_use"]
        return texts, (calls if resp.stop_reason == "tool_use" else [])

    def tool_results(self, results: list[tuple]):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": json.dumps(res)}
            for cid, _name, res in results]})

    def agent_said(self, text: str):
        self.messages.append({"role": "assistant", "content": text})

    def transcript(self) -> list[dict]:
        return [m if isinstance(m["content"], str) else
                {**m, "content": [b if isinstance(b, dict) else b.model_dump(exclude_none=True)
                                  for b in m["content"]]}
                for m in self.messages]


class GeminiChat:
    def __init__(self, system: str, first: str, model: str, tools: list[dict]):
        from google import genai
        from google.genai import types
        self.types, self.model = types, model
        self.client = genai.Client(api_key=llm_provider.api_key())
        self.config = types.GenerateContentConfig(
            system_instruction=system,
            tools=[types.Tool(function_declarations=[types.FunctionDeclaration(
                name=t["name"], description=t["description"],
                parameters_json_schema={"type": "object", "properties": t["properties"],
                                        "required": t["required"]},
            ) for t in tools])],
            # Lowest thinking level = fastest reply, same as the voice bot (D32).
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
            # We run the tools ourselves, so the SDK must not try to.
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self.contents = [self._content("user", text=CALL_CONNECTED),
                         self._content("model", text=first)]
        # Portable log in Pipecat's (OpenAI-style) format, which normalize.py already reads.
        self.log: list[dict] = [{"role": "user", "content": CALL_CONNECTED},
                                {"role": "assistant", "content": first}]

    def _content(self, role: str, text: str):
        return self.types.Content(role=role, parts=[self.types.Part(text=text)])

    def reply(self, user_text: str | None):
        if user_text is not None:
            self.contents.append(self._content("user", user_text))
            self.log.append({"role": "user", "content": user_text})
        resp = self.client.models.generate_content(
            model=self.model, contents=self.contents, config=self.config)
        if not resp.candidates or resp.candidates[0].content is None:
            raise RuntimeError(f"Gemini returned no reply: {resp.prompt_feedback}")
        # Keep the model's turn untouched: it carries the thought signatures Gemini
        # needs to see again on the next request after a function call.
        content = resp.candidates[0].content
        self.contents.append(content)
        parts = content.parts or []
        texts = [p.text.strip() for p in parts if p.text and not p.thought and p.text.strip()]
        calls = [(p.function_call.id, p.function_call.name, dict(p.function_call.args or {}))
                 for p in parts if p.function_call]
        entry = {"role": "assistant", "content": " ".join(texts)}
        if calls:
            entry["tool_calls"] = [{"id": cid, "type": "function",
                                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}
                                   for cid, name, args in calls]
        self.log.append(entry)
        return texts, calls

    def tool_results(self, results: list[tuple]):
        t = self.types
        self.contents.append(t.Content(role="user", parts=[
            t.Part(function_response=t.FunctionResponse(id=cid, name=name, response=res))
            for cid, name, res in results]))
        self.log += [{"role": "tool", "tool_call_id": cid, "content": json.dumps(res)}
                     for cid, _name, res in results]

    def agent_said(self, text: str):
        self.contents.append(self._content("model", text))
        self.log.append({"role": "assistant", "content": text})

    def transcript(self) -> list[dict]:
        return self.log


def strip_think(text: str) -> str:
    """The whole reply is here (not streamed), so a draft before a stray "</think>" goes too."""
    low = text.lower()
    if "</think>" in low and "<think>" not in low[:low.find("</think>")]:
        text = text[low.rfind("</think>") + len("</think>"):]
    s = ThinkStripper()
    return s.feed(text) + s.flush()


class SarvamChat:
    """Sarvam's LLM over its OpenAI-compatible API (D56). Takes a guard note and a forced tool."""

    extra: dict = {}

    def __init__(self, system: str, first: str, model: str, tools: list[dict]):
        self.client = self._client()
        self.model = model
        self.tools = [{"type": "function", "function": {
            "name": t["name"], "description": t["description"],
            "parameters": {"type": "object", "properties": t["properties"], "required": t["required"]}}}
            for t in tools]
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": CALL_CONNECTED},
                         {"role": "assistant", "content": first}]

    def reply(self, user_text: str | None, note: str | None = None, force: str | None = None):
        if user_text is not None:
            self.messages.append({"role": "user", "content": user_text})
        if note:
            self.messages.append({"role": "user", "content": note})
        kw = {"tool_choice": {"type": "function", "function": {"name": force}}} if force else {}
        msg = self.client.chat.completions.create(model=self.model, messages=self.messages, tools=self.tools,
                                                  max_tokens=512, **self.extra, **kw).choices[0].message
        calls = [(tc.id, tc.function.name, json.loads(tc.function.arguments or "{}")) for tc in msg.tool_calls or []]
        entry = {"role": "assistant", "content": msg.content or ""}
        if msg.tool_calls:
            entry["tool_calls"] = [{"id": tc.id, "type": "function",
                                    "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                                   for tc in msg.tool_calls]
        self.messages.append(entry)
        text = strip_think(msg.content or "").strip()  # as the voice bot's ThinkFilter (D61)
        return ([text] if text else []), calls

    def tool_results(self, results: list[tuple]):
        self.messages += [{"role": "tool", "tool_call_id": cid, "content": json.dumps(res)}
                          for cid, _name, res in results]

    def agent_said(self, text: str):
        self.messages.append({"role": "assistant", "content": text})

    def transcript(self) -> list[dict]:
        return self.messages[1:]  # without the system prompt, like the other backends

    @staticmethod
    def _client():
        import openai
        key = os.environ["SARVAM_API_KEY"]
        return openai.OpenAI(api_key=key, base_url="https://api.sarvam.ai/v1",
                             default_headers={"api-subscription-key": key})


class GroqChat(SarvamChat):
    """Qwen on Groq, same OpenAI-compatible API, reasoning off (D59)."""

    extra = {"reasoning_effort": "none", "extra_body": {"reasoning_format": "hidden"}}  # D61

    @staticmethod
    def _client():
        import openai
        return openai.OpenAI(api_key=os.environ["GROQ_API_KEY"], base_url="https://api.groq.com/openai/v1")


BACKENDS = {"anthropic": AnthropicChat, "gemini": GeminiChat, "sarvam": SarvamChat, "groq": GroqChat}


class TextCall:
    def __init__(self, customer: dict):
        self.provider, self.model = llm_provider.live_provider(), llm_provider.model("live")
        cv = load_campaign(customer)  # same campaign version for the whole call (D37)
        agent, length = cmp.agent_of(cv), cmp.length_of(cv)  # as the voice bot does (D68)
        self.state = CallState(customer=customer, campaign_id=cv["campaign_id"],
                               campaign_version=cv["version"], language=lang.start_language(customer, cv),
                               gender=agent["gender"], wrap_at=length["wrap_at"], end_at=length["end_at"],
                               must_ask=[t["name"] for t in cmp.must_ask(cv)],
                               context=cmp.call_context(cv))
        first = opener(customer, cv)
        self.chat = BACKENDS[self.provider](build_system_prompt(customer, cv), first, self.model,
                                            tools_for(cv, self.state.language))
        self.started = time.time()
        self.answers = 0
        self.latencies_ms: list[int] = []
        speak(first)

    def customer_says(self, text: str):
        # The ticket number follows the language; the tools stay as they started (D54).
        self.state.language = lang.detect(text) or self.state.language
        # Sarvam and Groq get the code-enforced rules, as in the voice bot (D56, D59).
        self.answers += guards.is_answer(text)  # fragments and questions don't count (D58)
        g = guards.check(text, self.state, self.answers) if self.provider in llm_provider.GUARDED else guards.Guard()
        if g.note:
            self.state.guards_used.append(g.rule)
        pending: str | None = text
        while True:
            t0 = time.perf_counter()
            if g.note:
                texts, calls = self.chat.reply(pending, note=g.note, force=g.force_tool)
                g = guards.Guard()  # note and forced tool: first request of the turn only
            else:
                texts, calls = self.chat.reply(pending)
            pending = None
            self.latencies_ms.append(round((time.perf_counter() - t0) * 1000))
            for t in texts:
                speak(strip_system_notes(t))  # same guard as the voice bot (D34)
            if not calls:
                if texts and looks_like_goodbye(texts[-1]) and not self.state.ended:
                    # Text has no silence to wait for: just flag what the voice bot would do (D35).
                    print("   \033[33m⚠ goodbye without end_call: the voice bot would hang up "
                          "after 3 s of silence\033[0m")
                return
            results = []
            for cid, name, args in calls:
                result = run_tool(self.state, name, args)
                print(f"   \033[33m🔧 {name}({json.dumps(args, ensure_ascii=False)}) -> {result}\033[0m")
                results.append((cid, name, result))
            self.chat.tool_results(results)
            if self.state.ended:
                # Voice bot speaks this via TTS and Pipecat appends it to the context;
                # mirror that here so text transcripts have the same shape.
                speak(self.state.goodbye)
                self.chat.agent_said(self.state.goodbye)
                return

    def save(self) -> Path:
        call_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-text"
        out = ROOT / "calls" / call_id
        out.mkdir(parents=True, exist_ok=True)
        (out / "transcript.json").write_text(json.dumps({
            "call_id": call_id, "channel": "text", "customer_id": self.state.customer["id"],
            "llm": f"{self.provider}/{self.model}",
            "duration_s": round(time.time() - self.started), "state": self.state.to_dict(),
            "llm_latency_ms": self.latencies_ms, "messages": self.chat.transcript(),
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
    try:
        if not llm_provider.api_key():
            sys.exit(f"Set {llm_provider.api_key_var()} in .env (LLM_PROVIDER={llm_provider.provider()})")
        if not os.getenv(llm_provider.live_api_key_var()):
            sys.exit(f"Set {llm_provider.live_api_key_var()} in .env (live agent: {llm_provider.live_provider()})")
    except RuntimeError as e:
        sys.exit(str(e))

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
