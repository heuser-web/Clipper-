"""On-disk layout for one source. The workspace *is* the cache: a stage whose output
file exists (with a matching cache key) is skipped on re-run.

data/sources/{source_id}/
  source.json            SourceRecord (incl. rights)
  media/source.<ext>     original download / upload
  audio.wav              16 kHz mono PCM (transcription + signals)
  transcript.json        word-level transcript
  transcript_chunks/     per-chunk cache for long (>2h) sources
  signals.json           per-second signals
  llm_cache/             raw LLM responses keyed by prompt hash
  highlights.json        ranked candidates (selected + rejected, with reasons)
  clips/{clip_id}/       clip.mp4, clip.srt, captions.ass, cover.jpg, clip.json
  run.json               stage statuses, timings, LLM usage + cost
  logs/pipeline.log
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from .errors import RightsGateError
from .models import SourceRecord

M = TypeVar("M", bound=BaseModel)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, data: object) -> None:
    if isinstance(data, BaseModel):
        text = data.model_dump_json(indent=2)
    else:
        text = json.dumps(data, indent=2, ensure_ascii=False, default=str)
    atomic_write_text(path, text)


def read_json(path: Path) -> object | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def read_model[M: BaseModel](path: Path, model: type[M]) -> M | None:
    if not path.exists():
        return None
    return model.model_validate_json(path.read_text(encoding="utf-8"))


class SourceWorkspace:
    def __init__(self, sources_dir: Path, source_id: str):
        self.id = source_id
        self.dir = sources_dir / source_id

    # paths ------------------------------------------------------------------
    @property
    def media_dir(self) -> Path:
        return self.dir / "media"

    @property
    def source_json(self) -> Path:
        return self.dir / "source.json"

    @property
    def niche_json(self) -> Path:
        return self.dir / "niche.json"

    def niche(self) -> str | None:
        """The source's niche id (chosen or detected at the highlights stage), if known."""
        data = read_json(self.niche_json)
        return data.get("niche") if isinstance(data, dict) else None

    @property
    def audio_wav(self) -> Path:
        return self.dir / "audio.wav"

    @property
    def transcript_json(self) -> Path:
        return self.dir / "transcript.json"

    @property
    def chunks_dir(self) -> Path:
        return self.dir / "transcript_chunks"

    @property
    def signals_json(self) -> Path:
        return self.dir / "signals.json"

    @property
    def llm_cache_dir(self) -> Path:
        return self.dir / "llm_cache"

    @property
    def highlights_json(self) -> Path:
        return self.dir / "highlights.json"

    @property
    def clips_dir(self) -> Path:
        return self.dir / "clips"

    @property
    def run_json(self) -> Path:
        return self.dir / "run.json"

    @property
    def log_file(self) -> Path:
        return self.dir / "logs" / "pipeline.log"

    def clip_dir(self, clip_id: str) -> Path:
        return self.clips_dir / clip_id

    # helpers ----------------------------------------------------------------
    def ensure(self) -> SourceWorkspace:
        for d in (self.dir, self.media_dir, self.clips_dir, self.log_file.parent):
            d.mkdir(parents=True, exist_ok=True)
        return self

    def exists(self) -> bool:
        return self.source_json.exists()

    def load_source(self) -> SourceRecord | None:
        try:
            return read_model(self.source_json, SourceRecord)
        except ValidationError as e:
            if any(err["loc"] and err["loc"][0] == "rights" for err in e.errors()):
                raise RightsGateError(
                    f"source {self.id} has an invalid rights record; refusing to process"
                ) from e
            raise

    def save_source(self, rec: SourceRecord) -> None:
        write_json(self.source_json, rec)

    def media_path(self) -> Path:
        rec = self.load_source()
        if not rec or not rec.media_file:
            raise FileNotFoundError(f"source {self.id} has no media yet (run ingest)")
        return self.dir / rec.media_file
