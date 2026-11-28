"""TTS benchmark: time-to-first-audio (TTFA) and total time per provider on the test set.

TTFA is what the customer feels: the silence between the LLM producing a sentence and
hearing the agent start speaking. Audio is saved so you can *listen* (naturalness of
Hinglish pronunciation can't be measured by a number) and reused as STT input.

Usage:  uv run python spike/tts_bench.py [--runs 2]
"""
import argparse
import base64
import json
import time

import httpx

from common import AUDIO, RESULTS, env, load_testset, pct, pcm_to_wav, to_wav16k


def cartesia(client: httpx.Client, text: str):
    body = {
        "model_id": env("CARTESIA_MODEL", "sonic-3.6"),
        "transcript": text,
        "voice": {"mode": "id", "id": env("CARTESIA_VOICE_ID")},
        "language": "hi",
        "output_format": {"container": "raw", "encoding": "pcm_s16le", "sample_rate": 16000},
    }
    headers = {"X-API-Key": env("CARTESIA_API_KEY"),
               "Cartesia-Version": env("CARTESIA_VERSION", "2025-04-16")}
    return _stream(client, "POST", "https://api.cartesia.ai/tts/bytes", headers=headers, json=body)


def elevenlabs(client: httpx.Client, text: str):
    voice = env("ELEVENLABS_VOICE_ID")
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice}/stream?output_format=pcm_16000"
    body = {"text": text, "model_id": env("ELEVENLABS_MODEL", "eleven_flash_v2_5")}
    return _stream(client, "POST", url, headers={"xi-api-key": env("ELEVENLABS_API_KEY")}, json=body)


def sarvam(client: httpx.Client, text: str):
    """Sarvam REST returns the whole clip at once, so TTFA == total time here.
    (Sarvam also has a streaming websocket; Pipecat's integration uses it in Phase 1.)"""
    body = {"text": text, "target_language_code": "hi-IN", "model": env("SARVAM_TTS_MODEL", "bulbul:v3")}
    if env("SARVAM_SPEAKER"):
        body["speaker"] = env("SARVAM_SPEAKER")
    t0 = time.perf_counter()
    r = client.post("https://api.sarvam.ai/text-to-speech",
                    headers={"api-subscription-key": env("SARVAM_API_KEY")}, json=body)
    total = time.perf_counter() - t0
    _raise(r)
    wav = b"".join(base64.b64decode(a) for a in r.json()["audios"])
    return total, total, wav, "wav"


def _stream(client, method, url, **kw):
    t0 = time.perf_counter()
    ttfa, chunks = None, []
    with client.stream(method, url, **kw) as r:
        if r.status_code >= 400:
            r.read()
            _raise(r)
        for chunk in r.iter_bytes():
            if chunk and ttfa is None:
                ttfa = time.perf_counter() - t0
            chunks.append(chunk)
    return ttfa, time.perf_counter() - t0, b"".join(chunks), "pcm"


def _raise(r: httpx.Response):
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")


PROVIDERS = {
    "cartesia": (cartesia, ["CARTESIA_API_KEY", "CARTESIA_VOICE_ID"]),
    "elevenlabs": (elevenlabs, ["ELEVENLABS_API_KEY", "ELEVENLABS_VOICE_ID"]),
    "sarvam": (sarvam, ["SARVAM_API_KEY"]),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=2, help="runs per sentence (first run includes TLS/connection warm-up)")
    args = ap.parse_args()

    testset = load_testset()
    rows = []
    with httpx.Client(timeout=30) as client:
        for name, (fn, keys) in PROVIDERS.items():
            missing = [k for k in keys if not env(k)]
            if missing:
                print(f"[skip] {name}: missing {', '.join(missing)}")
                continue
            print(f"[run ] {name}")
            for item in testset:
                for run in range(args.runs):
                    try:
                        ttfa, total, audio, kind = fn(client, item["text"])
                    except Exception as e:  # keep going; one bad sentence shouldn't kill the benchmark
                        print(f"   {item['id']} run{run}: ERROR {e}")
                        rows.append({"provider": name, "id": item["id"], "run": run, "error": str(e)})
                        continue
                    if run == 0:
                        out = AUDIO / f"tts_{name}" / f"{item['id']}.wav"
                        if kind == "pcm":
                            pcm_to_wav(audio, out)
                        else:
                            raw = out.with_suffix(".src.wav")
                            raw.parent.mkdir(parents=True, exist_ok=True)
                            raw.write_bytes(audio)
                            to_wav16k(raw, out)
                            raw.unlink()
                    rows.append({"provider": name, "id": item["id"], "category": item["category"],
                                 "run": run, "ttfa_ms": round(ttfa * 1000), "total_ms": round(total * 1000)})
                    print(f"   {item['id']} run{run}: ttfa={ttfa*1000:.0f}ms total={total*1000:.0f}ms")

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "tts.json").write_text(json.dumps(rows, indent=2))

    print("\nSummary (warm runs only, run>=1 when --runs>1):")
    print(f"{'provider':<12}{'ttfa p50':>10}{'ttfa p90':>10}{'total p50':>11}{'errors':>8}")
    for name in PROVIDERS:
        mine = [r for r in rows if r["provider"] == name]
        if not mine:
            continue
        warm = [r for r in mine if "error" not in r and (r["run"] >= 1 or args.runs == 1)]
        errs = sum("error" in r for r in mine)
        t = [r["ttfa_ms"] for r in warm]
        tot = [r["total_ms"] for r in warm]
        print(f"{name:<12}{pct(t, 50):>10.0f}{pct(t, 90):>10.0f}{pct(tot, 50):>11.0f}{errs:>8}")
    print(f"\nAudio saved under {AUDIO}/tts_*/  -> listen to the hinglish (mx_*) clips!")


if __name__ == "__main__":
    main()
