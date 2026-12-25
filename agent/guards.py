"""Call rules enforced in code, for fast models that don't follow them from the prompt (decision.md D56).

The speed test (D55) found that the fast models (Sarvam's LLM, Qwen, gpt-oss) answer in about
0.3 s but often don't raise a ticket and don't hang up: after "No, that's all, thanks" they
asked one more question. So, before the LLM answers a customer turn, the code checks what
the customer just said:

- **Done** ("that's all", "bas itna hi", "bye"), in a short reply: the model must call
  end_call now (forced tool call), with a note to thank them and mention one thing they said.
- **Safety** (spark, shock, burn, smoke, fire, "jal gaya", "current laga") with no safety ticket
  yet: the model must call escalate_to_human now (forced), and is told to use trigger "safety".
- **Problem** (stopped, broken, leaking, "kaam nahi kar raha", "ruk jaata hai") with no ticket
  yet: a note to check the escalation triggers and escalate in this reply if one matches. Not
  forced: whether a problem matches a campaign's trigger is the model's call. On at most
  PROBLEM_NOTES turns per call: the first problem line is often vague ("theek nahi chal raha"),
  and the model rightly asks what's wrong; the details come on the next turn.
- **Long call** (D57): calls ran long because the model kept opening new topics (delivery,
  then the product, then "how could we improve?") after the customer had said what mattered.
  From the WRAP_AT-th real answer, a note says to stop opening topics and wrap up (one short
  follow-up on what they just said is allowed). From the END_AT-th, end_call is forced.
- **What counts** (D58): only real answers, i.e. replies with at least ANSWER_MIN_WORDS different
  words that aren't backchannels and that aren't a question. In the 4 Dec demos every fragment
  ("Aur kabhi kabhi...", "Aapki. Haan. Aapki.") and the "Haan" to the opener counted, so the
  wrap-up came within a minute, once right on the customer's question "Toh banaya kisne?".
  And a turn that is a question never wraps up or ends the call: the agent answers it first.

Each rule is a word list, so it can be wrong. "Done" only counts in a reply of at most
DONE_MAX_WORDS words with no question, so "bas itna hi problem hai ki..." isn't a goodbye.
Notes are bracketed, like the other system notes (D18), so extraction treats them as system
lines and the agent never reads them out (system_notes.py).
"""
import re
from dataclasses import dataclass

import language as lang
from interruptions import content_words, words_of

DONE_MAX_WORDS = 8
PROBLEM_NOTES = 2
WRAP_AT = 4   # real answers before the wrap-up note (D57/D58, default chosen by Claude)
END_AT = 6    # real answers before end_call is forced
ANSWER_MIN_WORDS = 3

_DONE = [r"\bbas itna hi\b", r"\bbas yahi\b", r"\bbas itna\b", r"\baur kuch nahi?\b", r"\bkuch aur nahi?\b",
         r"\bthat'?s all\b", r"\bthat'?s it\b", r"\bnothing (else|more)\b", r"\bno more\b",
         r"\b(good)?bye\b", r"\bbye bye\b", r"\balvida\b", r"\bphir milenge\b",
         r"\brakh(ta|ti) hoon\b", r"\bi'?m done\b", r"\bwe'?re done\b"]
_SAFETY = [r"\bspark", r"\bshock", r"\bcurrent (laga|maara|mara|aaya)", r"\bburn", r"\bjal (gaya|gayi|gaye|gya)",
           r"\bjala\b", r"\baag\b", r"\bfire\b", r"\bsmoke\b", r"\bdhu(a|aa)n", r"\bexplod", r"\bblast\b",
           r"\bphat (gaya|gayi)", r"\binjur", r"\bchot\b", r"\bpighal", r"\bmelt"]
_PROBLEM = [r"\bnot working\b", r"\bdoesn'?t work", r"\bstopped\b", r"\bstops\b", r"\bbroke", r"\bleak",
            r"\bdefect", r"\bfaulty\b", r"\bdamage", r"\berror\b", r"\bred light\b", r"\bkharab\b",
            r"\bband ho (jaata|jata|jaati|jati|gaya|gayi)", r"\bruk (jaata|jata|jaati|jati|gaya|gayi)", r"\brukta\b",
            r"\bkaam nahi?\b", r"\bnahi? chal (raha|rahi)", r"\bchal nahi? (raha|rahi)", r"\btheek nahi? chal",
            r"\btoot", r"\btut (gaya|gayi)", r"\bkhul (gaya|gayi)", r"\bukhad", r"\bnikal (gaya|gayi)"]


def _any(patterns: list[str], text: str) -> bool:
    t = (text or "").lower()
    return any(re.search(p, t) for p in patterns)


def is_done(text: str) -> bool:
    words = re.findall(r"[\w']+", text or "")
    return 0 < len(words) <= DONE_MAX_WORDS and "?" not in text and _any(_DONE, text)


def is_safety(text: str) -> bool:
    return _any(_SAFETY, text)


def is_problem(text: str) -> bool:
    return _any(_PROBLEM, text)


# Question words. "kya", "kab" and "kitna" are left out: they're in many statements
# ("pata nahi kya hua", "kab se kharab hai", "kitna accha hai").
_QUESTION = [r"\bkaun\b", r"\bkisne\b", r"\bkis(ko|ka|ki|ke|se)\b", r"\bkyun\b", r"\bkyon\b", r"\bkahan\b",
             r"^\s*(who|what|why|how|where|when|which|can you|could you|are you|do you)\b"]


def is_question(text: str) -> bool:
    return "?" in (text or "") or _any(_QUESTION, text)


def is_answer(text: str) -> bool:
    """A real answer, not a fragment ("Aur kabhi kabhi", "Aapki. Haan. Aapki.") or a question."""
    return len(set(content_words(words_of(text or "")))) >= ANSWER_MIN_WORDS and not is_question(text)


def count_answers(texts) -> int:
    return sum(1 for t in texts if is_answer(t))


@dataclass
class Guard:
    rule: str | None = None          # done | safety | problem | wrap | end
    note: str | None = None          # bracketed system note added after the customer's turn
    force_tool: str | None = None    # the tool the model must call in this reply


def check(text: str, state, answers: int = 0) -> Guard:
    """What to do before the LLM answers the customer's latest turn. `state` is the CallState;
    `answers` counts the customer's real answers so far (count_answers), this one included."""
    if state.ended:
        return Guard()
    speak = lang.name(state.language)
    tickets = [e.get("trigger") for e in state.escalations]
    if is_safety(text) and "safety" not in tickets:
        return Guard("safety", (f"[Safety issue: the customer described a possible hazard. Call escalate_to_human now "
                                f"with trigger \"safety\" and severity \"urgent\". Speak {speak}.]"), "escalate_to_human")
    if is_done(text):
        return Guard("done", (f"[The customer has said they're done. Call end_call now: thank them warmly and mention "
                              f"one specific thing they told you, in {speak}. Ask nothing more.]"), "end_call")
    if is_problem(text) and not tickets and state.guards_used.count("problem") < PROBLEM_NOTES:
        return Guard("problem", ("[The customer has described a problem with the product. If it matches one of the "
                                 "escalation triggers, briefly acknowledge it and call escalate_to_human in this reply. "
                                 f"Otherwise keep listening. Speak {speak}.]"))
    if is_question(text):
        return Guard()  # answer their question first; wrap up on a later turn
    if answers < getattr(state, "wrap_not_before", 0):
        return Guard()  # they talked through a goodbye (D65): hear them out before wrapping again
    wrap_at = getattr(state, "wrap_at", None) or WRAP_AT  # the campaign's call length (D68)
    end_at = getattr(state, "end_at", None) or END_AT
    if answers >= end_at:
        return Guard("end", (f"[The call has gone on long enough. Call end_call now: thank them warmly and mention "
                             f"one specific thing they told you, in {speak}. Ask nothing more.]"), "end_call")
    if answers >= wrap_at:
        must = getattr(state, "must_ask", None) or []  # the campaign's must-ask topics (D69)
        if must:
            return Guard("wrap", ("[You have enough feedback. Don't open any new topic, except a must-ask topic you "
                                  f"haven't covered yet ({', '.join(must)}): if one is left, ask about it briefly now. "
                                  "Otherwise, if what they just said is unclear, one short follow-up about it is fine; "
                                  "then thank them, mention one thing they told you, and call end_call. "
                                  f"Speak {speak}.]"))
        return Guard("wrap", ("[You have enough feedback. Don't open any new topic. If what they just said is unclear, "
                              "one short follow-up about it is fine; otherwise thank them, mention one thing they told "
                              f"you, and call end_call. Speak {speak}.]"))
    return Guard()
