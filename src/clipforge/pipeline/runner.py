"""Runs the stages for one source with status, retries, timing and cost tracking.

Every stage is a plain function over the workspace, so M3 can enqueue each one as an
RQ job with the same retry semantics; this runner is the in-process equivalent.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TypeVar

from ..config import Settings
from ..errors import TransientError
from ..llm import LLMClient
from ..log import source_log
from ..models import ClipRecord, HighlightResult, Signals, Transcript
from ..rights import require_rights
from ..telemetry import RunState, RunTracker, UsageLedger
from ..workspace import SourceWorkspace, read_model
from .highlights import HighlightOptions, detect_highlights
from .metadata import write_post_kits
from .render import RenderOptions, render_all
from .signals import compute_signals
from .transcribe import Backend, transcribe_source

log = logging.getLogger(__name__)
T = TypeVar("T")

RETRY_DELAYS = (5.0, 20.0, 60.0)


def run_stage[T](
    tracker: RunTracker,
    name: str,
    fn: Callable[[], tuple[T, bool]],
    *,
    retries: int,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run fn() -> (result, cached). Retries TransientError; any other error fails the stage."""
    attempt = 0
    while True:
        tracker.start(name)
        try:
            result, cached = fn()
        except TransientError as e:
            if attempt < retries:
                delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
                log.warning(
                    "%s: transient failure (%s); retry %d/%d in %.0fs", name, e, attempt + 1, retries, delay
                )
                tracker.fail(name, f"transient (retrying): {e}")
                sleep(delay)
                attempt += 1
                continue
            tracker.fail(name, str(e))
            raise
        except Exception as e:
            tracker.fail(name, f"{type(e).__name__}: {e}")
            raise
        tracker.finish(name, cached=cached)
        log.info("stage %s done%s", name, " (cached)" if cached else "")
        return result


@dataclass
class PipelineResult:
    state: RunState
    transcript: Transcript
    signals: Signals | None
    highlights: HighlightResult
    clips: list[ClipRecord] = field(default_factory=list)
    render_failures: list[dict] = field(default_factory=list)


def process_source(
    ws: SourceWorkspace,
    settings: Settings,
    *,
    hopts: HighlightOptions,
    ropts: RenderOptions,
    force: set[str] | None = None,
    backend: Backend | None = None,
    llm: LLMClient | None = None,
    render: bool = True,
    on_stage: Callable[[str], None] | None = None,
) -> PipelineResult:
    """transcribe -> signals -> highlights -> render for an already-ingested source."""
    force = force or set()
    src = ws.load_source()
    require_rights(src)
    tracker = RunTracker(ws)
    tracker.on_start = on_stage
    tracker.state.source_duration_s = src.duration_s
    with source_log(ws.log_file):
        log.info(
            "processing %s: %r by %s (%.0fs, rights=%s)",
            ws.id,
            src.title,
            src.creator_name,
            src.duration_s,
            src.rights.basis,
        )
        transcript = run_stage(
            tracker,
            "transcribe",
            lambda: transcribe_source(ws, settings, backend=backend, force="transcribe" in force),
            retries=settings.stage_retries,
        )
        signals = run_stage(
            tracker,
            "signals",
            lambda: compute_signals(ws, settings, transcript, force="signals" in force),
            retries=settings.stage_retries,
        )

        ledger = UsageLedger()
        llm_settings = settings.llm_settings_for(hopts.scorer)
        if hopts.uses_llm and llm is None:
            llm = LLMClient(llm_settings, ledger=ledger, cache_dir=ws.llm_cache_dir)
        elif llm is not None:
            ledger = llm.ledger
        before = ledger.totals()
        try:
            highlights = run_stage(
                tracker,
                "highlights",
                lambda: detect_highlights(
                    ws, settings, transcript, signals, opts=hopts, llm=llm, force="highlights" in force
                ),
                retries=settings.stage_retries,
            )
        finally:
            tracker.add_llm_usage("highlights", _usage_delta(before, ledger.totals()))

        clips: list[ClipRecord] = []
        failures: list[dict] = []
        if render:
            clips, failures = run_stage(
                tracker,
                "render",
                lambda: _render(ws, settings, transcript, signals, highlights, ropts, "render" in force),
                retries=0,
            )
            tracker.state.clips_rendered = len(clips)
            tracker.save()
        if clips and settings.post_metadata:
            before = ledger.totals()
            try:
                run_stage(
                    tracker,
                    "metadata",
                    lambda: write_post_kits(
                        ws, llm_settings, clips, transcript, llm=llm, use_llm=hopts.uses_llm
                    ),
                    retries=0,
                )
            finally:
                tracker.add_llm_usage("metadata", _usage_delta(before, ledger.totals()))
        econ = tracker.state.economics()
        log.info(
            "done: %d clips, %.1fs processing, LLM $%.4f%s (%d calls, %d cached)",
            len(clips), econ["processing_seconds"], econ["llm_cost_usd"],
            " est." if econ["llm_cost_estimated"] else "", econ["llm_calls"], econ["llm_cache_hits"],
        )  # fmt: skip
    return PipelineResult(tracker.state, transcript, signals, highlights, clips, failures)


def ingest_source(
    do_ingest: Callable[[], SourceWorkspace],
    settings: Settings,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> SourceWorkspace:
    """Run an ingest callable with transient-failure retries, then record it in run.json."""
    t0 = time.perf_counter()
    attempt = 0
    while True:
        try:
            ws = do_ingest()
            break
        except TransientError as e:
            if attempt >= settings.stage_retries:
                raise
            delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
            log.warning(
                "ingest: transient failure (%s); retry %d/%d in %.0fs",
                e,
                attempt + 1,
                settings.stage_retries,
                delay,
            )
            sleep(delay)
            attempt += 1
    tracker = RunTracker(ws)
    src = ws.load_source()
    tracker.state.source_duration_s = src.duration_s if src else 0.0
    tracker.record("ingest", seconds=time.perf_counter() - t0, cached=False, attempts=attempt + 1)
    return ws


def _usage_delta(before, after):
    return after.model_copy(
        update={
            "calls": after.calls - before.calls,
            "cache_hits": after.cache_hits - before.cache_hits,
            "prompt_tokens": after.prompt_tokens - before.prompt_tokens,
            "completion_tokens": after.completion_tokens - before.completion_tokens,
            "cost_usd": after.cost_usd - before.cost_usd,
        }
    )


def _render(ws, settings, transcript, signals, highlights, ropts, force):
    clips, failures, cached = render_all(ws, settings, transcript, signals, highlights, ropts, force=force)
    return (clips, failures), cached


def load_state(ws: SourceWorkspace) -> RunState | None:
    return read_model(ws.run_json, RunState)
