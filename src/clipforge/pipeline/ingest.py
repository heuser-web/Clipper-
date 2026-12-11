"""INGEST: URL (yt-dlp) or local file -> data/sources/{id}/media + source.json.

Source ids are deterministic (extractor+video id, or file content hash) so re-ingesting
the same video reuses everything already computed for it.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from pathlib import Path

from ..config import Settings
from ..errors import IngestError, RightsGateError, TransientError
from ..media import ffmpeg
from ..models import Rights, SourceRecord
from ..workspace import SourceWorkspace

log = logging.getLogger(__name__)

# yt-dlp error substrings that will not fix themselves on retry
_PERMANENT = (
    "private video",
    "video is private",
    "video unavailable",
    "video is unavailable",  # NB: not bare "unavailable" — "503 Service Unavailable" must stay retryable
    "not available in your country",
    "uploader has not made this video available",
    "confirm you're not a bot",  # needs cookies (--cookies-from-browser); retrying won't help
    "sign in to confirm your age",
    "members-only",
    "join this channel",
    "this video is not available",
    "unsupported url",
    "is not a valid url",
    "has been removed",
    "account associated with this video has been terminated",
    "copyright",
    "premieres in",
    "requested format is not available",
)


def _slug(s: str, n: int = 10) -> str:
    return re.sub(r"[^a-z0-9]+", "", s.lower())[:n] or "src"


def source_id_for_video(extractor: str, video_id: str) -> str:
    h = hashlib.sha1(f"{extractor}:{video_id}".encode()).hexdigest()[:10]
    return f"{_slug(extractor)}-{h}"


def file_sha256(path: Path, chunk: int = 8 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def _check_rights(rights: Rights | None) -> Rights:
    if not isinstance(rights, Rights):
        raise RightsGateError("rights_basis is required before ingest; refusing to download or copy media.")
    return rights


def _find_media(media_dir: Path) -> Path | None:
    files = [
        p
        for p in media_dir.glob("source.*")
        if p.suffix not in (".part", ".ytdl", ".json", ".tmp") and ".part" not in p.name and p.is_file()
    ]
    return max(files, key=lambda p: p.stat().st_size) if files else None


def _validate_media(path: Path, settings: Settings) -> ffmpeg.MediaInfo:
    info = ffmpeg.probe(path, settings)
    if not info.has_video:
        raise IngestError(f"{path.name} has no video stream.")
    if not info.has_audio:
        raise IngestError(f"{path.name} has no audio stream; clips need speech to caption.")
    if info.duration_s < settings.clip_min_s:
        raise IngestError(f"source is {info.duration_s:.1f}s, shorter than the minimum clip length.")
    if info.duration_s > settings.transcribe_chunk_threshold_s:
        log.info(
            "long source (%.1f h): transcription will run in %.0f-minute chunks",
            info.duration_s / 3600,
            settings.transcribe_chunk_s / 60,
        )
    return info


# --------------------------------------------------------------------------- URL


def _ydl_error(e: Exception) -> Exception:
    msg = str(e)
    low = msg.lower()
    if any(p in low for p in _PERMANENT):
        return IngestError(f"download refused: {msg}")
    return TransientError(f"download failed (will retry): {msg}")


def js_runtimes() -> dict[str, dict]:
    """yt-dlp needs a JavaScript runtime to solve YouTube's player challenges (it defaults to Deno).
    Use whichever is installed so a Mac with only Node still gets every format."""
    for rt in ("deno", "node", "bun"):
        if shutil.which(rt):
            return {rt: {}}
    log.warning("no JS runtime (deno/node/bun) found; YouTube may offer fewer formats. `brew install deno`")
    return {}


def ingest_url(
    url: str,
    rights: Rights,
    settings: Settings,
    *,
    creator_name: str | None = None,
) -> SourceWorkspace:
    _check_rights(rights)
    import yt_dlp  # heavy import; keep CLI startup fast

    ffmpeg_path = ffmpeg.ffmpeg_bin(settings)  # needed by yt-dlp to merge video+audio; fail early if missing
    base_opts: dict = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "ffmpeg_location": str(Path(ffmpeg_path).parent),
    }
    if runtimes := js_runtimes():
        base_opts["js_runtimes"] = runtimes
    try:
        with yt_dlp.YoutubeDL(base_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise _ydl_error(e) from e
    if not info:
        raise IngestError(f"no video information returned for {url}")
    if info.get("_type") == "playlist" or info.get("entries") is not None:
        raise IngestError("That URL is a playlist/channel. Pass individual video URLs (humans pick sources).")
    if info.get("is_live"):
        raise IngestError("That is a live stream in progress. Ingest the VOD once the stream has ended.")

    extractor = info.get("extractor_key") or info.get("extractor") or "web"
    sid = source_id_for_video(extractor, str(info.get("id") or url))
    ws = SourceWorkspace(settings.sources_dir, sid).ensure()

    existing = ws.load_source()
    media = _find_media(ws.media_dir)
    if existing and media and existing.media_file:
        log.info("source %s already downloaded; reusing (%s)", sid, media.name)
        if existing.rights != rights:
            existing.rights = rights
            ws.save_source(existing)
        return ws

    max_h = settings.download_max_height
    opts = {
        **base_opts,
        "format": f"bv*[height<={max_h}]+ba/b[height<={max_h}]/bv*+ba/b",
        "merge_output_format": "mkv",  # any codec pairing fits in mkv; ffmpeg reads it fine
        "outtmpl": str(ws.media_dir / "source.%(ext)s"),
        "retries": settings.download_retries,
        "fragment_retries": settings.download_retries,
        "continuedl": True,
        "concurrent_fragment_downloads": 4,
        "progress_hooks": [_progress_logger(sid)],
    }
    log.info("downloading %s (%s) -> %s", info.get("title"), url, ws.media_dir)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([info.get("webpage_url") or url])
    except yt_dlp.utils.DownloadError as e:
        raise _ydl_error(e) from e

    media = _find_media(ws.media_dir)
    if not media:
        raise TransientError("download finished but no media file was found")
    mi = _validate_media(media, settings)

    rec = SourceRecord(
        id=sid,
        kind="url",
        input=url,
        original_url=info.get("webpage_url") or url,
        title=info.get("title") or "",
        creator_name=creator_name or info.get("channel") or info.get("uploader") or "",
        channel_url=info.get("channel_url") or info.get("uploader_url"),
        extractor=extractor,
        external_id=str(info.get("id") or ""),
        duration_s=mi.duration_s,
        width=mi.width,
        height=mi.height,
        fps=mi.fps,
        media_file=str(media.relative_to(ws.dir)),
        rights=rights,
    )
    ws.save_source(rec)
    return ws


def _progress_logger(sid: str):
    last = {"pct": -10}

    def hook(d: dict) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                pct = int(100 * (d.get("downloaded_bytes") or 0) / total)
                if pct >= last["pct"] + 10:
                    last["pct"] = pct
                    log.info("[%s] download %d%%", sid, pct)
        elif d.get("status") == "finished":
            log.info("[%s] download finished: %s", sid, Path(d.get("filename", "")).name)

    return hook


# --------------------------------------------------------------------------- file


def ingest_file(
    path: Path,
    rights: Rights,
    settings: Settings,
    *,
    creator_name: str | None = None,
    original_url: str | None = None,
    title: str | None = None,
) -> SourceWorkspace:
    _check_rights(rights)
    path = path.expanduser().resolve()
    if not path.is_file():
        raise IngestError(f"file not found: {path}")
    ffmpeg.ffprobe_bin(settings)  # fail early with an install hint

    digest = file_sha256(path)
    sid = f"file-{digest[:12]}"
    ws = SourceWorkspace(settings.sources_dir, sid).ensure()
    dest = ws.media_dir / f"source{path.suffix.lower() or '.mp4'}"
    if not dest.exists():
        try:
            os.link(path, dest)  # instant, no extra disk; falls back to copy across volumes
        except OSError:
            shutil.copy2(path, dest)
    mi = _validate_media(dest, settings)

    existing = ws.load_source()
    rec = SourceRecord(
        id=sid,
        kind="file",
        input=str(path),
        original_url=original_url or (existing.original_url if existing else None),
        title=title or (existing.title if existing else "") or path.stem,
        creator_name=creator_name or (existing.creator_name if existing else ""),
        duration_s=mi.duration_s,
        width=mi.width,
        height=mi.height,
        fps=mi.fps,
        media_file=str(dest.relative_to(ws.dir)),
        rights=rights,
    )
    ws.save_source(rec)
    return ws
