"""Streaming STT test: how soon each provider's words arrive, and how accurate they are (decision.md D60).

stt_bench.py times batch uploads. What decides barge-in (D40, D58) and reply speed is the
streaming path, so this one plays each clip in real time through the bot's own Pipecat STT
service (agent/services.py make_stt, same settings), with Silero VAD frames as on a call:

  first word   speech start -> first partial with any word
  barge-in     speech start -> first partial the bot would stop for: 2 words that aren't
               backchannels, or a stop word (agent/interruptions.py, D58)
  final        VAD says they stopped -> final transcript (the bot can't reply before this)
  loose WER    final transcript vs the test sentence, script and spelling folded (D12)

Each clip is played clean and as an 8 kHz phone copy (D13). Providers without a key are skipped.

Usage:  uv run python spike/stt_stream_bench.py [--providers sarvam cartesia] [--sources rec_me] [--no-phone]
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

from common import AUDIO, RESULTS, load_testset, loose_norm, strict_norm, to_phone_quality, wer

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))
from interruptions import content_words, has_stop, words_of  # noqa: E402
from loguru import logger  # noqa: E402
from pipecat.audio.vad.silero import SileroVADAnalyzer  # noqa: E402
from pipecat.audio.vad.vad_analyzer import VADState  # noqa: E402
from pipecat.frames.frames import (EndFrame, InputAudioRawFrame, InterimTranscriptionFrame,  # noqa: E402
                                   StartFrame, TranscriptionFrame, VADUserStartedSpeakingFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor  # noqa: E402
from pipecat.workers.runner import WorkerRunner  # noqa: E402
from services import make_stt  # noqa: E402

PROVIDERS = {"sarvam": "SARVAM_API_KEY", "deepgram": "DEEPGRAM_API_KEY", "cartesia": "CARTESIA_API_KEY"}
RATE = 16000
CHUNK_MS = 20            # what the WebRTC transport delivers
LEAD_MS, TAIL_MS = 500, 2500   # silence before the clip, and time to wait for the final after it
VAD_START_SECS = VAD_STOP_SECS = 0.2   # the bot's Silero settings


class Feeder(FrameProcessor):
    """Plays the clip in real time with VAD frames, then ends the pipeline."""

    def __init__(self, pcm: bytes, marks: dict, done):
        super().__init__()
        self._pcm, self._marks, self._done = pcm, marks, done

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)
        if isinstance(frame, StartFrame):
            self.create_task(self._play(), "play")

    async def _play(self):
        try:
            await self._feed()
        finally:
            await self._done()  # always end the pipeline, or the run waits forever

    async def _feed(self):
        vad = SileroVADAnalyzer(sample_rate=RATE)
        vad.set_sample_rate(RATE)
        step = RATE * 2 * CHUNK_MS // 1000
        audio = bytes(RATE * 2 * LEAD_MS // 1000) + self._pcm + bytes(RATE * 2 * TAIL_MS // 1000)
        start, state = time.monotonic(), VADState.QUIET
        for i in range(0, len(audio), step):
            chunk = audio[i:i + step]
            await asyncio.sleep(max(0.0, start + i / (RATE * 2) - time.monotonic()))  # real time
            await self.push_frame(InputAudioRawFrame(audio=chunk, sample_rate=RATE, num_channels=1))
            new = await vad.analyze_audio(chunk)
            if new == VADState.SPEAKING and state != VADState.SPEAKING and state != VADState.STOPPING:
                self._marks.setdefault("speech", time.monotonic() - VAD_START_SECS)  # speech began start_secs ago
                await self.push_frame(VADUserStartedSpeakingFrame(start_secs=VAD_START_SECS))
            elif new == VADState.QUIET and state in (VADState.SPEAKING, VADState.STOPPING):
                self._marks["stopped"] = time.monotonic()
                await self.push_frame(VADUserStoppedSpeakingFrame(stop_secs=VAD_STOP_SECS))
            state = new


class Collector(FrameProcessor):
    def __init__(self, events: list):
        super().__init__()
        self._events = events

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, (InterimTranscriptionFrame, TranscriptionFrame)):
            self._events.append((time.monotonic(), isinstance(frame, TranscriptionFrame), frame.text))
        await self.push_frame(frame, direction)


def read_pcm(wav: Path) -> bytes:
    with wave.open(str(wav)) as w:
        assert w.getframerate() == RATE and w.getnchannels() == 1 and w.getsampwidth() == 2, wav
        return w.readframes(w.getnframes())


async def run_clip(provider: str, wav: Path) -> dict:
    os.environ["STT_PROVIDER"] = provider
    events, marks = [], {}
    worker: PipelineWorker | None = None

    async def done():
        await worker.queue_frame(EndFrame())

    pipeline = Pipeline([Feeder(read_pcm(wav), marks, done), make_stt(), Collector(events)])
    worker = PipelineWorker(pipeline, params=PipelineParams(audio_in_sample_rate=RATE))
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()

    speech = marks.get("speech")
    if speech is None:
        return {"error": "VAD heard no speech"}
    ms = lambda t: round((t - speech) * 1000)
    first = next((t for t, _f, text in events if words_of(text)), None)
    barge = next((t for t, _f, text in events
                  if has_stop(w := words_of(text)) or len(content_words(w)) >= 2), None)
    finals = [(t, text) for t, is_final, text in events if is_final]
    stopped = marks.get("stopped")
    after_stop = [t for t, _ in finals if stopped and t >= stopped]
    return {
        "first_word_ms": ms(first) if first else None,
        "barge_in_ms": ms(barge) if barge else None,
        "final_ms": round((max(after_stop) - stopped) * 1000) if after_stop else None,
        "final": " ".join(text for _, text in finals).strip(),
        "partials": [text for _, f, text in events if not f][:6],
    }


def median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values)) if values else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--providers", nargs="*", default=list(PROVIDERS))
    ap.add_argument("--sources", nargs="*", help="audio folders (default: every rec_* and tts_*)")
    ap.add_argument("--only", nargs="*", help="clip ids, e.g. mx_01 hi_02")
    ap.add_argument("--no-phone", action="store_true")
    ap.add_argument("--label", default="")
    args = ap.parse_args()
    logger.remove()
    logger.add(sys.stderr, level="WARNING")

    testset = {t["id"]: t for t in load_testset()}
    sources = args.sources or sorted(p.name for p in AUDIO.glob("*") if p.is_dir() and p.name.startswith(("rec_", "tts_")))
    clips = []
    for src in sources:
        for wav in sorted((AUDIO / src).glob("*.wav")):
            if wav.stem in testset and (not args.only or wav.stem in args.only):
                clips.append((src, "clean", wav))
                if not args.no_phone:
                    phone = AUDIO / "phone" / src / wav.name
                    if not phone.exists():
                        to_phone_quality(wav, phone)
                    clips.append((src, "phone", phone))
    if not clips:
        raise SystemExit("No audio yet. Record with spike/record.py (best) or make tts_* clips with spike/tts_bench.py.")

    rows = []
    for provider in args.providers:
        if not os.getenv(PROVIDERS[provider]):
            print(f"[skip] {provider}: {PROVIDERS[provider]} is empty in .env")
            continue
        print(f"\n== {provider}: {len(clips)} clips, played in real time")
        for src, variant, wav in clips:
            ref = testset[wav.stem]["text"]
            try:
                r = asyncio.run(run_clip(provider, wav))
            except Exception as e:  # noqa: BLE001  one bad clip shouldn't stop the run
                r = {"error": f"{type(e).__name__}: {e}"}
            row = {"provider": provider, "source": src, "variant": variant, "id": wav.stem,
                   "category": testset[wav.stem]["category"], **r}
            if "final" in r:
                row["wer_loose"] = round(wer(loose_norm(ref), loose_norm(r["final"])), 3)
                row["wer_strict"] = round(wer(strict_norm(ref), strict_norm(r["final"])), 3)
                print(f"  {src}/{variant}/{wav.stem}: first {r['first_word_ms']} ms, barge-in {r['barge_in_ms']} ms, "
                      f"final +{r['final_ms']} ms, WER {row['wer_loose']:.2f} | {r['final']}")
            else:
                print(f"  {src}/{variant}/{wav.stem}: ERROR {r['error']}")
            rows.append(row)

    print("\nMedians (ms from speech start; final = ms after they stopped). Loose WER: lower is better.\n")
    print(f"{'provider':10} {'variant':7} {'first word':>10} {'barge-in':>9} {'final':>6} {'WER':>5} {'errors':>6}")
    for provider in dict.fromkeys(r["provider"] for r in rows):
        for variant in ("clean", "phone"):
            rs = [r for r in rows if r["provider"] == provider and r["variant"] == variant]
            if not rs:
                continue
            ok = [r for r in rs if "final" in r]
            wers = [r["wer_loose"] for r in ok]
            print(f"{provider:10} {variant:7} {median([r['first_word_ms'] for r in ok]) or '-':>10} "
                  f"{median([r['barge_in_ms'] for r in ok]) or '-':>9} {median([r['final_ms'] for r in ok]) or '-':>6} "
                  f"{(statistics.mean(wers) if wers else float('nan')):>5.2f} {len(rs) - len(ok):>6}")

    RESULTS.mkdir(exist_ok=True)
    with open(RESULTS / "stt_stream.jsonl", "a") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "label": args.label,
                            "rows": rows}, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
