"""Unit economics: processing time per stage and LLM tokens/cost per source, persisted to run.json."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import datetime

from pydantic import BaseModel, Field

from .models import STAGES, LLMUsageTotals, StageStatus, utcnow
from .workspace import SourceWorkspace, read_model, write_json


class UsageLedger:
    """Thread-safe accumulator for LLM usage (windows are scored concurrently)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._t = LLMUsageTotals()

    def record(
        self,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        cost_usd: float = 0.0,
        estimated: bool = False,
        cache_hit: bool = False,
    ) -> None:
        with self._lock:
            if cache_hit:
                self._t.cache_hits += 1
                return
            self._t.calls += 1
            self._t.prompt_tokens += prompt_tokens
            self._t.completion_tokens += completion_tokens
            self._t.cost_usd += cost_usd
            self._t.cost_estimated = self._t.cost_estimated or estimated

    def totals(self) -> LLMUsageTotals:
        with self._lock:
            return self._t.model_copy()


class RunState(BaseModel):
    source_id: str
    source_duration_s: float = 0.0
    stages: dict[str, StageStatus] = Field(default_factory=lambda: {s: StageStatus() for s in STAGES})
    llm: LLMUsageTotals = Field(default_factory=LLMUsageTotals)
    llm_by_stage: dict[str, LLMUsageTotals] = Field(default_factory=dict)
    clips_rendered: int = 0
    updated_at: datetime = Field(default_factory=utcnow)

    @property
    def processing_seconds(self) -> float:
        return sum(s.seconds or 0.0 for s in self.stages.values())

    def economics(self) -> dict:
        clips = max(self.clips_rendered, 0)
        mins = self.source_duration_s / 60 if self.source_duration_s else 0
        return {
            "processing_seconds": round(self.processing_seconds, 2),
            "source_minutes": round(mins, 2),
            "processing_seconds_per_source_minute": round(self.processing_seconds / mins, 2)
            if mins
            else None,
            "llm_cost_usd": round(self.llm.cost_usd, 6),
            "llm_cost_estimated": self.llm.cost_estimated,
            "llm_prompt_tokens": self.llm.prompt_tokens,
            "llm_completion_tokens": self.llm.completion_tokens,
            "llm_calls": self.llm.calls,
            "llm_cache_hits": self.llm.cache_hits,
            "clips": clips,
            "llm_cost_per_clip_usd": round(self.llm.cost_usd / clips, 6) if clips else None,
        }


class RunTracker:
    def __init__(self, ws: SourceWorkspace):
        self.ws = ws
        self.state = read_model(ws.run_json, RunState) or RunState(source_id=ws.id)
        self._t0: dict[str, float] = {}
        self.on_start: Callable[[str], None] | None = None  # live progress for job queues

    def save(self) -> None:
        self.state.updated_at = utcnow()
        write_json(self.ws.run_json, self.state)

    def start(self, stage: str) -> None:
        st = self.state.stages.setdefault(stage, StageStatus())
        st.status = "running"
        st.attempts += 1
        st.started_at = utcnow()
        st.finished_at = None
        st.error = None
        st.cached = False
        self._t0[stage] = time.perf_counter()
        self.save()
        if self.on_start:
            self.on_start(stage)

    def finish(self, stage: str, *, cached: bool = False) -> None:
        st = self.state.stages[stage]
        st.status = "done"
        st.cached = cached
        st.finished_at = utcnow()
        st.seconds = round(time.perf_counter() - self._t0.pop(stage, time.perf_counter()), 3)
        self.save()

    def record(self, stage: str, *, seconds: float, cached: bool, attempts: int = 1) -> None:
        """Record a stage that ran before the workspace existed (ingest)."""
        st = self.state.stages.setdefault(stage, StageStatus())
        st.status, st.cached, st.attempts = "done", cached, attempts
        st.finished_at, st.seconds, st.error = utcnow(), round(seconds, 3), None
        self.save()

    def fail(self, stage: str, error: str) -> None:
        st = self.state.stages[stage]
        st.status = "failed"
        st.error = error[-4000:]
        st.finished_at = utcnow()
        st.seconds = round(time.perf_counter() - self._t0.pop(stage, time.perf_counter()), 3)
        self.save()

    def add_llm_usage(self, stage: str, usage: LLMUsageTotals) -> None:
        prev = self.state.llm_by_stage.get(stage, LLMUsageTotals())
        merged = LLMUsageTotals(
            calls=prev.calls + usage.calls,
            cache_hits=prev.cache_hits + usage.cache_hits,
            prompt_tokens=prev.prompt_tokens + usage.prompt_tokens,
            completion_tokens=prev.completion_tokens + usage.completion_tokens,
            cost_usd=prev.cost_usd + usage.cost_usd,
            cost_estimated=prev.cost_estimated or usage.cost_estimated,
        )
        self.state.llm_by_stage[stage] = merged
        tot = LLMUsageTotals()
        for u in self.state.llm_by_stage.values():
            tot.calls += u.calls
            tot.cache_hits += u.cache_hits
            tot.prompt_tokens += u.prompt_tokens
            tot.completion_tokens += u.completion_tokens
            tot.cost_usd += u.cost_usd
            tot.cost_estimated = tot.cost_estimated or u.cost_estimated
        self.state.llm = tot
        self.save()
