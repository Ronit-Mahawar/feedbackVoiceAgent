"""Sarvam realtime STT that keeps the audio from just before speech starts (decision.md D41).

Our VAD says "speech started" about half a second after the customer actually starts
(Silero needs a few frames to be sure). Under manual endpointing Sarvam drops audio sent
before `speech_start`, so the first word or two of every phrase was lost: "bahut bekar"
came back as "Bekar", "yes" as "Haan".

Other voice stacks solve the same delay the same way: OpenAI Realtime's
`prefix_padding_ms`, Pipecat's own SegmentedSTTService buffer. We keep the last
PREROLL_S seconds of audio while no turn is open and send it right after `speech_start`.

Why not stream everything all the time, like LiveKit/Vapi do with Deepgram? Tested
2026-12-03: saaras:v4 invents partial text in silence ("तो आप लोग देख सकते हैं कि"),
and that text sticks to the front of the next phrase, which would cut the agent off
for nothing. Pre-roll only sends audio around real speech.
"""
import os

from pipecat.frames.frames import VADUserStartedSpeakingFrame
from pipecat.processors.frame_processor import FrameDirection
from pipecat.services.sarvam.stt import SarvamRealtimeSTTService

DEFAULT_PREROLL_S = 1.0  # covers the ~0.5-0.7 s VAD delay with room to spare


class PrerollSarvamRealtimeSTTService(SarvamRealtimeSTTService):
    """SarvamRealtimeSTTService (manual endpointing) plus a pre-speech audio buffer."""

    def __init__(self, *, preroll_s: float | None = None, **kwargs):
        super().__init__(endpointing="manual", **kwargs)
        self._preroll_s = preroll_s if preroll_s is not None else float(
            os.getenv("SARVAM_STT_PREROLL_S", DEFAULT_PREROLL_S))
        self._preroll = bytearray()

    def _preroll_bytes(self) -> int:
        return int(self._preroll_s * (self.sample_rate or 16000) * 2)  # 16-bit mono

    async def run_stt(self, audio: bytes):
        if not self._manual_turn_open:
            # No turn open: Sarvam would drop this audio, so keep the most recent bit.
            self._preroll.extend(audio)
            excess = len(self._preroll) - self._preroll_bytes()
            if excess > 0:
                del self._preroll[:excess]
            yield None
            return
        async for frame in super().run_stt(audio):
            yield frame

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)  # sends speech_start first
        if isinstance(frame, VADUserStartedSpeakingFrame) and self._preroll:
            buffered, self._preroll = bytes(self._preroll), bytearray()
            async for _ in super().run_stt(buffered):
                pass
