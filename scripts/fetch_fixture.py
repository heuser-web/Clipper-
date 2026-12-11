"""Build the Creative Commons test fixture: a 90 s, 720p H.264/AAC excerpt of a CC BY 3.0 interview.

    uv run python scripts/fetch_fixture.py        (or: make fixture)

Source: "Internet Hall of Fame 2014: Michael Kende interview" by ImaginingtheInternet,
CC BY 3.0, via Wikimedia Commons. ffmpeg range-requests only the bytes it needs.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "fixtures" / "kende_interview_90s.mp4"

SOURCE_URL = "https://upload.wikimedia.org/wikipedia/commons/6/6d/Internet_Hall_of_Fame_2014_Michael_Kende_interview.webm"
FALLBACK_URL = (
    "https://upload.wikimedia.org/wikipedia/commons/transcoded/6/6d/"
    "Internet_Hall_of_Fame_2014_Michael_Kende_interview.webm/"
    "Internet_Hall_of_Fame_2014_Michael_Kende_interview.webm.480p.vp9.webm"
)
START_S, DURATION_S = 30, 90


def main() -> int:
    if OUT.exists() and OUT.stat().st_size > 100_000 and "--force" not in sys.argv:
        print(f"fixture exists: {OUT}")
        return 0
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found: `brew install ffmpeg` first", file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".tmp.mp4")
    for url in (SOURCE_URL, FALLBACK_URL):
        cmd = [
            "ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
            "-user_agent", "ClipForge-test-fixture/0.1",
            "-ss", str(START_S), "-t", str(DURATION_S), "-i", url,
            "-vf", "scale=-2:720", "-r", "30",
            "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart",
            str(tmp),
        ]  # fmt: skip
        print(f"fetching {DURATION_S}s excerpt from {url.split('/')[-1]} ...")
        if subprocess.run(cmd, check=False).returncode == 0 and tmp.exists():
            tmp.replace(OUT)
            print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)")
            return 0
        print("  failed, trying fallback", file=sys.stderr)
    tmp.unlink(missing_ok=True)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
