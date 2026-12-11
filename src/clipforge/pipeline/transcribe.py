"""TRANSCRIBE: word-level timestamps via mlx-whisper (Apple Silicon) or faster-whisper (CUDA/CPU).

- Audio is decoded once to 16 kHz mono WAV and reused by the signals stage.
- Sources longer than `transcribe_chunk_threshold_s` (2 h) are split into overlapping chunks;
  each chunk is cached on disk, so a crash or retry resumes where it left off.
- transcript.json carries a cache key (backend|model|language); a matching key = free re-run.
"""

from __future__ import annotations

import hashlib
import logging
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from ..config import Settings
from ..errors import DependencyMissingError, TranscriptionError
from ..media import ffmpeg
from ..models import Transcript, Word
from ..rights import require_rights
from ..workspace import SourceWorkspace, read_json, read_model, write_json

log = logging.getLogger(__name__)

SAMPLE_RATE = 16000

MLX_REPOS = {
    "tiny": "mlx-community/whisper-tiny-mlx",
    "tiny.en": "mlx-community/whisper-tiny.en-mlx",
    "base": "mlx-community/whisper-base-mlx",
    "base.en": "mlx-community/whisper-base.en-mlx",
    "small": "mlx-community/whisper-small-mlx",
    "small.en": "mlx-community/whisper-small.en-mlx",
    "medium": "mlx-community/whisper-medium-mlx",
    "medium.en": "mlx-community/whisper-medium.en-mlx",
    "large-v2": "mlx-community/whisper-large-v2-mlx",
    "large-v3": "mlx-community/whisper-large-v3-mlx",
    "large-v3-turbo": "mlx-community/whisper-large-v3-turbo",
    "turbo": "mlx-community/whisper-large-v3-turbo",
}


# --------------------------------------------------------------------------- audio


def load_wav(path: Path) -> np.ndarray:
    """Read a 16 kHz mono 16-bit PCM WAV into float32 [-1, 1] without needing ffmpeg."""
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getframerate() != SAMPLE_RATE or w.getsampwidth() != 2:
            raise TranscriptionError(
                f"{path.name}: expected 16 kHz mono 16-bit WAV, got "
                f"{w.getframerate()} Hz x{w.getnchannels()} {8 * w.getsampwidth()}-bit"
            )
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def ensure_audio(ws: SourceWorkspace, settings: Settings) -> Path:
    if not ws.audio_wav.exists():
        log.info("extracting 16 kHz mono audio")
        ffmpeg.extract_audio(ws.media_path(), ws.audio_wav, sample_rate=SAMPLE_RATE, settings=settings)
    return ws.audio_wav


# --------------------------------------------------------------------------- chunking


@dataclass(frozen=True)
class Chunk:
    idx: int
    nominal_start: float  # words whose midpoint falls in [nominal_start, nominal_end) are kept
    nominal_end: float
    audio_start: float  # audio actually fed to the model (nominal range + overlap)
    audio_end: float


def plan_chunks(duration: float, threshold: float, chunk_s: float, overlap_s: float) -> list[Chunk]:
    if duration <= threshold:
        return [Chunk(0, 0.0, float("inf"), 0.0, duration)]
    chunks: list[Chunk] = []
    i, t = 0, 0.0
    while t < duration:
        n_end = min(t + chunk_s, duration)
        last = n_end >= duration
        chunks.append(
            Chunk(
                idx=i,
                nominal_start=t,
                nominal_end=float("inf") if last else n_end,
                audio_start=max(0.0, t - overlap_s),
                audio_end=min(duration, n_end + overlap_s),
            )
        )
        i, t = i + 1, n_end
    return chunks


def keep_nominal(words: list[Word], chunk: Chunk) -> list[Word]:
    out = []
    for w in words:
        mid = (w.start + w.end) / 2
        if chunk.nominal_start <= mid < chunk.nominal_end:
            out.append(w)
    return out


def clean_words(words: list[Word]) -> list[Word]:
    """Strip whitespace, drop empties, and force monotonic, non-negative timings."""
    out: list[Word] = []
    for w in words:
        text = w.text.strip()
        if not text:
            continue
        start = max(0.0, w.start)
        if out and start < out[-1].start:
            start = out[-1].start
        end = max(start + 0.01, w.end)
        out.append(Word(text=text, start=round(start, 3), end=round(end, 3), prob=w.prob, speaker=w.speaker))
    return out


# --------------------------------------------------------------------------- backends


class Backend(Protocol):
    name: str
    model: str

    def transcribe(self, audio: np.ndarray, language: str | None) -> tuple[str | None, list[Word]]: ...


class MLXBackend:
    name = "mlx"

    def __init__(self, model: str):
        self.model = model
        self.repo = model if "/" in model else MLX_REPOS.get(model, f"mlx-community/whisper-{model}")
        try:
            import mlx_whisper  # noqa: F401
        except ImportError as e:  # pragma: no cover - platform dependent
            raise DependencyMissingError(
                "mlx-whisper is not installed (Apple Silicon only): `uv sync`."
            ) from e

    def transcribe(self, audio: np.ndarray, language: str | None) -> tuple[str | None, list[Word]]:
        import mlx_whisper

        res = mlx_whisper.transcribe(
            audio,
            path_or_hf_repo=self.repo,
            word_timestamps=True,
            language=language,
            condition_on_previous_text=False,  # avoids repetition loops on long podcasts
            hallucination_silence_threshold=2.0,  # skip hallucinated text in long silences
            verbose=None,
        )
        words = [
            Word(text=w["word"], start=float(w["start"]), end=float(w["end"]), prob=w.get("probability"))
            for seg in res.get("segments", [])
            for w in seg.get("words", [])
        ]
        return res.get("language"), words


class FasterWhisperBackend:
    name = "faster-whisper"

    def __init__(self, model: str):
        self.model = model
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise DependencyMissingError("faster-whisper is not installed: `uv sync --extra server`.") from e
        self._m = WhisperModel(model, device="auto", compute_type="default")

    def transcribe(self, audio: np.ndarray, language: str | None) -> tuple[str | None, list[Word]]:
        segments, info = self._m.transcribe(
            audio,
            language=language,
            word_timestamps=True,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        words = [
            Word(text=w.word, start=float(w.start), end=float(w.end), prob=float(w.probability))
            for seg in segments
            for w in (seg.words or [])
        ]
        return info.language, words


def get_backend(settings: Settings, model: str | None = None) -> Backend:
    name = settings.resolved_transcribe_backend()
    model = model or settings.whisper_model
    return MLXBackend(model) if name == "mlx" else FasterWhisperBackend(model)


def cache_key(backend: str, model: str, language: str | None) -> str:
    return f"{backend}|{model}|{language or 'auto'}|v1"


# --------------------------------------------------------------------------- stage


def transcribe_source(
    ws: SourceWorkspace,
    settings: Settings,
    *,
    backend: Backend | None = None,
    force: bool = False,
) -> tuple[Transcript, bool]:
    """Returns (transcript, cached)."""
    src = ws.load_source()
    require_rights(src)
    backend_name = backend.name if backend else settings.resolved_transcribe_backend()
    model_name = backend.model if backend else settings.whisper_model
    key = cache_key(backend_name, model_name, settings.whisper_language)

    if not force:
        existing = read_model(ws.transcript_json, Transcript)
        if existing and existing.cache_key == key:
            log.info("transcript cache hit (%s)", key)
            return existing, True

    wav = ensure_audio(ws, settings)
    audio = load_wav(wav)
    duration = len(audio) / SAMPLE_RATE
    backend = backend or get_backend(settings, model_name)
    chunks = plan_chunks(
        duration,
        settings.transcribe_chunk_threshold_s,
        settings.transcribe_chunk_s,
        settings.transcribe_chunk_overlap_s,
    )
    key_hash = hashlib.sha1(key.encode()).hexdigest()[:8]
    words: list[Word] = []
    language: str | None = settings.whisper_language
    t0 = time.perf_counter()
    for ch in chunks:
        cpath = ws.chunks_dir / f"{key_hash}_{ch.idx:03d}.json"
        cached = None if force else read_json(cpath)
        if isinstance(cached, dict):
            cw = [Word.model_validate(w) for w in cached["words"]]
            language = language or cached.get("language")
        else:
            seg = audio[int(ch.audio_start * SAMPLE_RATE) : int(ch.audio_end * SAMPLE_RATE)]
            log.info(
                "transcribing %s chunk %d/%d (%.0f-%.0fs) with %s:%s",
                ws.id, ch.idx + 1, len(chunks), ch.audio_start, ch.audio_end, backend.name, backend.model,
            )  # fmt: skip
            lang, raw = backend.transcribe(seg, language)
            language = language or lang
            shifted = [
                w.model_copy(update={"start": w.start + ch.audio_start, "end": w.end + ch.audio_start})
                for w in raw
            ]
            cw = keep_nominal(shifted, ch)
            if len(chunks) > 1:
                write_json(cpath, {"language": lang, "words": [w.model_dump() for w in cw]})
        words.extend(cw)

    words = clean_words(words)
    if not words:
        raise TranscriptionError("no speech detected in this source")
    elapsed = time.perf_counter() - t0
    log.info(
        "transcribed %.0fs of audio in %.1fs (%.1fx realtime), %d words",
        duration,
        elapsed,
        duration / max(elapsed, 1e-6),
        len(words),
    )

    if settings.diarize:
        log.warning("diarization (pyannote) is wired in M2; transcript has no speaker labels yet")

    tr = Transcript(
        language=language,
        backend=backend.name,
        model=backend.model,
        cache_key=key,
        duration_s=round(duration, 3),
        chunks=len(chunks),
        words=words,
    )
    write_json(ws.transcript_json, tr)
    return tr, False
