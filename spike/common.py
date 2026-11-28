"""Shared helpers for the Phase 0 spike: env loading, audio conversion, scoring."""
import json
import os
import re
import statistics
import subprocess
import unicodedata
from pathlib import Path

from dotenv import load_dotenv
from indic_transliteration import sanscript

ROOT = Path(__file__).resolve().parent
AUDIO = ROOT / "audio"
RESULTS = ROOT / "results"
load_dotenv(ROOT.parent / ".env")


def env(name: str, default: str | None = None) -> str | None:
    val = os.getenv(name, default)
    return val or None


def load_testset() -> list[dict]:
    return json.loads((ROOT / "testset.json").read_text())


# ---------- audio ----------

def to_wav16k(src: Path, dst: Path) -> None:
    """Normalize any audio to 16 kHz mono PCM WAV (what we feed every STT)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "16000",
         "-c:a", "pcm_s16le", str(dst)],
        check=True,
    )


def to_phone_quality(src: Path, dst: Path) -> None:
    """Simulate a phone line: 8 kHz mu-law (what Twilio sends), then back to 16 kHz WAV.

    The information lost in the round-trip is exactly what STT will face in Phase 5.
    """
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".ulaw.wav")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ac", "1", "-ar", "8000",
                    "-c:a", "pcm_mulaw", str(tmp)], check=True)
    to_wav16k(tmp, dst)
    tmp.unlink()


def pcm_to_wav(pcm: bytes, dst: Path, rate: int = 16000) -> None:
    import wave
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


# ---------- scoring ----------

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def strict_norm(text: str) -> list[str]:
    """Lowercase + strip punctuation. Script differences count as errors."""
    text = unicodedata.normalize("NFC", text.lower())
    text = re.sub(r"[^\w\s']", " ", text)
    return text.split()


def loose_norm(text: str) -> list[str]:
    """Script- and spelling-insensitive normalization for Hinglish.

    STT may return Hindi words in Devanagari ("अच्छा") or in any of many romanized
    spellings ("accha", "acha", "achchha"). We transliterate Devanagari to Latin, then
    fold common spelling variants so only *real* recognition errors are counted.
    """
    if _DEVANAGARI.search(text):
        text = unicodedata.normalize("NFC", text)
        # Pre-clean marks the HK scheme renders as junk ("थोड़ा" -> "thoR3A", "प्रॉब्लम" -> "pr blam"):
        # ड़ is romanized "d" in everyday Hinglish ("thoda", "bada"), so map it to ड, not र.
        text = text.replace("ड़", "ड").replace("ढ़", "ढ").replace("़", "")  # flap + stray nukta
        text = text.replace("ॉ", "ो").replace("ॅ", "े")                          # English loan vowels
        text = text.replace("ं", "").replace("ँ", "")                              # nasalization
        text = sanscript.transliterate(text, sanscript.DEVANAGARI, sanscript.HK)
        text = text.replace("z", "sh").replace("S", "sh")  # HK uses z/S for श/ष
    words = []
    for w in strict_norm(text):
        if len(w) > 2 and re.search(r"[aeiou]n$", w):
            w = w[:-1]                            # nasal ending: nahin~nahi, main~mai, haan~ha
        w = w.replace("chh", "ch").replace("cch", "ch").replace("ph", "f").replace("w", "v")
        w = w.replace("aa", "a").replace("ee", "i").replace("oo", "u").replace("z", "j")
        w = re.sub(r"(.)\1+", r"\1", w)          # collapse doubled letters: accha -> acha
        if len(w) > 2 and w.endswith("a") and not w.endswith("ha"):
            w = w[:-1]                            # schwa: "hai"/"haina" safe, "karta"~"kart"
        words.append(w)
    return words


def wer(ref: list[str], hyp: list[str]) -> float:
    """Word error rate via Levenshtein distance over words."""
    if not ref:
        return 0.0 if not hyp else 1.0
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i] + [0] * len(hyp)
        for j, h in enumerate(hyp, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h))
        prev = cur
    return prev[-1] / len(ref)


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[int(q) - 1]
