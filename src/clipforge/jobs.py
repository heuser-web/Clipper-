"""Background jobs. Redis + RQ when CLIPFORGE_REDIS_URL is set; otherwise one in-process
worker thread, so the dashboard works on a Mac with nothing extra installed.

Jobs run one at a time either way: transcription and encoding already use the whole machine,
and it keeps two jobs from writing the same source workspace.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import threading
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Settings, get_settings
from .db import Clip, Job, make_sessions
from .errors import ClipForgeError
from .models import ClipRecord, HighlightResult, Signals, Transcript, utcnow
from .rights import parse_rights
from .workspace import SourceWorkspace, read_model

log = logging.getLogger(__name__)


def sync_clips(sessions: sessionmaker[Session], ws: SourceWorkspace) -> None:
    """Index rendered clips. A re-rendered clip goes back to pending_review."""
    if not ws.clips_dir.exists():
        return
    with sessions.begin() as db:
        for cdir in ws.clips_dir.iterdir():
            rec = read_model(cdir / "clip.json", ClipRecord)
            if rec is None:
                continue
            blob = json.dumps(rec.render.get("fingerprint"), sort_keys=True, default=str)
            version = hashlib.sha1(blob.encode()).hexdigest()[:12]
            row = db.get(Clip, (ws.id, rec.id))
            if row is None:
                row = Clip(source_id=ws.id, clip_id=rec.id, version=version, status="pending_review")
                db.add(row)
            elif row.version != version:
                row.version, row.status, row.reviewed_at = version, "pending_review", None
            row.score, row.rank = rec.candidate.final_score, rec.rank


def _update(sessions: sessionmaker[Session], job_id: str, **fields) -> None:
    with sessions.begin() as db:
        job = db.get(Job, job_id)
        if job:
            for k, v in fields.items():
                setattr(job, k, v)


def _run_process(job: Job, settings: Settings, sessions: sessionmaker[Session]) -> None:
    from .pipeline.highlights import HighlightOptions
    from .pipeline.ingest import ingest_file, ingest_url
    from .pipeline.render import RenderOptions
    from .pipeline.runner import ingest_source, process_source

    p = job.params
    rights = parse_rights(p.get("rights"), p.get("proof"), p.get("note"))
    if job.source_id and SourceWorkspace(settings.sources_dir, job.source_id).exists():
        ws = SourceWorkspace(settings.sources_dir, job.source_id)  # retry: don't re-download
    else:
        _update(sessions, job.id, stage="ingest")
        if job.input_kind == "url":
            ws = ingest_source(
                lambda: ingest_url(job.input, rights, settings, creator_name=p.get("creator")), settings
            )
        else:
            ws = ingest_source(
                lambda: ingest_file(
                    Path(job.input),
                    rights,
                    settings,
                    creator_name=p.get("creator"),
                    original_url=p.get("original_url"),
                    title=job.label,
                ),
                settings,
            )
        src = ws.load_source()
        _update(sessions, job.id, source_id=ws.id, label=src.title or job.label)

    hopts = HighlightOptions.from_settings(
        settings,
        count=p.get("count"),
        min_s=p.get("min_s"),
        max_s=p.get("max_s"),
        scorer=p.get("scorer"),
        niche=p.get("niche"),
    )
    ropts = RenderOptions.from_settings(
        settings,
        preset=p.get("preset"),
        hook_overlay=p.get("hook_overlay"),
        layout=p.get("layout"),
        tighten=p.get("tighten"),
        gameplay_id=p.get("gameplay_id"),
    )
    try:
        res = process_source(
            ws, settings, hopts=hopts, ropts=ropts, on_stage=lambda s: _update(sessions, job.id, stage=s)
        )
    finally:
        sync_clips(sessions, ws)
    if res.render_failures:
        _update(sessions, job.id, error=f"{len(res.render_failures)} clip(s) failed to render")


def _clip_job_context(job: Job, settings: Settings):
    ws = SourceWorkspace(settings.sources_dir, job.source_id)
    src = ws.load_source()
    tr = read_model(ws.transcript_json, Transcript)
    rec = read_model(ws.clip_dir(job.clip_id) / "clip.json", ClipRecord)
    if src is None or tr is None or rec is None:
        raise ClipForgeError("clip is missing its source, transcript or record")
    hl = read_model(ws.highlights_json, HighlightResult)
    cand = next((c for c in (hl.selected if hl else []) if c.id == job.clip_id), rec.candidate)
    return ws, src, tr, rec, cand


def _last_options(settings: Settings, rec: ClipRecord):
    """The options this clip was last rendered with (so a re-render changes only what was edited)."""
    from .pipeline.render import RenderOptions

    fp = rec.render.get("fingerprint", {})
    base = RenderOptions.from_settings(
        settings, preset=rec.render.get("preset"), hook_overlay=fp.get("hook") is not None
    )
    return RenderOptions.from_dict(fp.get("opts"), base)


def _refresh_post_text(ws: SourceWorkspace, settings: Settings, rec: ClipRecord, tr: Transcript) -> None:
    if not settings.post_metadata:
        return
    from .llm.local import best_scorer
    from .pipeline.metadata import generate_post_kit

    scorer = best_scorer(settings)
    try:
        generate_post_kit(ws, settings.llm_settings_for(scorer), rec, tr, use_llm=scorer != "heuristic")
    except Exception as e:  # post text is a convenience; never fail the render over it
        log.warning("post text for %s not refreshed: %s", rec.id, e)


def _run_rerender(job: Job, settings: Settings, sessions: sessionmaker[Session]) -> None:
    from .media import ffmpeg
    from .pipeline.render import render_clip

    ws, src, tr, rec, cand = _clip_job_context(job, settings)
    _update(sessions, job.id, stage="render")
    ropts = _last_options(settings, rec)
    new_rec, _ = render_clip(
        ws,
        settings,
        src,
        tr,
        read_model(ws.signals_json, Signals),
        cand,
        rec.rank,
        ropts,
        encoder=ffmpeg.pick_video_encoder(settings),
    )
    sync_clips(sessions, ws)
    _update(sessions, job.id, stage="metadata")
    _refresh_post_text(ws, settings, new_rec, tr)


def _run_variants(job: Job, settings: Settings, sessions: sessionmaker[Session]) -> None:
    from .media import ffmpeg
    from .pipeline.render import render_hook_variants

    ws, src, tr, rec, _cand = _clip_job_context(job, settings)
    _update(sessions, job.id, stage="render")
    render_hook_variants(
        ws, settings, src, tr, rec, _last_options(settings, rec), encoder=ffmpeg.pick_video_encoder(settings)
    )


RUNNERS = {"process": _run_process, "rerender": _run_rerender, "variants": _run_variants}


def run_job(
    job_id: str, settings: Settings | None = None, sessions: sessionmaker[Session] | None = None
) -> None:
    """Entry point for both the local worker and `rq worker` (which passes only the id)."""
    settings = settings or get_settings()
    sessions = sessions or make_sessions(settings)
    with sessions.begin() as db:
        job = db.get(Job, job_id)
        if job is None or job.status not in ("queued", "failed"):
            return
        job.status, job.error, job.stage = "running", None, None
        job.attempts += 1
        job.started_at, job.finished_at = utcnow(), None
    try:
        RUNNERS.get(job.kind, _run_rerender)(job, settings, sessions)
    except Exception as e:
        log.exception("job %s failed", job_id)
        _update(
            sessions, job_id, status="failed", error=f"{type(e).__name__}: {e}"[:4000], finished_at=utcnow()
        )
        return
    _update(sessions, job_id, status="done", stage=None, finished_at=utcnow())


class LocalQueue:
    name = "local"

    def __init__(self, settings: Settings, sessions: sessionmaker[Session]):
        self.settings, self.sessions = settings, sessions
        self._q: queue.Queue[str | None] = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        # a restart killed whatever was running; queued jobs are still wanted
        with self.sessions.begin() as db:
            for job in db.scalars(select(Job).where(Job.status == "running")):
                job.status, job.error = "failed", "interrupted by a restart; press Retry"
            pending = list(db.scalars(select(Job.id).where(Job.status == "queued").order_by(Job.created_at)))
        for job_id in pending:
            self._q.put(job_id)
        self._thread = threading.Thread(target=self._work, name="clipforge-worker", daemon=True)
        self._thread.start()

    def _work(self) -> None:
        while (job_id := self._q.get()) is not None:
            try:
                run_job(job_id, self.settings, self.sessions)
            except Exception:
                log.exception("worker error on job %s", job_id)

    def enqueue(self, job_id: str) -> None:
        self._q.put(job_id)

    def stop(self) -> None:
        self._q.put(None)


class RQQueue:
    name = "rq"

    def __init__(self, settings: Settings, connection=None, **queue_kwargs):
        from redis import Redis
        from rq import Queue

        self._queue = Queue(
            "clipforge", connection=connection or Redis.from_url(settings.redis_url), **queue_kwargs
        )

    def start(self) -> None:
        pass

    def enqueue(self, job_id: str) -> None:
        self._queue.enqueue(run_job, job_id, job_timeout="6h")

    def stop(self) -> None:
        pass


def new_job_id() -> str:
    return uuid.uuid4().hex
