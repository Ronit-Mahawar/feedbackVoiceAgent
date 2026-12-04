"""Regression tests for the bugs found on the first real voice call (decision.md D34)."""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import AggregatedTextFrame, LLMFullResponseEndFrame, LLMTextFrame  # noqa: E402
from pipecat.tests.utils import run_test  # noqa: E402

from call import CallState, load_customer, run_tool, say_digits  # noqa: E402
from prompts import build_system_prompt  # noqa: E402
from system_notes import SystemNoteFilter, SystemNoteStripper, strip_system_notes  # noqa: E402


# ---------- Bug 2: system notes spoken aloud ----------

def test_strips_the_note_from_the_first_call():
    said = "[The customer's reply was cut off or unclear]\n\nSorry Priya, main theek se sun nahi payi?"
    assert strip_system_notes(said) == "Sorry Priya, main theek se sun nahi payi?"


def test_plain_speech_is_untouched():
    assert strip_system_notes(" Accha, theek hai. ") == " Accha, theek hai. "


def test_note_split_across_sentence_chunks():
    s = SystemNoteStripper()
    assert s.feed("[Customer silent for a while.") == ""
    assert s.feed(" Check in gently.]") == ""
    assert s.feed(" Hello, kya aap wahan hain?") == " Hello, kya aap wahan hain?"


def test_unclosed_note_does_not_mute_the_next_reply():
    s = SystemNoteStripper()
    s.feed("[thinking out loud")
    s.reset()  # SystemNoteFilter does this at the end of every reply
    assert s.feed("Accha!") == "Accha!"


def test_filter_in_pipeline_removes_note_for_tts_and_context():
    frames = [LLMTextFrame("[Reply was unclear.] "), LLMTextFrame("Sorry, phir se boliye? "),
              LLMFullResponseEndFrame(),
              LLMTextFrame("[unclosed note "), LLMFullResponseEndFrame(),
              LLMTextFrame("Accha, samajh gayi. "), LLMFullResponseEndFrame()]
    down, _ = asyncio.run(run_test(SystemNoteFilter(), frames_to_send=frames))
    spoken = "".join(f.text for f in down if isinstance(f, AggregatedTextFrame))
    assert "[" not in spoken and "unclear" not in spoken
    assert "Sorry, phir se boliye?" in spoken
    assert "Accha, samajh gayi." in spoken  # the unclosed note didn't swallow the next reply


# ---------- Bug 3: ticket number misread ----------

def test_ticket_number_is_given_as_words_only():
    state = CallState(customer=load_customer("c001"))
    result = run_tool(state, "escalate_to_human", {"issue": "thin plastic", "severity": "normal"})
    ticket = state.escalations[0]["ticket"]
    assert result["ticket_number"] == say_digits(ticket.split("-")[1])
    assert not any(ch.isdigit() for ch in str(result))  # no digits for the model to re-convert
    assert say_digits("1015") == "one zero one five"


# ---------- Bug 4 + after-escalation behaviour ----------

def test_tool_results_say_how_to_hang_up():
    state = CallState(customer=load_customer("c001"))
    esc = run_tool(state, "escalate_to_human", {"issue": "x", "severity": "normal"})
    cb = run_tool(state, "schedule_callback", {"when": "kal shaam 6 baje"})
    # after a ticket: at most one more short question, then end (D57, was "carry on" with new topics)
    assert "end_call" in esc["next"] and "one short follow-up" in esc["next"]
    assert "end_call" in cb["next"]


def test_prompt_says_end_call_is_the_only_way_to_hang_up():
    prompt = build_system_prompt(load_customer("c001"))
    assert "end_call is the only way to hang up" in prompt
    assert "After an escalation, if they're calm and the call is still short" in prompt
