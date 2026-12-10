"""Which language the call is in, tracked in code (decision.md D54).

The model mirrors the customer's language in normal replies, but text it writes inside a
tool call (the goodbye in end_call) drifted back to English in a Hinglish call, and the
lines the code speaks itself (opener, ticket number, silence and time-limit goodbyes) were
English only. So the code keeps the call's language:

- it starts from the customer's language setting (hindi or hinglish -> Hinglish, else English);
- every final transcript of the customer is checked; a clearly Hindi/Hinglish or clearly
  English sentence switches it, and a short or mixed one ("Yes.", "ok") keeps it;
- the scripted lines and the tool text follow it.

Hindi is written in Roman script throughout, as the voice rules ask (Sarvam reads Roman
Hinglish best). Hindi marks the speaker's gender in verbs ("raha/rahi hoon", "karunga/karungi"),
so the scripted lines follow the campaign's agent gender (D62 made the agent male; D68 lets a
campaign choose), as the prompt asks the model to.

D68: a campaign can also fix the starting language (always Hinglish or always English)
instead of following each customer's record.
"""
import re

ENGLISH = "english"
HINGLISH = "hinglish"
MALE, FEMALE = "male", "female"


def by_gender(gender: str, male: str, female: str) -> str:
    """The agent's own verb form: "raha" or "rahi", "karunga" or "karungi"."""
    return female if gender == FEMALE else male

# Common Hindi words as Sarvam's translit mode writes them. Words that are also English
# ("main", "me", "to", "so", "par", "the") are left out on purpose.
_HINDI_WORDS = set("""
hai hain hoon hu ho tha thi the_ nahi nahin na haan han ji accha acha achha theek thik
kya kyun kyon kab kaise kaisa kaisi kahan kaun kitna kitni mujhe mera meri mere hum humein
hamara aap aapka aapki aapko tum tumhara yeh ye woh wo vo voh unka uska iska kuch bhi sab
bahut bohot zyada kam thoda raha rahi rahe gaya gayi gaye karta karti karna kar kiya ki ka
ke ko se mein mai lekin magar aur toh phir abhi ab jab tab matlab bilkul sahi galat
chalta chal chala ruk ruka rukta aata aati jaata jaati wala wali wale lagta lagti laga
""".split()) - {"the_"}
_ENGLISH_WORDS = set("""
the is it was are am i my and but not this that its it's working work good fine great yes
okay ok thanks thank you very much what when where why how have has had been do does did
problem issue product delivery quality really just like would could should will can
""".split())
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_WORD = re.compile(r"[a-z']+")


def start_language(customer: dict, cv: dict | None = None) -> str:
    """The campaign's choice if it fixes one (D68), else the customer's record (D54)."""
    fixed = ((cv or {}).get("agent") or {}).get("language")
    if fixed in (HINGLISH, ENGLISH):
        return fixed
    return HINGLISH if (customer.get("language_hint") or "").lower() in ("hindi", "hinglish") else ENGLISH


def detect(text: str) -> str | None:
    """HINGLISH or ENGLISH when the sentence clearly is one, else None (keep the current one)."""
    if _DEVANAGARI.search(text or ""):
        return HINGLISH
    words = _WORD.findall((text or "").lower())
    hindi = sum(w in _HINDI_WORDS for w in words)
    english = sum(w in _ENGLISH_WORDS for w in words)
    if hindi >= 1 and hindi >= english:
        return HINGLISH
    if english >= 2 and hindi == 0:
        return ENGLISH
    return None


def name(language: str) -> str:
    return "Hinglish (Hindi in Roman script)" if language == HINGLISH else "English"


_DIGITS = {
    ENGLISH: "zero one two three four five six seven eight nine".split(),
    HINGLISH: "shunya ek do teen chaar paanch chhah saat aath nau".split(),
}


def say_digits(number: str, language: str = ENGLISH) -> str:
    """'1015' -> 'one zero one five' (or 'ek shunya ek paanch'), so it's read digit by digit."""
    words = _DIGITS.get(language, _DIGITS[ENGLISH])
    return " ".join(words[int(d)] for d in number)


def opener(language: str, first: str, agent_name: str, company: str, product: str, gender: str = MALE) -> str:
    """The scripted first line with the AI + recording disclosure (D9, D18)."""
    if language == HINGLISH:
        raha = by_gender(gender, "raha", "rahi")
        return (f"Hello, kya main {first} ji se baat kar {raha} hoon? Main {agent_name} hoon, {company} ka "
                f"AI assistant. Yeh call record ho rahi hai. Main aapke {product} ke baare mein call kar "
                f"{raha} hoon. Kya aapke paas do minute hain?")
    return (f"Hi, is this {first}? This is {agent_name}, {company}'s AI assistant. "
            f"This call is recorded. I'm calling about your {product}. "
            f"Do you have two minutes?")


NO_RESPONSE_GOODBYE = {
    ENGLISH: "Looks like I've lost you. I'll try another time. Take care!",
    HINGLISH: "Lagta hai aapki aawaaz nahi aa rahi. Main baad mein phir call karunga. Take care!",
}
NO_RESPONSE_GOODBYE_FEMALE = {
    **NO_RESPONSE_GOODBYE,
    HINGLISH: "Lagta hai aapki aawaaz nahi aa rahi. Main baad mein phir call karungi. Take care!",
}


def no_response_goodbye(language: str, gender: str = MALE) -> str:
    return (NO_RESPONSE_GOODBYE_FEMALE if gender == FEMALE else NO_RESPONSE_GOODBYE)[language]
TIME_LIMIT_GOODBYE = {
    ENGLISH: "I'm so sorry, I have to wrap up now. Thank you so much for your time!",
    HINGLISH: "Maaf kijiye, mujhe ab call khatam karni hogi. Aapke time ke liye bahut shukriya!",
}
