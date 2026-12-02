"""Catch a goodbye the agent spoke without calling end_call (decision.md D35).

On both of the first two voice calls, Gemini Flash-Lite wrote its goodbye as plain text
("Baaki time dene ke liye shukriya, have a nice day!") instead of putting it in end_call.
The words were spoken but the line stayed open. Prompt rules didn't stop it.

The bot doesn't hang up on a match. It only shortens the wait: if the customer then stays
silent for a few seconds, the call ends; if they speak, the conversation simply continues.
So a false match costs a short pause, never a dropped customer.

Only the end of the reply is checked, and a reply that ends in a question is never a
goodbye ("Thank you for your time so far, can I ask one more thing?").
"""
import re

_FAREWELLS = [
    # English
    r"\b(good)?bye\b",
    r"\btake care\b",
    r"\bhave a (nice|good|great|wonderful|lovely|fantastic) (day|evening|night|weekend|one)\b",
    r"\bthank(s| you)( so much| very much)? for (your|the) time\b",
    # Hinglish (romanized, as the agent is told to write it - D15)
    r"\btime dene ke liye\b.*\b(shukriya|dhanyavaad|dhanyawad|thank you|thanks)\b",
    r"\b(shukriya|dhanyavaad|dhanyawad)\b.*\btime\b",
    r"\balvida\b",
    r"\b(apna )?(khayal|dhyan) rakh(iye|na|en|ein)\b",
]
_PATTERN = re.compile("|".join(_FAREWELLS), re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def looks_like_goodbye(reply: str) -> bool:
    text = reply.strip()
    if not text or text.endswith("?"):
        return False
    last_two = " ".join(_SENTENCE_END.split(text)[-2:])
    return bool(_PATTERN.search(last_two))
