"""Gameplay library for the stacked layout: your clip on top, gameplay looping underneath.

Each item lives in data/gameplay/{id}/ with item.json (title, rights, duration). Items need a
rights basis like any source; recording your own gameplay ("owned") is the cleanest path.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field

from .config import Settings
from .errors import ClipForgeError, IngestError, RightsGateError
from .media import ffmpeg
from .models import Rights, utcnow
from .pipeline.ingest import file_sha256
from .workspace import read_model, write_json

_ID = re.compile(r"^gp-[0-9a-f]{10}$")
MIN_SECONDS = 10.0


class GameplayItem(BaseModel):
    id: str
    title: str
    file: str  # name inside the item folder
    duration_s: float
    width: int
    height: int
    rights: Rights
    added_at: datetime = Field(default_factory=utcnow)


def library_dir(settings: Settings) -> Path:
    return settings.data_dir / "gameplay"


def item_path(settings: Settings, item: GameplayItem) -> Path:
    return library_dir(settings) / item.id / item.file


def add_gameplay(path: Path, rights: Rights, settings: Settings, *, title: str | None = None) -> GameplayItem:
    if not isinstance(rights, Rights):
        raise RightsGateError("gameplay needs a rights basis too (owned if you recorded it yourself)")
    path = path.expanduser().resolve()
    if not path.is_file():
        raise IngestError(f"file not found: {path}")
    info = ffmpeg.probe(path, settings)
    if not info.has_video:
        raise IngestError(f"{path.name} has no video stream")
    if info.duration_s < MIN_SECONDS:
        raise IngestError(f"gameplay should be at least {MIN_SECONDS:.0f}s long so it can loop smoothly")
    gid = f"gp-{file_sha256(path)[:10]}"
    d = library_dir(settings) / gid
    d.mkdir(parents=True, exist_ok=True)
    dest = d / f"gameplay{path.suffix.lower() or '.mp4'}"
    if not dest.exists():
        try:
            os.link(path, dest)
        except OSError:
            shutil.copy2(path, dest)
    item = GameplayItem(
        id=gid,
        title=(title or path.stem)[:120],
        file=dest.name,
        duration_s=info.duration_s,
        width=info.width,
        height=info.height,
        rights=rights,
    )
    write_json(d / "item.json", item)
    return item


def get_gameplay(settings: Settings, gid: str) -> GameplayItem | None:
    if not _ID.match(gid or ""):
        return None
    return read_model(library_dir(settings) / gid / "item.json", GameplayItem)


def list_gameplay(settings: Settings) -> list[GameplayItem]:
    root = library_dir(settings)
    items = [read_model(p, GameplayItem) for p in root.glob("gp-*/item.json")] if root.exists() else []
    return sorted((i for i in items if i), key=lambda i: i.added_at)


def _hash01(key: str) -> float:
    return int(hashlib.sha1(key.encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def pick_gameplay(settings: Settings, key: str, gameplay_id: str | None = None) -> GameplayItem:
    """A specific item, or a stable pseudo-random one per clip (same clip -> same gameplay)."""
    if gameplay_id:
        item = get_gameplay(settings, gameplay_id)
        if item is None:
            raise ClipForgeError(f"gameplay {gameplay_id!r} is not in the library")
        return item
    items = list_gameplay(settings)
    if not items:
        raise ClipForgeError("the gameplay library is empty; add a gameplay video first")
    return items[int(_hash01(key) * len(items)) % len(items)]


def loop_offset(item: GameplayItem, clip_duration: float, key: str) -> float:
    """Where in the gameplay to start, so clips sharing one gameplay file don't look identical."""
    span = item.duration_s - clip_duration
    return round(_hash01(f"{key}:offset") * span, 2) if span > 1 else 0.0
