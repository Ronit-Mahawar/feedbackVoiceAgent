"""Record your own voice reading each test sentence (the most realistic STT input).

TTS-generated audio is too clean and too "standard" to judge Hinglish STT fairly, so
real recordings from you (and ideally 1-2 friends) matter more than synthetic ones.

Usage:  uv run python spike/record.py [--speaker me] [--device :0]
macOS: list mic devices with  ffmpeg -f avfoundation -list_devices true -i ""
"""
import argparse
import subprocess

from common import AUDIO, load_testset


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--speaker", default="me", help="folder name, e.g. me / friend1")
    ap.add_argument("--device", default=":0", help="avfoundation audio device")
    ap.add_argument("--only", nargs="*", help="record only these ids")
    args = ap.parse_args()

    out_dir = AUDIO / f"rec_{args.speaker}"
    out_dir.mkdir(parents=True, exist_ok=True)
    for item in load_testset():
        if args.only and item["id"] not in args.only:
            continue
        out = out_dir / f"{item['id']}.wav"
        print(f"\n[{item['id']}] Say naturally (don't read robotically):\n    {item['text']}")
        input("  Press Enter to START recording...")
        proc = subprocess.Popen(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "avfoundation", "-i", args.device,
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out)],
            stdin=subprocess.PIPE,
        )
        input("  Recording... press Enter to STOP.")
        proc.communicate(b"q")  # 'q' tells ffmpeg to finish and write the WAV header cleanly
        print(f"  saved {out}")


if __name__ == "__main__":
    main()
