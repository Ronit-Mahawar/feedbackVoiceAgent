"""Turn a saved transcript into clean speaker turns.

Two raw formats reach us:
  * voice bot  - Pipecat's universal context (OpenAI-like): string or [{type:text}] content,
                 assistant `tool_calls`, `tool`-role results, `developer`-role notes.
  * text chat  - Anthropic content blocks: thinking / text / tool_use / tool_result,
                 or, with LLM_PROVIDER=gemini, the same OpenAI-like format as the voice bot.

Output: [{"speaker": "agent" | "customer" | "system", "text": str}]
  - thinking blocks and tool results are dropped (never customer speech)
  - tool calls become system events like "[tool] escalate_to_human: issue=..."
  - bracketed notes ("[call connected]") are system, even though they are stored as
    role=user (Claude requires it - see decision.md D18)
"""
import json
import re

_BRACKETED = re.compile(r"^\s*\[.*\]\s*$", re.DOTALL)


def _texts(content) -> list[str]:
    if content is None:
        return []
    if isinstance(content, str):
        return [content]
    out = []
    for block in content:
        if isinstance(block, str):
            out.append(block)
        elif block.get("type") == "text":
            out.append(block.get("text", ""))
    return out


def _tool_event(name: str, args) -> dict:
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            args = {"raw": args}
    arg_text = ", ".join(f"{k}={v}" for k, v in (args or {}).items())
    return {"speaker": "system", "text": f"[tool] {name}: {arg_text}"}


def normalize(messages: list[dict]) -> list[dict]:
    turns: list[dict] = []

    def add(speaker: str, text: str):
        text = text.strip()
        if not text:
            return
        if speaker == "customer" and _BRACKETED.match(text):
            speaker = "system"
        # Merge consecutive same-speaker fragments (STT can split one utterance in two).
        if turns and turns[-1]["speaker"] == speaker and speaker != "system":
            turns[-1]["text"] += " " + text
        else:
            turns.append({"speaker": speaker, "text": text})

    for m in messages:
        if not isinstance(m, dict):
            # Provider-specific entries (e.g. a stringified Gemini thought signature in calls
            # saved before the bot filtered them) are bookkeeping, never conversation.
            continue
        role = m.get("role")
        content = m.get("content")
        if role in ("system", "developer"):
            for t in _texts(content):
                add("system", t)
        elif role == "user":
            for t in _texts(content):  # tool_result blocks are skipped by _texts
                add("customer", t)
        elif role == "assistant":
            for t in _texts(content):
                add("agent", t)
            if isinstance(content, list):  # Anthropic tool_use blocks
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        turns.append(_tool_event(b["name"], b.get("input")))
            for call in m.get("tool_calls") or []:  # Pipecat / OpenAI style
                fn = call.get("function", {})
                turns.append(_tool_event(fn.get("name", "?"), fn.get("arguments")))
        # role == "tool": result payloads are bookkeeping, not conversation
    return turns


def customer_word_count(turns: list[dict]) -> int:
    return sum(len(t["text"].split()) for t in turns if t["speaker"] == "customer")


def render(turns: list[dict]) -> str:
    """Plain-text transcript for the extraction prompt."""
    label = {"agent": "AGENT", "customer": "CUSTOMER", "system": "SYSTEM"}
    return "\n".join(f"{label[t['speaker']]}: {t['text']}" for t in turns)
