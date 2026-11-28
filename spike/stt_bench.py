"""STT benchmark: accuracy on English / Hindi / Hinglish, on clean and phone-quality audio.

Inputs: every folder under spike/audio/ named rec_* (your recordings) or tts_* (synthetic).
For each clip we also make an 8 kHz mu-law "phone" copy to preview Phase 5 quality.

Metrics:
  strict WER  - lowercase/punctuation-insensitive. Penalizes Devanagari vs Latin output.
  loose  WER  - transliterates + folds spelling variants. Closest to "did it hear the words?".
  judge       - (optional, --judge) the LLM (Claude or Gemini, per LLM_PROVIDER) scores 0-2 whether the *meaning* survived,
                which is what actually matters for a feedback agent.
  latency     - batch request time. NOT the streaming latency the live agent will see;
                that gets measured inside the Pipecat pipeline in Phase 1.

Usage:  uv run python spike/stt_bench.py [--sources rec_me tts_cartesia] [--no-phone] [--judge]
"""
import argparse
import json
import sys
import time
from pathlib import Path

import httpx

from common import (AUDIO, RESULTS, env, load_testset, loose_norm, pct, strict_norm,
                    to_phone_quality, wer)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import llm_provider  # noqa: E402


def deepgram(client: httpx.Client, wav: Path) -> str:
    params = {"model": env("DEEPGRAM_MODEL", "nova-3"), "language": "multi", "punctuate": "true"}
    r = client.post("https://api.deepgram.com/v1/listen", params=params, content=wav.read_bytes(),
                    headers={"Authorization": f"Token {env('DEEPGRAM_API_KEY')}",
                             "Content-Type": "audio/wav"})
    _raise(r)
    return r.json()["results"]["channels"][0]["alternatives"][0]["transcript"]


def _sarvam(mode: str):
    def run(client: httpx.Client, wav: Path) -> str:
        r = client.post("https://api.sarvam.ai/speech-to-text",
                        headers={"api-subscription-key": env("SARVAM_API_KEY")},
                        data={"model": env("SARVAM_STT_MODEL", "saaras:v3"), "mode": mode,
                              "language_code": "unknown"},
                        files={"file": (wav.name, wav.read_bytes(), "audio/wav")})
        _raise(r)
        return r.json()["transcript"]
    return run


def _raise(r: httpx.Response):
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")


PROVIDERS = {
    "deepgram_multi": (deepgram, "DEEPGRAM_API_KEY"),
    # transcribe: native script (Hindi words in Devanagari). codemix: English stays Latin, Hindi Devanagari.
    # translit: everything romanized - easiest for our LLM prompt + extraction to consume.
    "sarvam_transcribe": (_sarvam("transcribe"), "SARVAM_API_KEY"),
    "sarvam_codemix": (_sarvam("codemix"), "SARVAM_API_KEY"),
    "sarvam_translit": (_sarvam("translit"), "SARVAM_API_KEY"),
}


def judge(rows: list[dict], refs: dict[str, str]) -> None:
    """One batched LLM call: does each transcript preserve the meaning of the reference?"""
    scored = [r for r in rows if "hyp" in r]
    if not scored:
        return
    items = [{"i": i, "reference": refs[r["id"]], "transcript": r["hyp"]} for i, r in enumerate(scored)]
    prompt = (
        "You grade speech-to-text output for a Hindi/English customer-feedback voice agent. "
        "Script (Devanagari vs Latin) and spelling variants do NOT matter. For each item give "
        "score 2 = meaning fully preserved, 1 = partly (a detail like a number/name/negation lost), "
        "0 = meaning wrong or missing. Reply with ONLY a JSON list of {\"i\": int, \"score\": int}.\n\n"
        + json.dumps(items, ensure_ascii=False)
    )
    if llm_provider.provider() == "gemini":
        from google import genai
        resp = genai.Client(api_key=llm_provider.api_key()).models.generate_content(
            model=llm_provider.model("judge"), contents=prompt)
        text = resp.text
    else:
        import anthropic
        msg = anthropic.Anthropic().messages.create(
            model=llm_provider.model("judge"), max_tokens=4000,
            messages=[{"role": "user", "content": prompt}])
        text = msg.content[0].text
    scores = json.loads(text[text.index("["): text.rindex("]") + 1])
    for s in scores:
        scored[s["i"]]["judge"] = s["score"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", nargs="*", help="audio folders to use (default: all rec_* and tts_*)")
    ap.add_argument("--no-phone", action="store_true", help="skip the 8 kHz phone-quality variant")
    ap.add_argument("--judge", action="store_true", help="LLM meaning-preservation score (needs the LLM_PROVIDER key)")
    args = ap.parse_args()

    testset = {t["id"]: t for t in load_testset()}
    sources = args.sources or sorted(p.name for p in AUDIO.glob("*")
                                     if p.is_dir() and p.name.startswith(("rec_", "tts_")))
    if not sources:
        raise SystemExit("No audio yet. Run spike/record.py and/or spike/tts_bench.py first.")

    clips = []  # (source, variant, id, path)
    for src in sources:
        for wav in sorted((AUDIO / src).glob("*.wav")):
            if wav.stem not in testset:
                continue
            clips.append((src, "clean", wav.stem, wav))
            if not args.no_phone:
                phone = AUDIO / "phone" / src / wav.name
                if not phone.exists():
                    to_phone_quality(wav, phone)
                clips.append((src, "phone", wav.stem, phone))

    rows = []
    with httpx.Client(timeout=60) as client:
        for name, (fn, key) in PROVIDERS.items():
            if not env(key):
                print(f"[skip] {name}: missing {key}")
                continue
            print(f"[run ] {name} on {len(clips)} clips")
            for src, variant, cid, path in clips:
                ref = testset[cid]["text"]
                base = {"provider": name, "source": src, "variant": variant, "id": cid,
                        "category": testset[cid]["category"]}
                t0 = time.perf_counter()
                try:
                    hyp = fn(client, path)
                except Exception as e:
                    print(f"   {src}/{variant}/{cid}: ERROR {e}")
                    rows.append({**base, "error": str(e)})
                    continue
                ms = round((time.perf_counter() - t0) * 1000)
                row = {**base, "hyp": hyp, "latency_ms": ms,
                       "wer_strict": round(wer(strict_norm(ref), strict_norm(hyp)), 3),
                       "wer_loose": round(wer(loose_norm(ref), loose_norm(hyp)), 3)}
                rows.append(row)
                print(f"   {src}/{variant}/{cid}: loose={row['wer_loose']:.2f} {ms}ms | {hyp}")

    if args.judge and llm_provider.api_key():
        print(f"\n[judge] scoring meaning preservation with {llm_provider.model('judge')}...")
        judge(rows, {k: v["text"] for k, v in testset.items()})

    RESULTS.mkdir(exist_ok=True)
    (RESULTS / "stt.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False))
    summarize(rows)


def summarize(rows: list[dict]) -> None:
    ok = [r for r in rows if "hyp" in r]
    if not ok:
        return
    cats = sorted({r["category"] for r in ok})
    print("\nLoose WER by category (lower is better).  clean / phone")
    print(f"{'provider':<20}" + "".join(f"{c:>20}" for c in cats) + f"{'judge avg':>11}{'p50 ms':>8}")
    for name in PROVIDERS:
        mine = [r for r in ok if r["provider"] == name]
        if not mine:
            continue
        line = f"{name:<20}"
        for c in cats:
            cell = []
            for v in ("clean", "phone"):
                vals = [r["wer_loose"] for r in mine if r["category"] == c and r["variant"] == v]
                cell.append(f"{sum(vals)/len(vals):.2f}" if vals else "  - ")
            line += f"{' / '.join(cell):>20}"
        j = [r["judge"] for r in mine if "judge" in r]
        line += f"{(sum(j)/len(j)) if j else float('nan'):>11.2f}"
        line += f"{pct([r['latency_ms'] for r in mine], 50):>8.0f}"
        print(line)
    errs = len(rows) - len(ok)
    if errs:
        print(f"\n{errs} request(s) failed - see spike/results/stt.json")


if __name__ == "__main__":
    main()
