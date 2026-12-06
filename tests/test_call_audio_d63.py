"""D63: every call saves calls/<id>/audio.wav, the customer on the left as VAD and STT hear
it, the agent on the right, so a misheard line can be listened to and replayed."""
import asyncio
import json
import os
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))

from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame  # noqa: E402
from pipecat.processors.audio.audio_buffer_processor import AudioBufferProcessor  # noqa: E402
from pipecat.tests.utils import run_test  # noqa: E402


def _agent_bot():
    """agent/bot.py by path: a plain `import bot` may find the Pipecat Cloud entry point instead."""
    mod = sys.modules.get("bot")
    if mod is not None and hasattr(mod, "CallLog"):
        return mod
    import importlib.util
    env = dict(os.environ)
    spec = importlib.util.spec_from_file_location("agent_bot_d63", ROOT / "agent" / "bot.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    os.environ.clear()
    os.environ.update(env)  # bot.py loads .env
    return mod


def _log(bot, tmp_path):
    log = bot.CallLog.__new__(bot.CallLog)  # no calls/ folder in the repo for a test
    log.call_id, log.dir, log.started = "test", tmp_path, 1000.0
    return log


def test_saves_a_stereo_wav_and_where_it_starts(tmp_path):
    bot = _agent_bot()
    log = _log(bot, tmp_path)
    pcm = bytes(16000 * 2 * 2)  # 1 s of stereo silence at 16 kHz
    log.audio(pcm, 16000, 2, starts_at=1001.5)
    with wave.open(str(tmp_path / "audio.wav")) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth(), w.getnframes()) == (2, 16000, 2, 16000)
    meta = json.loads((tmp_path / "audio.json").read_text())
    assert meta["starts_at_t"] == 1.5 and meta["seconds"] == 1.0
    assert meta["channels"][0].startswith("customer")


def test_no_audio_writes_nothing(tmp_path):
    bot = _agent_bot()
    _log(bot, tmp_path).audio(b"", 16000, 2, starts_at=1000.0)
    assert not (tmp_path / "audio.wav").exists()


def test_recording_is_on_by_default_at_the_stt_rate():
    bot = _agent_bot()
    assert bot.RECORD_RATE == 16000
    assert bot.RECORD_AUDIO == (os.getenv("RECORD_AUDIO", "1") != "0")


def test_recorder_keeps_the_customer_left_and_the_agent_right(tmp_path):
    """The bot's recorder settings, fed the customer's and the agent's audio, save both sides."""
    bot = _agent_bot()
    log = _log(bot, tmp_path)
    rec = AudioBufferProcessor(sample_rate=bot.RECORD_RATE, num_channels=2, auto_start_recording=True)

    @rec.event_handler("on_audio_data")
    async def _on_audio(_r, audio, sample_rate, num_channels):
        log.audio(audio, sample_rate, num_channels, starts_at=1000.0)

    customer = b"\x10\x00" * 320   # 20 ms at 16 kHz, a constant non-zero sample
    agent = b"\x20\x00" * 480      # 20 ms at 24 kHz, as the agent's voice comes out
    frames = [InputAudioRawFrame(audio=customer, sample_rate=16000, num_channels=1) for _ in range(10)]
    frames += [OutputAudioRawFrame(audio=agent, sample_rate=24000, num_channels=1) for _ in range(10)]
    asyncio.run(run_test(rec, frames_to_send=frames))

    with wave.open(str(tmp_path / "audio.wav")) as w:
        assert w.getnchannels() == 2 and w.getframerate() == 16000
        data = w.readframes(w.getnframes())
    left = [int.from_bytes(data[i:i + 2], "little", signed=True) for i in range(0, len(data), 4)]
    right = [int.from_bytes(data[i + 2:i + 4], "little", signed=True) for i in range(0, len(data), 4)]
    assert any(v != 0 for v in left), "customer audio missing from the left channel"
    assert any(v != 0 for v in right), "agent audio missing from the right channel"
