"""SIGNAL EXTRACTION: cheap per-second signals that complement the LLM's judgement.

M1: audio loudness/energy (+ robust z-score spikes), speech rate, scene cuts.
M2 adds face count (MediaPipe) and laughter/applause detection on the same proxy.

Scene detection runs on a small 10 fps / 360p proxy (also reused by face tracking in M2),
so a 2 h 4K source doesn't mean decoding 200k full-resolution frames in OpenCV.
"""

from __future__ import annotations

import logging
import math

import numpy as np

from ..config import Settings
from ..media import ffmpeg
from ..models import Signals, Transcript
from ..rights import require_rights
from ..workspace import SourceWorkspace, read_model, write_json
from .transcribe import SAMPLE_RATE, ensure_audio, load_wav

log = logging.getLogger(__name__)

PROXY_FPS = 10
PROXY_HEIGHT = 360


def rms_db_per_second(audio: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    n = math.ceil(len(audio) / sr)
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    padded = np.zeros(n * sr, dtype=np.float32)
    padded[: len(audio)] = audio
    frames = padded.reshape(n, sr)
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    return (20 * np.log10(rms + 1e-10)).astype(np.float32)


def robust_z(x: np.ndarray, floor_db: float = -55.0, min_spread_db: float = 3.0) -> np.ndarray:
    """z-score using median/MAD of non-silent seconds, clipped to [-3, 4].

    The spread is floored at `min_spread_db`: on a very steady background (studio noise floor,
    compressed podcast audio) the MAD is tiny and sub-dB wobble would otherwise look like spikes.
    """
    if x.size == 0:
        return x
    active = x[x > floor_db]
    ref = active if active.size >= 5 else x
    med = float(np.median(ref))
    mad = max(float(np.median(np.abs(ref - med))) * 1.4826, min_spread_db)
    return np.clip((x - med) / mad, -3.0, 4.0).astype(np.float32)


def speech_rate_per_second(transcript: Transcript, n: int, smooth: int = 3) -> np.ndarray:
    counts = np.zeros(n, dtype=np.float32)
    for w in transcript.words:
        i = int((w.start + w.end) / 2)
        if 0 <= i < n:
            counts[i] += 1
    if smooth > 1 and n:
        counts = np.convolve(counts, np.ones(smooth) / smooth, mode="same").astype(np.float32)
    return counts


def ensure_proxy(ws: SourceWorkspace, settings: Settings):
    proxy = ws.dir / "proxy.mp4"
    if not proxy.exists():
        log.info("building %dp/%dfps analysis proxy", PROXY_HEIGHT, PROXY_FPS)
        tmp = proxy.with_suffix(".tmp.mp4")
        ffmpeg.run_ffmpeg(
            [
                "-hwaccel",
                "auto",
                "-i",
                str(ws.media_path()),
                "-an",
                "-vf",
                f"fps={PROXY_FPS},scale=-2:{PROXY_HEIGHT}",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "28",
                "-g",
                str(PROXY_FPS),
                str(tmp),
            ],  # fmt: skip
            settings=settings,
            what="proxy build",
        )
        tmp.replace(proxy)
    return proxy


def detect_scene_cuts(ws: SourceWorkspace, settings: Settings) -> list[float]:
    from scenedetect import ContentDetector, detect

    proxy = ensure_proxy(ws, settings)
    scenes = detect(str(proxy), ContentDetector(threshold=settings.scene_threshold, min_scene_len=5))
    return [round(start.seconds, 2) for start, _end in scenes[1:]]


def compute_signals(
    ws: SourceWorkspace,
    settings: Settings,
    transcript: Transcript,
    *,
    force: bool = False,
) -> tuple[Signals, bool]:
    require_rights(ws.load_source())
    if not force:
        existing = read_model(ws.signals_json, Signals)
        if existing is not None:
            return existing, True

    audio = load_wav(ensure_audio(ws, settings))
    db = rms_db_per_second(audio)
    n = len(db)
    scene_cuts: list[float] = []
    if settings.scene_detection:
        try:
            scene_cuts = detect_scene_cuts(ws, settings)
        except Exception as e:  # signals are best-effort; never fail the pipeline over them
            log.warning("scene detection failed, continuing without it: %s", e)

    sig = Signals(
        duration_s=round(len(audio) / SAMPLE_RATE, 3),
        rms_db=[round(float(v), 2) for v in db],
        energy_z=[round(float(v), 3) for v in robust_z(db)],
        speech_rate=[round(float(v), 3) for v in speech_rate_per_second(transcript, n)],
        scene_cuts=scene_cuts,
    )
    write_json(ws.signals_json, sig)
    log.info("signals: %ds, %d scene cuts", n, len(scene_cuts))
    return sig, False
