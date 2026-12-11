"""Real Whisper on synthetic speech (macOS `say`), no ffmpeg needed. Downloads whisper-tiny on first run.

make test-slow
"""

import shutil
import subprocess

import pytest

from clipforge.config import is_apple_silicon
from clipforge.pipeline.highlights import HighlightOptions, detect_highlights
from clipforge.pipeline.transcribe import transcribe_source

from .fakes import SENTENCES

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(not shutil.which("say"), reason="needs macOS `say`"),
    pytest.mark.skipif(not is_apple_silicon(), reason="mlx backend is Apple Silicon only"),
]


def test_mlx_whisper_word_timestamps_and_heuristic_highlights(settings, make_source):
    text = " ".join(SENTENCES * 2)
    ws = make_source(duration=70)
    subprocess.run(
        [
            "say",
            "-r",
            "185",
            "-o",
            str(ws.audio_wav),
            "--file-format=WAVE",
            "--data-format=LEI16@16000",
            text,
        ],
        check=True,
    )
    s = settings.model_copy(update={"whisper_model": "tiny", "transcribe_backend": "mlx"})
    tr, cached = transcribe_source(ws, s)
    assert not cached and tr.backend == "mlx" and tr.language == "en"
    assert len(tr.words) > 100
    assert all(b.start >= a.start for a, b in zip(tr.words, tr.words[1:], strict=False))
    assert all(w.end > w.start for w in tr.words)
    joined = tr.text.lower()
    for kw in ("company", "feature", "revenue", "founders"):
        assert kw in joined, kw
    # "Revenue doubled" should be timestamped after "deleted half the product"
    idx = {w.text.lower().strip(".,!?"): w.start for w in tr.words}
    assert idx["revenue"] > idx["deleted"]

    opts = HighlightOptions(min_s=10, max_s=30, count=3, window_s=60, overlap_s=10, scorer="heuristic")
    res, _ = detect_highlights(ws, s, tr, None, opts=opts)
    assert res.selected and all(10 <= c.duration <= 31 for c in res.selected)
