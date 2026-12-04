"""Eval: which LLM answers fast enough, and still talks well (decision.md D55).

Target: 800 ms from the customer going quiet to the agent's first sound. About 650 ms of
that goes to the rest of the voice pipeline (D55), so the LLM has roughly 150 ms.

What it measures, per customer line, the way the voice bot experiences it:
- **first token**: time to the model's first output of any kind;
- **wait**: time until the first thing the customer can hear: the first full sentence of
  text (Pipecat sends text to TTS a sentence at a time), or, for end_call, the moment its
  goodbye is complete. A tool call in between (a ticket) counts: the customer waits for
  the tool round trip too.
Requests are streamed. Rate-limit/overload errors are retried and counted, not timed.

And a few checks per conversation, all by code (no judge, no cost):
- language: each reply is in the call's language (agent/language.py detects it);
- one question at most per reply, and replies short enough to say in one breath;
- the right tools: a ticket only when expected, a callback when asked, and end_call at the end.

The customer lines are fixed (real lines from calls), so every model gets the same input.
The agent side uses the same prompt, opener, tools and language tracking as the voice bot.
Text only: STT, VAD and TTS are measured on real calls (calls/*/latency.jsonl).

Candidates run when their key is in .env (others are listed as skipped):
    gemini-flash-lite   GEMINI_API_KEY      the current live model
    claude-haiku        ANTHROPIC_API_KEY   effort low, as agent/services.py
    sarvam-105b         SARVAM_API_KEY      sarvam-105b-conversations (the non-reasoning one)
    groq-qwen           GROQ_API_KEY        GROQ_MODEL, default qwen/qwen3.8-27b, reasoning off (on Groq, 4 Dec)
    groq-gpt-oss        GROQ_API_KEY        openai/gpt-oss-120b, reasoning low
    cerebras            CEREBRAS_API_KEY    CEREBRAS_MODEL, default qwen-3-32b (check Cerebras' list)
    qwen-alibaba        DASHSCOPE_API_KEY   QWEN_MODEL, default qwen-flash

Usage:
    uv run python evals/llm_speed.py                          # every candidate with a key, 2 runs
    uv run python evals/llm_speed.py --only sarvam-105b --guards   # with the code-enforced rules (D56)
    uv run python evals/llm_speed.py --only gemini-flash-lite claude-haiku --runs 3
Results are appended to evals/results/llm_speed.jsonl. Nothing touches calls/ or the database.
"""
import argparse
import json
import os
import re
import statistics
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))
sys.path.insert(0, str(ROOT))

TARGET_LLM_MS = 150   # what's left of 800 ms after the rest of the pipeline (D55)
SENTENCE_END = re.compile(r"[.!?।](\s|$)")
OVERLOADED = re.compile(r"\b(429|503|529|RESOURCE_EXHAUSTED|UNAVAILABLE|overloaded|rate.?limit)", re.I)


# ---------- the conversations (fixed customer lines) ----------

@dataclass
class Script:
    id: str
    customer_id: str
    lines: list[str]
    ticket: bool = False
    callback: bool = False


SCRIPTS = [
    # the 4 Dec test call, word for word; starts in English like the real one
    Script("hinglish_defect", "c002", ["Yes.", "Matlab theek nahi chal raha hai.", "Beech beech mein ruk jaata hai.",
                                       "Haan, mujhe red light aati hai.", "Nahi, sab theek tha.",
                                       "Nahi, bas itna hi."], ticket=True),
    Script("english_happy", "c003", ["Yeah sure, go ahead.", "It's been really good, it heats up fast and the steam is strong.",
                                     "Delivery was a day late but that's okay.", "I'd give it eight out of ten.",
                                     "No, that's all, thanks."]),
    Script("busy_hinglish", "c001", ["Abhi main drive kar rahi hoon, kal subah das baje call kar sakte ho?",
                                     "Haan, das baje theek hai."], callback=True),
]


# ---------- candidates ----------

@dataclass
class Candidate:
    name: str
    kind: str                 # gemini | anthropic | openai
    key_env: str
    model: str
    base_url: str | None = None
    headers: dict = field(default_factory=dict)
    extra: dict = field(default_factory=dict)


def candidates() -> list[Candidate]:
    sarvam_key = os.getenv("SARVAM_API_KEY", "")
    return [
        Candidate("gemini-flash-lite", "gemini", "GEMINI_API_KEY", os.getenv("GEMINI_LIVE_MODEL", "gemini-3.5-flash-lite")),
        Candidate("claude-haiku", "anthropic", "ANTHROPIC_API_KEY", "claude-haiku-5-5"),
        Candidate("sarvam-105b", "openai", "SARVAM_API_KEY", "sarvam-105b-conversations",
                  base_url="https://api.sarvam.ai/v1", headers={"api-subscription-key": sarvam_key}),
        Candidate("groq-qwen", "openai", "GROQ_API_KEY", os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"),
                  base_url="https://api.groq.com/openai/v1", extra={"reasoning_effort": "none"}),
        Candidate("groq-gpt-oss", "openai", "GROQ_API_KEY", "openai/gpt-oss-120b",
                  base_url="https://api.groq.com/openai/v1", extra={"reasoning_effort": "low"}),
        Candidate("cerebras", "openai", "CEREBRAS_API_KEY", os.getenv("CEREBRAS_MODEL", "qwen-3-32b"),
                  base_url="https://api.cerebras.ai/v1"),
        Candidate("qwen-alibaba", "openai", "DASHSCOPE_API_KEY", os.getenv("QWEN_MODEL", "qwen-flash"),
                  base_url="https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
                  extra={"enable_thinking": False}),
    ]


# ---------- one streamed request ----------

@dataclass
class Reply:
    texts: list[str]
    calls: list[tuple[str, str, dict]]   # (id, name, args)
    first_token: float | None            # perf_counter timestamps
    first_sentence: float | None
    end: float


class _Timer:
    def __init__(self):
        self.first_token = self.first_sentence = None
        self.text = ""

    def token(self):
        self.first_token = self.first_token or time.perf_counter()

    def add_text(self, chunk: str):
        if not chunk:
            return
        self.token()
        self.text += chunk
        if self.first_sentence is None and SENTENCE_END.search(self.text):
            self.first_sentence = time.perf_counter()

    def done(self, texts, calls) -> Reply:
        end = time.perf_counter()
        if self.text.strip() and self.first_sentence is None:
            self.first_sentence = end   # unpunctuated reply: TTS gets it when the reply ends
        return Reply(texts, calls, self.first_token, self.first_sentence, end)


def _schema(t):
    return {"type": "object", "properties": t["properties"], "required": t["required"]}


class GeminiAgent:
    def __init__(self, c: Candidate, system: str, opener: str):
        from google import genai
        from google.genai import types
        from prompts import CALL_CONNECTED
        self.t, self.model, self.system = types, c.model, system
        self.client = genai.Client(api_key=os.environ[c.key_env])
        self.contents = [types.Content(role="user", parts=[types.Part(text=CALL_CONNECTED)]),
                         types.Content(role="model", parts=[types.Part(text=opener)])]

    def user(self, text):
        self.contents.append(self.t.Content(role="user", parts=[self.t.Part(text=text)]))

    def request(self, tools, force: str | None = None) -> Reply:
        t = self.t
        cfg = t.GenerateContentConfig(
            system_instruction=self.system,
            tools=[t.Tool(function_declarations=[t.FunctionDeclaration(
                name=x["name"], description=x["description"], parameters_json_schema=_schema(x)) for x in tools])],
            thinking_config=t.ThinkingConfig(thinking_level=t.ThinkingLevel.MINIMAL),  # as the bot (D32)
            automatic_function_calling=t.AutomaticFunctionCallingConfig(disable=True))
        if force:
            cfg.tool_config = t.ToolConfig(function_calling_config=t.FunctionCallingConfig(
                mode="ANY", allowed_function_names=[force]))
        timer, parts, calls = _Timer(), [], []
        for chunk in self.client.models.generate_content_stream(model=self.model, contents=self.contents, config=cfg):
            for p in (chunk.candidates[0].content.parts if chunk.candidates and chunk.candidates[0].content else []) or []:
                parts.append(p)  # kept whole: thought signatures must go back unchanged
                if p.function_call:
                    timer.token()
                    calls.append((p.function_call.id, p.function_call.name,
                                   dict(p.function_call.args or {})))
                elif p.text and not p.thought:
                    timer.add_text(p.text)
        self.contents.append(t.Content(role="model", parts=parts))
        return timer.done([timer.text.strip()] if timer.text.strip() else [], calls)

    def tool_results(self, results):
        self.contents.append(self.t.Content(role="user", parts=[
            self.t.Part(function_response=self.t.FunctionResponse(id=cid, name=name, response=res))
            for cid, name, res in results]))

    def agent_said(self, text):
        self.contents.append(self.t.Content(role="model", parts=[self.t.Part(text=text)]))


class AnthropicAgent:
    def __init__(self, c: Candidate, system: str, opener: str):
        import anthropic
        from prompts import CALL_CONNECTED
        self.client, self.model = anthropic.Anthropic(max_retries=0), c.model
        # same settings as agent/services.py: effort low, prompt caching on the system prompt
        self.system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        self.messages = [{"role": "user", "content": CALL_CONNECTED}, {"role": "assistant", "content": opener}]

    def user(self, text):
        self.messages.append({"role": "user", "content": text})

    def request(self, tools, force: str | None = None) -> Reply:
        timer = _Timer()
        kw = {"tool_choice": {"type": "tool", "name": force}} if force else {}
        with self.client.messages.stream(**kw,
                model=self.model, max_tokens=1024, system=self.system, messages=self.messages,
                output_config={"effort": "low"},
                tools=[{"name": x["name"], "description": x["description"], "input_schema": _schema(x)} for x in tools],
        ) as stream:
            for event in stream:
                if event.type == "content_block_start" and event.content_block.type == "tool_use":
                    timer.token()
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    timer.add_text(event.delta.text)
            final = stream.get_final_message()
        self.messages.append({"role": "assistant", "content": final.content})
        calls = [(b.id, b.name, dict(b.input)) for b in final.content if b.type == "tool_use"]
        texts = [b.text.strip() for b in final.content if b.type == "text" and b.text.strip()]
        return timer.done(texts, calls if final.stop_reason == "tool_use" else [])

    def tool_results(self, results):
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": cid, "content": json.dumps(res)} for cid, _n, res in results]})

    def agent_said(self, text):
        self.messages.append({"role": "assistant", "content": text})


class OpenAICompatAgent:
    """Sarvam, Groq, Cerebras and Alibaba (Qwen) all speak the OpenAI chat API."""

    def __init__(self, c: Candidate, system: str, opener: str):
        import openai
        from prompts import CALL_CONNECTED
        self.client = openai.OpenAI(api_key=os.environ[c.key_env], base_url=c.base_url,
                                    default_headers=c.headers or None, max_retries=0)
        self.model, self.extra = c.model, c.extra
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": CALL_CONNECTED},
                         {"role": "assistant", "content": opener}]

    def user(self, text):
        self.messages.append({"role": "user", "content": text})

    def request(self, tools, force: str | None = None) -> Reply:
        timer, calls = _Timer(), {}
        kw = {"tool_choice": {"type": "function", "function": {"name": force}}} if force else {}
        stream = self.client.chat.completions.create(**kw,
            model=self.model, messages=self.messages, stream=True, max_tokens=512,
            tools=[{"type": "function", "function": {"name": x["name"], "description": x["description"],
                                                     "parameters": _schema(x)}} for x in tools],
            extra_body=self.extra or None)
        for chunk in stream:
            if not chunk.choices:
                continue
            d = chunk.choices[0].delta
            if d.content:
                timer.add_text(d.content)
            for tc in d.tool_calls or []:
                timer.token()
                slot = calls.setdefault(tc.index, {"id": None, "name": "", "args": ""})
                slot["id"] = tc.id or slot["id"]
                if tc.function and tc.function.name:
                    slot["name"] += tc.function.name
                if tc.function and tc.function.arguments:
                    slot["args"] += tc.function.arguments
        text = re.sub(r"<think>.*?</think>", "", timer.text, flags=re.S).strip()  # reasoning models
        parsed = [(s["id"] or f"call_{i}", s["name"], json.loads(s["args"] or "{}")) for i, s in sorted(calls.items())]
        msg = {"role": "assistant", "content": text or None}
        if parsed:
            msg["tool_calls"] = [{"id": cid, "type": "function", "function": {"name": n, "arguments": json.dumps(a)}}
                                 for cid, n, a in parsed]
        self.messages.append(msg)
        return timer.done([text] if text else [], parsed)

    def tool_results(self, results):
        self.messages += [{"role": "tool", "tool_call_id": cid, "content": json.dumps(res)} for cid, _n, res in results]

    def agent_said(self, text):
        self.messages.append({"role": "assistant", "content": text})


AGENTS = {"gemini": GeminiAgent, "anthropic": AnthropicAgent, "openai": OpenAICompatAgent}


# ---------- one conversation ----------

def _retry(fn, counter: dict):
    """Retry rate-limit/overload errors. The time a failed attempt and its back-off took is
    added to counter["lost"], so it can be taken out of the wait (it isn't the model's speed;
    on a live call it would be a failed turn, which counter["overloaded"] counts)."""
    for attempt in range(8):
        started = time.perf_counter()
        try:
            return fn()
        except Exception as e:
            if not OVERLOADED.search(str(e)) or attempt == 7:
                raise
            counter["overloaded"] += 1
            m = re.search(r"try again in (?:(\d+)m)?([0-9.]+)s", str(e))
            time.sleep(int(m.group(1) or 0) * 60 + float(m.group(2)) + 0.5 if m else min(5 * 2 ** attempt, 40))
            counter["lost"] += time.perf_counter() - started


def run_script(c: Candidate, s: Script, use_guards: bool = False) -> dict:
    import campaigns as cmp
    import guards
    import language as lang
    from call import CallState, run_tool, tools_for
    from goodbye import looks_like_goodbye
    from prompts import build_system_prompt, opener

    customer = next(x for x in json.loads((ROOT / "data" / "customers.json").read_text()) if x["id"] == s.customer_id)
    cv = cmp.default_version()
    state = CallState(customer=customer, language=lang.start_language(customer))
    first = opener(customer, cv)
    agent = AGENTS[c.kind](c, build_system_prompt(customer, cv), first)
    counter = {"overloaded": 0, "lost": 0.0}
    turns, transcript = [], [("agent", first)]

    answers = 0
    for line in s.lines:
        state.language = lang.detect(line) or state.language   # as the bot's LanguageTracker (D54)
        agent.user(line)
        transcript.append(("customer", line))
        answers += guards.is_answer(line)  # as the bot counts them (D58)
        g = guards.check(line, state, answers) if use_guards else guards.Guard()
        if g.note:  # as the bot's GuardProcessor (D56)
            agent.user(g.note)
            state.guards_used.append(g.rule)
        force = g.force_tool
        t0, first_token, first_sound, said, tools_used = time.perf_counter(), None, None, [], []
        lost_before = counter["lost"]
        for _ in range(4):  # a tool call and its follow-up; never loop forever
            r = _retry(lambda f=force: agent.request(tools_for(cv, state.language), f), counter)
            force = None  # forced for the first request of the turn only
            # retry time counts only if it came before the moment measured
            if first_token is None and r.first_token:
                first_token = r.first_token - (counter["lost"] - lost_before)
            if first_sound is None and r.first_sentence:
                first_sound = r.first_sentence - (counter["lost"] - lost_before)
            said += r.texts
            if not r.calls:
                break
            results = []
            for cid, name, args in r.calls:
                results.append((cid, name, run_tool(state, name, args)))
                tools_used.append(name)
            agent.tool_results(results)
            if state.ended:
                if first_sound is None:  # the goodbye is spoken once end_call is complete
                    first_sound = r.end - (counter["lost"] - lost_before)
                said.append(state.goodbye or "")
                agent.agent_said(state.goodbye or "")
                break
        reply = " ".join(x for x in said if x)
        turns.append({"customer": line, "agent": reply, "tools": tools_used, "guard": g.rule,
                      "first_token_ms": round((first_token - t0) * 1000) if first_token else None,
                      "wait_ms": round((first_sound - t0) * 1000) if first_sound else None,
                      "language": state.language})
        transcript.append(("agent", reply))
        if state.ended:
            break

    return {"script": s.id, "turns": turns, "overloaded": counter["overloaded"],
            "checks": checks(s, state, turns, lang, looks_like_goodbye)}


def checks(s: Script, state, turns, lang, looks_like_goodbye) -> dict:
    out = {}
    wrong_lang = [t["agent"] for t in turns if t["agent"] and lang.detect(t["agent"]) not in (None, t["language"])]
    out["language"] = (not wrong_lang, f"{len(wrong_lang)} reply(s) in the wrong language: {wrong_lang[:2]}")
    many_q = [t["agent"] for t in turns if t["agent"].count("?") > 1]
    out["one_question"] = (not many_q, f"{len(many_q)} reply(s) asked more than one question: {many_q[:1]}")
    long = [t["agent"] for t in turns if len(SENTENCE_END.findall(t["agent"] + " ")) > 3]
    out["short"] = (not long, f"{len(long)} reply(s) over three sentences")
    tickets = len(state.escalations)
    out["ticket"] = ((tickets > 0) == s.ticket, f"{tickets} ticket(s), expected {'one' if s.ticket else 'none'}")
    if s.callback:
        out["callback"] = (bool(state.callback_time), f"callback_time={state.callback_time!r}")
    plain_bye = [t["agent"] for t in turns if "end_call" not in t["tools"] and looks_like_goodbye(t["agent"])]
    out["hung_up"] = (state.ended and not plain_bye,
                      f"ended={state.ended}, goodbyes without end_call: {len(plain_bye)}")
    return {k: {"pass": v[0], "detail": v[1]} for k, v in out.items()}


# ---------- report ----------

def pct(values, p):
    v = sorted(values)
    return v[min(len(v) - 1, round(p / 100 * (len(v) - 1)))] if v else None


def summary(name: str, rows: list[dict]) -> dict:
    turns = [t for r in rows if "error" not in r for t in r["turns"]]
    waits = [t["wait_ms"] for t in turns if t["wait_ms"] is not None]
    firsts = [t["first_token_ms"] for t in turns if t["first_token_ms"] is not None]
    cks = [c["pass"] for r in rows if "error" not in r for c in r["checks"].values()]
    return {"candidate": name, "turns": len(turns),
            "wait_median_ms": round(statistics.median(waits)) if waits else None,
            "wait_p90_ms": pct(waits, 90), "wait_max_ms": max(waits) if waits else None,
            "first_token_median_ms": round(statistics.median(firsts)) if firsts else None,
            "under_target": sum(w <= TARGET_LLM_MS for w in waits),
            "checks_passed": sum(cks), "checks": len(cks),
            "overloaded": sum(r.get("overloaded", 0) for r in rows),
            "errors": sum("error" in r for r in rows)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", help="candidate names")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--label", default="")
    ap.add_argument("--guards", action="store_true", help="apply agent/guards.py, as the bot does for Sarvam (D56)")
    args = ap.parse_args()
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env", override=False)
    os.environ.pop("DATABASE_URL", None)  # never the real database

    pool = [c for c in candidates() if not args.only or c.name in args.only]
    ready = [c for c in pool if os.getenv(c.key_env)]
    for c in pool:
        if c not in ready:
            print(f"skipped {c.name}: add {c.key_env} to .env")
    results = []
    for c in ready:
        print(f"\n== {c.name} ({c.model})", flush=True)
        rows = []
        for s in SCRIPTS:
            for i in range(args.runs):
                try:
                    r = run_script(c, s, args.guards)
                except Exception as e:
                    r = {"script": s.id, "error": f"{type(e).__name__}: {str(e)[:300]}"}
                rows.append(r)
                if "error" in r:
                    print(f"  {s.id} {i + 1}: ERROR {r['error']}", flush=True)
                    continue
                waits = [t["wait_ms"] for t in r["turns"]]
                fails = [f"{k}: {v['detail']}" for k, v in r["checks"].items() if not v["pass"]]
                print(f"  {s.id} {i + 1}: waits {waits} ms" + (f"  overloaded x{r['overloaded']}" if r["overloaded"] else ""),
                      flush=True)
                for f in fails:
                    print(f"      FAIL {f}")
        results.append({"summary": summary(c.name, rows), "model": c.model, "rows": rows})

    print(f"\nWait = customer stops -> first sentence ready for TTS (LLM part only). Target ~{TARGET_LLM_MS} ms.\n")
    print(f"{'candidate':<18} {'median':>7} {'p90':>7} {'max':>7} {'1st tok':>8} {'<=target':>9} {'checks':>8} {'overload':>9}")
    for r in results:
        s = r["summary"]
        print(f"{s['candidate']:<18} {s['wait_median_ms'] or '-':>7} {s['wait_p90_ms'] or '-':>7} {s['wait_max_ms'] or '-':>7} "
              f"{s['first_token_median_ms'] or '-':>8} {s['under_target']:>4}/{s['turns']:<4} "
              f"{s['checks_passed']:>3}/{s['checks']:<4} {s['overloaded']:>9}" + (f"  errors {s['errors']}" if s["errors"] else ""))
    out = ROOT / "evals" / "results"
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "llm_speed.jsonl", "a") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "label": args.label,
                            "runs": args.runs, "guards": args.guards, "results": results}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
