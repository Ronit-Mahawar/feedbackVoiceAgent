"""The call keeps its language in code (decision.md D54): Hindi/Hinglish callers hear Hinglish
in the opener, the ticket number, the goodbye instruction and the scripted goodbyes."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
import language as lang  # noqa: E402
from call import CallState, run_tool, tools_for  # noqa: E402

import campaigns as cmp  # noqa: E402


def test_detects_what_the_customer_actually_said():
    # lines from the 4 Dec test call, as Sarvam's translit mode wrote them
    for line in ("Matlab theek nahi chal raha hai.", "Beech beech mein ruk jaata hai.",
                 "Haan, mujhe red light aati hai.", "Nahi, sab theek tha.", "हाँ ठीक है"):
        assert lang.detect(line) == lang.HINGLISH, line
    for line in ("It's working fine but the delivery was late.", "The quality is really good."):
        assert lang.detect(line) == lang.ENGLISH, line
    # too short or ambiguous: keep whatever the call was in
    for line in ("Yes.", "Okay", "", "Hmm", "Main point is noise"):
        assert lang.detect(line) is None, line


def test_start_language_follows_the_customer_setting():
    assert lang.start_language({"language_hint": "hindi"}) == lang.HINGLISH
    assert lang.start_language({"language_hint": "Hinglish"}) == lang.HINGLISH
    assert lang.start_language({"language_hint": "english"}) == lang.ENGLISH
    assert lang.start_language({"language_hint": None}) == lang.ENGLISH


def test_opener_keeps_the_disclosure_in_both_languages():
    from prompts import build_system_prompt, opener
    customer = {"name": "Rahul Verma", "product": "Acme AirPure 300", "order_date": "x", "delivered_date": "x",
                "delivery_note": "x", "past_tickets": [], "language_hint": "hinglish"}
    hi = opener(customer)
    assert "Rahul ji" in hi and "AI assistant" in hi and "record ho rahi hai" in hi and "AirPure 300" in hi
    assert "Start in Hinglish." in build_system_prompt(customer)
    en = opener({**customer, "language_hint": None})
    assert en.startswith("Hi, is this Rahul?") and "This call is recorded." in en
    assert "Start in English." in build_system_prompt({**customer, "language_hint": None})


def test_ticket_number_and_goodbye_follow_the_call_language():
    cv = cmp.default_version()
    state = CallState(customer={"id": "c1"}, language=lang.HINGLISH)
    r = run_tool(state, "escalate_to_human", {"issue": "Stops", "severity": "normal", "trigger": "other"})
    digits = state.escalations[0]["ticket"].split("-")[1]
    assert r["ticket_number"] == lang.say_digits(digits, lang.HINGLISH)
    assert r["next"].startswith("Speak Hinglish")
    assert lang.say_digits("7877", lang.HINGLISH) == "saat aath saat saat"
    assert lang.say_digits("1015") == "one zero one five"

    def goodbye_rule(language):
        t = next(t for t in tools_for(cv, language) if t["name"] == "end_call")
        return t["properties"]["goodbye"]["description"]
    assert "write it in Hinglish" in goodbye_rule(lang.HINGLISH)
    # an English instruction alone still gave English goodbyes on Gemini; a Hinglish example fixed it
    assert "Bahut shukriya" in goodbye_rule(lang.HINGLISH) and "Bahut shukriya" not in goodbye_rule(lang.ENGLISH)
    assert "write it in English" in goodbye_rule(lang.ENGLISH)
    # the shared definition isn't changed by building one call's tools
    assert "write it in" not in next(t for t in __import__("call").TOOLS
                                     if t["name"] == "end_call")["properties"]["goodbye"]["description"]


def test_scripted_goodbyes_exist_in_both_languages():
    for lines in (lang.NO_RESPONSE_GOODBYE, lang.TIME_LIMIT_GOODBYE):
        assert set(lines) == {lang.ENGLISH, lang.HINGLISH}
