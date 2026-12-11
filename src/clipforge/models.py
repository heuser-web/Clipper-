"""Pipeline artifacts. Each is persisted as JSON in the source workspace (and, from M3, indexed in SQL)."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- rights


class RightsBasis(StrEnum):
    OWNED = "owned"
    LICENSED = "licensed"
    CREATOR_CAMPAIGN = "creator_campaign"  # creator-authorized clipping program
    PERMISSION_GRANTED = "permission_granted"


class Rights(BaseModel):
    basis: RightsBasis
    proof_url: str | None = None  # link to license / campaign page / permission email
    note: str | None = None
    recorded_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- source


class SourceRecord(BaseModel):
    id: str
    kind: Literal["url", "file"]
    input: str  # what the human gave us: URL or local path
    original_url: str | None = None  # canonical page URL, used for credit
    title: str = ""
    creator_name: str = ""  # used for credit in captions/metadata
    channel_url: str | None = None
    extractor: str | None = None  # yt-dlp extractor key, e.g. "Youtube"
    external_id: str | None = None  # e.g. YouTube video id
    duration_s: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    media_file: str | None = None  # path relative to the source workspace
    rights: Rights
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- transcript


class Word(BaseModel):
    text: str
    start: float
    end: float
    prob: float | None = None
    speaker: str | None = None


class Transcript(BaseModel):
    language: str | None
    backend: str
    model: str
    cache_key: str
    duration_s: float
    chunks: int = 1
    words: list[Word]

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)


class Sentence(BaseModel):
    idx: int
    start: float
    end: float
    text: str
    w0: int  # first word index (inclusive)
    w1: int  # last word index (exclusive)


# --------------------------------------------------------------------------- signals


class Signals(BaseModel):
    """Per-second series (index i covers [i, i+1) seconds)."""

    duration_s: float
    rms_db: list[float]
    energy_z: list[float]
    speech_rate: list[float]  # words/sec, 3s smoothed
    scene_cuts: list[float] = []  # timestamps (s)
    face_count: list[int] | None = None  # M2
    laughter: list[float] | None = None  # M2+ (probability per second)


# --------------------------------------------------------------------------- highlights

RUBRIC_KEYS = (
    "hook_strength",
    "standalone_clarity",
    "emotional_intensity",
    "controversy_or_surprise",
    "payoff",
    "shareability",
    "rewatch_value",
)


class ScoreBreakdown(BaseModel):
    hook_strength: float = 0
    standalone_clarity: float = 0
    emotional_intensity: float = 0
    controversy_or_surprise: float = 0
    payoff: float = 0
    shareability: float = 0
    rewatch_value: float = 0  # clean loop / punchline ending / dense enough to watch twice

    @field_validator("*", mode="before")
    @classmethod
    def _clamp(cls, v: object) -> float:
        try:
            f = float(v)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, min(10.0, f))


class Candidate(BaseModel):
    id: str
    start: float
    end: float
    start_sentence: int
    end_sentence: int
    hook_line: str
    title: str
    score_breakdown: ScoreBreakdown
    overall_score: float  # LLM (or heuristic) score, 0-10
    hook_variants: list[str] = []  # alternative on-screen hooks for A/B posting (hook_line excluded)
    keywords: list[str] = []  # what people would type into search to find this moment
    quality: float = 0.0  # 0-10 rubric score (research weights, or weights learned from your posts)
    signal_score: float = 0.0  # 0-1, from audio/scene signals
    final_score: float = 0.0  # 0-100, what we rank by
    reason: str = ""
    scorer: Literal["llm", "heuristic"] = "llm"
    window: int | None = None
    adjustments: list[str] = []

    @property
    def duration(self) -> float:
        return self.end - self.start


class HighlightResult(BaseModel):
    source_id: str
    scorer: Literal["llm", "heuristic"]
    model: str | None
    options: dict
    selected: list[Candidate]
    rejected: list[dict] = []  # {candidate|raw, reason} for debugging the rubric
    all_candidates: int = 0
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- clips


class ClipFiles(BaseModel):
    video: str
    srt: str
    cover: str
    ass: str


class Credit(BaseModel):
    creator_name: str
    original_url: str | None
    rights_basis: RightsBasis

    @property
    def line(self) -> str:
        who = self.creator_name or "the original creator"
        return f"Credit: {who}" + (f" — {self.original_url}" if self.original_url else "")


class ClipRecord(BaseModel):
    id: str
    source_id: str
    rank: int
    candidate: Candidate
    status: Literal["pending_review", "approved", "rejected"] = "pending_review"
    files: ClipFiles
    credit: Credit
    render: dict  # encoder, preset, layout, size, fps, duration, seconds
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- jobs / telemetry

StageName = Literal["ingest", "transcribe", "signals", "highlights", "render", "metadata"]
STAGES: tuple[StageName, ...] = ("ingest", "transcribe", "signals", "highlights", "render", "metadata")


class StageStatus(BaseModel):
    status: Literal["pending", "running", "done", "failed", "skipped"] = "pending"
    attempts: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    seconds: float | None = None
    cached: bool = False
    error: str | None = None


class LLMUsageTotals(BaseModel):
    calls: int = 0
    cache_hits: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    cost_estimated: bool = False  # True if any call's cost came from our price table rather than the provider
