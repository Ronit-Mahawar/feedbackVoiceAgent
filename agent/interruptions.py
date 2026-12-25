"""When the customer may cut the agent off (decision.md D38, D40, D58).

While the agent is talking, a turn starts (and the agent stops) when the customer's words,
from partial transcripts as they speak:
- contain a stop word or phrase ("ruko", "wait", "ek minute"), even on its own, or
- contain at least `min_words` words that aren't backchannels, or
- (D58) the customer has kept talking for `voice_secs` (VAD), even before any words are
  recognised. Sarvam's partials come slowly, so waiting for 3 words left the agent talking
  0.7-1.7 s over the customer in the 4 Dec demos, and a short "Aur..." never stopped it.
  A noise that lasts that long and has no words makes an empty turn, and the agent carries
  on where it left off (EmptyUserTurnConfig in bot.py).

Backchannels ("haan", "accha", "okay", "hmm") never count, so "haan haan accha theek hai"
lets the agent carry on. When the agent is quiet, any single word starts a turn, as before.

Sarvam's partial transcripts are in Devanagari even in translit mode, and only the final
is romanized, so every list has both scripts. English words come through in Devanagari
too ("wait" -> "वेट").
"""
import asyncio
import re

from loguru import logger
from pipecat.frames.frames import (BotStartedSpeakingFrame, InterimTranscriptionFrame, TranscriptionFrame,
                                   VADUserStartedSpeakingFrame,
                                   VADUserStoppedSpeakingFrame)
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
# Short questions said over the agent mean "I didn't follow": "Kya?", "Kaun?" (D64). In the
# 7 Dec demo a lone "Kya?" was one word, so the agent talked on and it was thrown away.
QUESTION_WORDS = {
    "kya", "kyaa", "kaun", "kon", "kaise", "kahan", "kahaan", "kyun", "kyon", "kab",
    "what", "who", "huh", "pardon",
    "क्या", "कौन", "कैसे", "कहाँ", "कहां", "क्यों", "क्यूं", "कब", "व्हाट", "पार्डन",
}
STOP_WORDS |= QUESTION_WORDS

# While a goodbye can still be called off (D65), thanks and goodbyes said over it are the
# customer saying goodbye back, not more to say, so they count like backchannels.
GOODBYE_WORDS = {
    "thank", "thanks", "thankyou", "you", "bye", "byebye", "shukriya", "dhanyavaad", "dhanyawad",
    "welcome", "good", "day", "night", "take", "care", "aapka", "bhi", "din", "achha",
    "थैंक", "थैंक्स", "यू", "बाय", "शुक्रिया", "धन्यवाद", "वेलकम", "गुड", "डे", "आपका", "भी", "दिन",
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
    """MinWords, plus stop words that interrupt on their own, backchannels that never count,
    and `voice_secs` of continuous speech that interrupts with no words yet (None: off).

    D65: between the end of the customer's turn and the agent's first sound (the reply is
    being written and voiced), the customer starting to talk again starts a turn at once,
    from VAD, so the reply is dropped before it plays instead of over them. When the agent
    is just waiting for them, a turn still starts on their first word, so a cough doesn't.

    `confirm_goodbye()` (D65): the agent has started an end_call goodbye that can still be
    called off. Only words start a turn then (no VAD, no voice timer), and thanks or goodbyes
    don't count, so "thank you, bye" over the goodbye lets it finish but real words stop it.

    Once `close()` is called (the agent is saying goodbye and the call is ending), nothing
    the customer says starts a turn, so the goodbye is always spoken in full (D43).
    """

    closing = False
    confirming = False

    def __init__(self, *, voice_secs: float | None = None, **kwargs):
        super().__init__(**kwargs)
        self._voice_secs = voice_secs
        self._voice_task: asyncio.Task | None = None
        self._reply_pending = False  # their turn ended and the agent hasn't started speaking

    def close(self):
        self.closing = True
        self.confirming = False

    def confirm_goodbye(self, on: bool = True):
        self.confirming = on

    async def handle_user_turn_stopped(self):
        self._reply_pending = True
        await super().handle_user_turn_stopped()

    async def process_frame(self, frame):
        await super().process_frame(frame)
        if isinstance(frame, BotStartedSpeakingFrame):
            self._reply_pending = False
        elif isinstance(frame, VADUserStartedSpeakingFrame):
            await self._stop_voice_timer()
            if self._reply_pending and not self._bot_speaking and not self.closing and not self.confirming:
                logger.info("🗣  customer started talking again before the reply played; dropping it (D65)")
                await self.report_user_turn_started()
            elif self._voice_secs and self._bot_speaking and not self.closing and not self.confirming:
                # VAD already heard frame.start_secs of speech before it said so
                wait = max(0.0, self._voice_secs - frame.start_secs)
                self._voice_task = self.create_task(self._voice_timer(wait), "voice_timer")
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            await self._stop_voice_timer()

    async def _voice_timer(self, wait: float):
        await asyncio.sleep(wait)
        self._voice_task = None
        if self._bot_speaking and not self.closing and not self.confirming:
            logger.debug(f"{self} customer has talked for {self._voice_secs:.1f} s over the agent, interrupting")
            await self.report_user_turn_started()

    async def _stop_voice_timer(self):
        if self._voice_task:
            task, self._voice_task = self._voice_task, None
            await self.cancel_task(task)

    async def handle_user_turn_started(self):
        self._reply_pending = False
        await self._stop_voice_timer()
        await super().handle_user_turn_started()

    async def cleanup(self):
        await self._stop_voice_timer()
        await super().cleanup()

    async def _handle_transcription(self, frame: TranscriptionFrame | InterimTranscriptionFrame):
        if self.closing:
            logger.debug(f"{self} goodbye in progress, not interrupting: {frame.text!r}")
            return await self.trigger_reset_aggregation()
        if not self._bot_speaking and not self.confirming:
            return await super()._handle_transcription(frame)  # agent quiet: one word is enough
        words = words_of(frame.text)
        stop = has_stop(words)
        if self.confirming:  # D65: thanks and goodbyes over a goodbye don't call it off
            words = [w for w in words if w not in GOODBYE_WORDS]
        content = len(content_words(words))
        trigger = stop or content >= self._min_words
        logger.debug(f"{self} should_trigger={trigger} stop_word={stop} content_words={content} "
                     f"min_words={self._min_words} interim={isinstance(frame, InterimTranscriptionFrame)} "
                     f"text={frame.text!r}")
        if trigger:
            await self.report_user_turn_started()
        else:
            await self.trigger_reset_aggregation()
