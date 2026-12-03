"""When the customer may cut the agent off (decision.md D38, D40).

While the agent is talking, a turn starts (and the agent stops) when the customer's words,
from partial transcripts as they speak:
- contain a stop word or phrase ("ruko", "wait", "ek minute"), even on its own, or
- contain at least `min_words` words that aren't backchannels.

Backchannels ("haan", "accha", "okay", "hmm") never count, so "haan haan accha theek hai"
lets the agent carry on. When the agent is quiet, any single word starts a turn, as before.

Sarvam's partial transcripts are in Devanagari even in translit mode, and only the final
is romanized, so every list has both scripts. English words come through in Devanagari
too ("wait" -> "वेट").
"""
import re

from loguru import logger
from pipecat.frames.frames import InterimTranscriptionFrame, TranscriptionFrame
from pipecat.turns.user_start import MinWordsUserTurnStartStrategy

# Single words that mean "stop talking". Words match exactly; "ruk"/"रुक" is listed because
# it arrives as a partial before "ruko"/"रुको", so the agent stops a moment sooner.
STOP_WORDS = {
    # Hindi, romanized
    "ruko", "rukiye", "rukk", "ruk", "rukna", "suniye", "suno", "bas",
    # English, romanized
    "stop", "wait", "hold", "excuse", "listen", "hello",
    # Hindi, Devanagari
    "रुको", "रुकिए", "रुकिये", "रुक", "रुकना", "सुनिए", "सुनिये", "सुनो", "बस",
    # English heard as Devanagari
    "स्टॉप", "स्टोप", "वेट", "वेइट", "होल्ड", "एक्सक्यूज़", "एक्सक्यूज", "लिसन", "हेलो", "हैलो",
}
STOP_PHRASES = [
    ("ek", "minute"), ("ek", "minut"), ("ek", "second"), ("ek", "sec"), ("one", "second"),
    ("one", "minute"), ("nahi", "nahi"), ("nahin", "nahin"), ("no", "no"),
    ("एक", "मिनट"), ("एक", "सेकंड"), ("वन", "सेकंड"), ("नहीं", "नहीं"), ("नो", "नो"),
]

# Acknowledgements that mean "keep going". They never count towards min_words.
BACKCHANNELS = {
    "haan", "haa", "han", "ha", "haanji", "haji", "ji", "hmm", "hm", "hmmm", "mm", "mmm",
    "mhm", "mmhmm", "uhhuh", "uh", "um", "umm", "accha", "achha", "acha", "achcha",
    "theek", "thik", "ok", "okay", "okk", "yes", "yeah", "yep", "ya", "yup", "right",
    "sure", "oh", "ohh", "achha", "sahi",
    "हाँ", "हां", "हा", "हाँजी", "हांजी", "जी", "हम्म", "हम", "हूँ", "हूं", "म्म", "अच्छा", "अच्छे",
    "ठीक", "ओके", "ओक", "यस", "येस", "या", "यप", "येह", "राइट", "श्योर", "ओह", "अं", "उम्म", "सही",
}

_PUNCT = re.compile(r"[^\w\sऀ-ॿ-]|[।॥]")


def words_of(text: str) -> list[str]:
    """Lowercased words with punctuation removed; "mm-hmm" and "uh-huh" become one word."""
    text = _PUNCT.sub(" ", text.lower())
    return [w.replace("-", "") for w in text.split() if w.strip("-")]


def has_stop(words: list[str]) -> bool:
    if any(w in STOP_WORDS for w in words):
        return True
    return any(pair in STOP_PHRASES for pair in zip(words, words[1:]))


def content_words(words: list[str]) -> list[str]:
    return [w for w in words if w not in BACKCHANNELS]


class StopWordsUserTurnStartStrategy(MinWordsUserTurnStartStrategy):
    """MinWords, plus stop words that interrupt on their own and backchannels that never count.

    Once `close()` is called (the agent is saying goodbye and the call is ending), nothing
    the customer says starts a turn, so the goodbye is always spoken in full (D43).
    """

    closing = False

    def close(self):
        self.closing = True

    async def _handle_transcription(self, frame: TranscriptionFrame | InterimTranscriptionFrame):
        if self.closing:
            logger.debug(f"{self} goodbye in progress, not interrupting: {frame.text!r}")
            return await self.trigger_reset_aggregation()
        if not self._bot_speaking:
            return await super()._handle_transcription(frame)  # agent quiet: one word is enough
        words = words_of(frame.text)
        stop = has_stop(words)
        content = len(content_words(words))
        trigger = stop or content >= self._min_words
        logger.debug(f"{self} should_trigger={trigger} stop_word={stop} content_words={content} "
                     f"min_words={self._min_words} interim={isinstance(frame, InterimTranscriptionFrame)} "
                     f"text={frame.text!r}")
        if trigger:
            await self.report_user_turn_started()
        else:
            await self.trigger_reset_aggregation()
