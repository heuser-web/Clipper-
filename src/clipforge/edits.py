"""Reviewer edits for one clip (clips/{id}/edits.json).

Values are absolute (not offsets), so applying them twice is harmless and they survive
any number of re-renders, including a full pipeline re-run.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from .models import Candidate, Word
from .workspace import SourceWorkspace, read_model, write_json


class ClipEdits(BaseModel):
    start: float | None = None
    end: float | None = None
    hook_line: str | None = None
    preset: str | None = None
    layout: str | None = None  # auto | center | face | letterbox | stacked
    tighten: bool | None = None  # cut pauses/fillers (None = job default)
    words: dict[int, str] = Field(default_factory=dict)  # transcript word index -> text ("" hides it)


def load_edits(ws: SourceWorkspace, clip_id: str) -> ClipEdits:
    return read_model(ws.clip_dir(clip_id) / "edits.json", ClipEdits) or ClipEdits()


def save_edits(ws: SourceWorkspace, clip_id: str, edits: ClipEdits) -> None:
    write_json(ws.clip_dir(clip_id) / "edits.json", edits)


def apply_to_candidate(c: Candidate, e: ClipEdits) -> Candidate:
    upd = {
        k: v for k, v in {"start": e.start, "end": e.end, "hook_line": e.hook_line}.items() if v is not None
    }
    return c.model_copy(update=upd) if upd else c


def apply_to_words(words: list[Word], e: ClipEdits) -> list[Word]:
    if not e.words:
        return words
    out = []
    for i, w in enumerate(words):
        text = e.words.get(i)
        if text is None:
            out.append(w)
        elif text.strip():
            out.append(w.model_copy(update={"text": text.strip()}))
    return out
