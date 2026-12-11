"""Thin, testable wrappers around the ffmpeg / ffprobe CLIs."""

from __future__ import annotations

import functools
import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings, get_settings, is_apple_silicon
from ..errors import DependencyMissingError, FFmpegError

log = logging.getLogger(__name__)

INSTALL_HINT = (
    "ffmpeg/ffprobe not found. Install it with `brew install ffmpeg` (macOS) or "
    "`apt-get install ffmpeg` (Debian/Ubuntu), or point CLIPFORGE_FFMPEG_BIN / "
    "CLIPFORGE_FFPROBE_BIN at the binaries."
)


def resolve_bin(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise DependencyMissingError(INSTALL_HINT)
    return path


def ffmpeg_bin(settings: Settings | None = None) -> str:
    return resolve_bin((settings or get_settings()).ffmpeg_bin)


def ffprobe_bin(settings: Settings | None = None) -> str:
    return resolve_bin((settings or get_settings()).ffprobe_bin)


def ffmpeg_available(settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    return bool(shutil.which(s.ffmpeg_bin) and shutil.which(s.ffprobe_bin))


def run_ffmpeg(
    args: list[str],
    *,
    settings: Settings | None = None,
    cwd: Path | None = None,
    timeout: float | None = None,
    what: str = "ffmpeg",
) -> subprocess.CompletedProcess[str]:
    cmd = [ffmpeg_bin(settings), "-hide_banner", "-nostdin", "-y", *args]
    log.debug("run: %s", " ".join(cmd))
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as e:
        raise FFmpegError(f"{what} timed out after {timeout}s", cmd=cmd, stderr=str(e.stderr or "")) from e
    if proc.returncode != 0:
        raise FFmpegError(f"{what} failed (exit {proc.returncode})", cmd=cmd, stderr=proc.stderr)
    return proc


# --------------------------------------------------------------------------- probe


@dataclass
class MediaInfo:
    duration_s: float
    width: int
    height: int
    fps: float
    has_video: bool
    has_audio: bool
    video_codec: str | None
    audio_codec: str | None


def _parse_rate(rate: str | None) -> float:
    if not rate or rate in ("0/0", "0"):
        return 0.0
    if "/" in rate:
        n, d = rate.split("/", 1)
        return float(n) / float(d) if float(d) else 0.0
    return float(rate)


def parse_probe(data: dict) -> MediaInfo:
    streams = data.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and not _is_cover_art(s)), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    width = int(v.get("width", 0)) if v else 0
    height = int(v.get("height", 0)) if v else 0
    if v and _rotation(v) in (90, 270):  # ffmpeg auto-rotates on decode, so report displayed size
        width, height = height, width
    duration = float(data.get("format", {}).get("duration") or (v or a or {}).get("duration") or 0.0)
    fps = _parse_rate(v.get("avg_frame_rate")) or _parse_rate(v.get("r_frame_rate")) if v else 0.0
    return MediaInfo(
        duration_s=duration,
        width=width,
        height=height,
        fps=round(fps, 3),
        has_video=v is not None,
        has_audio=a is not None,
        video_codec=v.get("codec_name") if v else None,
        audio_codec=a.get("codec_name") if a else None,
    )


def _is_cover_art(stream: dict) -> bool:
    return bool(stream.get("disposition", {}).get("attached_pic"))


def _rotation(stream: dict) -> int:
    rot = 0
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(float(sd["rotation"]))
    if not rot:
        rot = int(float(stream.get("tags", {}).get("rotate", 0) or 0))
    return abs(rot) % 360


def probe(path: Path, settings: Settings | None = None) -> MediaInfo:
    cmd = [
        ffprobe_bin(settings),
        "-v", "error",
        "-print_format", "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]  # fmt: skip
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise FFmpegError(f"ffprobe could not read {path.name}", cmd=cmd, stderr=proc.stderr)
    return parse_probe(json.loads(proc.stdout or "{}"))


# --------------------------------------------------------------------------- audio


def extract_audio(
    src: Path, dst: Path, *, sample_rate: int = 16000, settings: Settings | None = None
) -> Path:
    """Decode the first audio track to 16 kHz mono 16-bit PCM WAV (Whisper's native format)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".tmp.wav")
    run_ffmpeg(
        [
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-c:a",
            "pcm_s16le",
            str(tmp),
        ],
        settings=settings,
        what="audio extraction",
    )
    tmp.replace(dst)
    return dst


# --------------------------------------------------------------------------- capabilities


@functools.lru_cache(maxsize=4)
def _ffmpeg_list(bin_path: str, flag: str) -> str:
    proc = subprocess.run([bin_path, "-hide_banner", flag], capture_output=True, text=True, check=False)
    return proc.stdout


def has_encoder(name: str, settings: Settings | None = None) -> bool:
    out = _ffmpeg_list(ffmpeg_bin(settings), "-encoders")
    return any(line.split()[1:2] == [name] for line in out.splitlines() if line.strip())


def has_filter(name: str, settings: Settings | None = None) -> bool:
    out = _ffmpeg_list(ffmpeg_bin(settings), "-filters")
    return any(line.split()[1:2] == [name] for line in out.splitlines() if line.strip())


@functools.lru_cache(maxsize=4)
def _encoder_works(bin_path: str, encoder: str) -> bool:
    """Encoders can be compiled in but unusable (e.g. VideoToolbox in some sandboxes). Try 3 frames."""
    cmd = [
        bin_path, "-hide_banner", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:r=30:d=0.1",
        "-c:v", encoder, "-pix_fmt", "yuv420p", "-f", "null", "-",
    ]  # fmt: skip
    return subprocess.run(cmd, capture_output=True, text=True, check=False).returncode == 0


def pick_video_encoder(settings: Settings | None = None) -> str:
    s = settings or get_settings()
    binp = ffmpeg_bin(s)
    order = (
        [s.video_encoder]
        if s.video_encoder != "auto"
        else (["h264_videotoolbox", "libx264"] if is_apple_silicon() else ["libx264", "h264_videotoolbox"])
    )
    for enc in order:
        if has_encoder(enc, s) and _encoder_works(binp, enc):
            return enc
    if s.video_encoder != "auto":
        raise DependencyMissingError(
            f"Requested encoder {s.video_encoder} is not available in this ffmpeg build."
        )
    raise DependencyMissingError(
        "No usable H.264 encoder (h264_videotoolbox or libx264) in this ffmpeg build."
    )


def video_encoder_args(encoder: str, settings: Settings | None = None) -> list[str]:
    s = settings or get_settings()
    if encoder == "h264_videotoolbox":
        rate = s.video_bitrate
        return [
            "-c:v", "h264_videotoolbox", "-profile:v", "high", "-b:v", rate,
            "-maxrate", _scale_rate(rate, 1.5), "-bufsize", _scale_rate(rate, 2.0),
            "-allow_sw", "1",
        ]  # fmt: skip
    return [
        "-c:v", "libx264", "-preset", s.x264_preset, "-crf", str(s.x264_crf),
        "-profile:v", "high", "-level:v", "4.2",
    ]  # fmt: skip


def _scale_rate(rate: str, k: float) -> str:
    units = {"k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6}
    if rate and rate[-1] in units:
        return f"{int(float(rate[:-1]) * units[rate[-1]] * k)}"
    return f"{int(float(rate) * k)}"


# --------------------------------------------------------------------------- escaping


def _escape(value: str, special: str) -> str:
    out = []
    for ch in value:
        if ch == "\\" or ch in special:
            out.append("\\")
        out.append(ch)
    return "".join(out)


def filter_value(value: str) -> str:
    """Escape a string for use as a filter option value inside -filter_complex.

    FFmpeg unescapes twice: once for the option parser (separators ':' and quotes)
    and once for the filtergraph parser ('[],;' and quotes). We escape in the
    reverse order so paths with spaces, colons or apostrophes survive intact.
    Pass the result as one argv element (no shell involved).
    """
    return _escape(_escape(value, "':"), "'[],;")
