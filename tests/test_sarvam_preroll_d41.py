"""Pre-speech audio buffer for Sarvam realtime STT (decision.md D41).

Our VAD fires ~0.5 s after speech really starts, and Sarvam drops audio sent before
`speech_start`, so the first words of every phrase were lost. The service keeps the last
second of audio and sends it straight after `speech_start`.
"""
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import (InputAudioRawFrame, VADUserStartedSpeakingFrame,  # noqa: E402
                                   VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.tests.utils import run_test  # noqa: E402

from sarvam_stt import PrerollSarvamRealtimeSTTService  # noqa: E402


class FakeSarvam(PrerollSarvamRealtimeSTTService):
    """No network: records what would go over the websocket, in order."""

    def __init__(self, **kw):
        super().__init__(api_key="test", sample_rate=16000, **kw)
        self.sent = []  # ("event", name) or ("audio", bytes)

    async def _connect(self):
        pass

    async def _disconnect(self):
        pass

    def _is_websocket_open(self):
        return True

    async def _send_json(self, payload):
        self.sent.append(("event", payload["event"]))
        return True

    async def _send_audio_chunk(self, chunk):
        self.sent.append(("audio", chunk))

    def audio_before_first(self, event):
        i = self.sent.index(("event", event))
        return b"".join(x for kind, x in self.sent[:i] if kind == "audio")

    def audio_after(self, event):
        i = self.sent.index(("event", event))
        return b"".join(x for kind, x in self.sent[i:] if kind == "audio")


def audio(byte: int, seconds: float) -> InputAudioRawFrame:
    return InputAudioRawFrame(audio=bytes([byte]) * int(seconds * 32000), sample_rate=16000,
                              num_channels=1)


def _run(stt, frames):
    asyncio.run(run_test(Pipeline([stt]), frames_to_send=frames, expected_down_frames=None))


def test_the_audio_before_the_vad_fires_reaches_sarvam_after_speech_start():
    stt = FakeSarvam(preroll_s=1.0)
    # 2 s of older audio (1), then the real start of speech (2) the VAD hasn't caught yet.
    frames = [audio(1, 2.0), audio(2, 0.5), VADUserStartedSpeakingFrame(), audio(3, 0.5),
              VADUserStoppedSpeakingFrame()]
    _run(stt, frames)
    assert stt.audio_before_first("speech_start") == b""  # nothing is sent outside a turn
    sent = stt.audio_after("speech_start")
    # Exactly the last second before the VAD (0.5 s old + 0.5 s speech start), then the rest.
    assert sent == bytes([1]) * 16000 + bytes([2]) * 16000 + bytes([3]) * 16000
    assert stt.sent[-1] == ("event", "speech_end")


def test_the_buffer_starts_empty_again_for_the_next_phrase():
    stt = FakeSarvam(preroll_s=0.5)
    frames = [audio(1, 1.0), VADUserStartedSpeakingFrame(), audio(2, 0.2),
              VADUserStoppedSpeakingFrame(), audio(4, 0.3), VADUserStartedSpeakingFrame(),
              VADUserStoppedSpeakingFrame()]
    _run(stt, frames)
    second = stt.sent.index(("event", "speech_start"), 1)
    after_second = b"".join(x for kind, x in stt.sent[second:] if kind == "audio")
    assert after_second == bytes([4]) * int(0.3 * 32000)  # only audio since the last turn


def test_preroll_length_comes_from_the_env(monkeypatch):
    monkeypatch.setenv("SARVAM_STT_PREROLL_S", "0.7")
    assert FakeSarvam()._preroll_s == 0.7
