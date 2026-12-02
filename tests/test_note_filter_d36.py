"""The agent's own notes in new wrappers, found on the third voice call (decision.md D36)."""
import asyncio
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import AggregatedTextFrame, LLMFullResponseEndFrame, LLMTextFrame  # noqa: E402
from pipecat.tests.utils import run_test  # noqa: E402

from system_notes import SystemNoteFilter, SystemNoteStripper, strip_system_notes  # noqa: E402

# Both replies exactly as Gemini wrote them on call 20261201-192438.
CALL3_JOKE = (
    "*(Note: The customer made a joke or an unexpected remark about using a blender for drying "
    "clothes, so I should respond playfully/warmly and then gently steer back to how the blender "
    "works for blending.)* \n\nArre, kapde sukhane ke liye blender? Woh toh bada unique use hai! "
    "Par khair, smoothies ya chutney banane ke liye kaisa perform kar raha hai?"
)
CALL3_CUT_OFF = (
    "*(The customer was cut off or stopped mid-sentence.)* \n\n"
    "Oh, aur kya keh rahe the aap? Cut ho gaya tha."
)


def _spoken_through_pipeline(reply: str, chunk: int = 7) -> str:
    """Stream the reply in small LLM tokens through the real sentence aggregator + filter."""
    frames = [LLMTextFrame(reply[i:i + chunk]) for i in range(0, len(reply), chunk)]
    frames.append(LLMFullResponseEndFrame())
    down, _ = asyncio.run(run_test(SystemNoteFilter(), frames_to_send=frames))
    return " ".join(f.text.strip() for f in down if isinstance(f, AggregatedTextFrame) and f.text.strip())


@pytest.mark.parametrize("reply, heard", [
    (CALL3_JOKE, "Arre, kapde sukhane ke liye blender? Woh toh bada unique use hai! "
                 "Par khair, smoothies ya chutney banane ke liye kaisa perform kar raha hai?"),
    (CALL3_CUT_OFF, "Oh, aur kya keh rahe the aap? Cut ho gaya tha."),
])
def test_call3_notes_are_not_spoken(reply, heard):
    assert strip_system_notes(reply) == heard
    assert _spoken_through_pipeline(reply) == heard


@pytest.mark.parametrize("chunk", [1, 3, 7, 40])
def test_any_token_size(chunk):
    spoken = _spoken_through_pipeline(CALL3_JOKE, chunk)
    assert "Note" not in spoken and "customer" not in spoken and "*" not in spoken
    assert spoken.startswith("Arre, kapde")


def test_note_line_ends_at_the_newline():
    s = SystemNoteStripper()
    assert s.feed("Note: the customer sounds annoyed.") == ""
    assert s.feed(" I should apologise first.") == ""
    # the leading space is deliberate: it keeps a cleaned chunk off the previous sentence
    assert s.feed("\n\nSorry Priya, yeh nahi hona chahiye tha.") == " Sorry Priya, yeh nahi hona chahiye tha."


def test_note_word_inside_a_sentence_is_kept():
    said = "Please note: delivery team ko main bata dungi."
    assert strip_system_notes(said) == said


def test_unclosed_note_line_mutes_only_that_reply():
    s = SystemNoteStripper()
    assert s.feed("Note: thinking out loud with no newline.") == ""
    s.reset()  # SystemNoteFilter does this at the end of every reply
    assert s.feed("Accha, samajh gayi.") == "Accha, samajh gayi."


def test_nested_brackets():
    assert strip_system_notes("(Note: [silent] (still)) Hello?") == "Hello?"


def test_markdown_emphasis_keeps_the_word():
    assert strip_system_notes("Yeh *bilkul* sahi hai.") == "Yeh bilkul sahi hai."


@pytest.mark.parametrize("said", [
    " Accha, theek hai. ",
    "Koi baat nahi, hota hai!",
    "\n\nArre, woh toh bada unique use hai!",
])
def test_plain_speech_is_untouched(said):
    assert strip_system_notes(said) == said
