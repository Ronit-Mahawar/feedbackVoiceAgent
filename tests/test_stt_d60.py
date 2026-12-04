"""Cartesia as a speech-to-text option for the bot, on trial (decision.md D60)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agent"))


def test_cartesia_stt_is_selectable(monkeypatch):
    monkeypatch.setenv("STT_PROVIDER", "cartesia")
    monkeypatch.setenv("CARTESIA_API_KEY", "test")
    monkeypatch.delenv("CARTESIA_STT_MODEL", raising=False)
    monkeypatch.delenv("CARTESIA_STT_LANGUAGE", raising=False)
    from pipecat.services.cartesia.stt import CartesiaSTTService
    from services import make_stt
    stt = make_stt()
    assert isinstance(stt, CartesiaSTTService)
    assert stt._settings.model == "ink-whisper"
    assert stt._settings.language == "hi"


def test_cartesia_stt_needs_its_key(monkeypatch):
    import services
    assert services.REQUIRED[("STT_PROVIDER", "cartesia")] == ["CARTESIA_API_KEY"]
