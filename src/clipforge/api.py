"""Dashboard API.

No logins yet (roles arrive in M4), so the server binds to 127.0.0.1 only. Two guards keep
other web pages in your browser from driving it: a Host allow-list (DNS rebinding) and a
required X-ClipForge header on every write (cross-site form posts can't set it).
"""

from __future__ import annotations

import contextlib
import re
import shutil
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .autopilot import is_joined, load_state
from .campaigns import (
    CampaignBrief,
    blocking,
    brief_for_source,
    check_clip,
    load_brief,
    norm_mention,
    norm_tag,
    posting_platforms,
    save_brief,
)
from .captions import PRESETS
from .coach import originality
from .config import PROJECT_ROOT, Settings, get_settings
from .db import Clip, Job, Post, VaultItem, make_sessions
from .edits import apply_to_candidate, load_edits, save_edits
from .errors import ClipForgeError, RightsGateError
from .hashtags import load_pools, save_pools
from .jobs import LocalQueue, RQQueue, new_job_id
from .ledger import fetch_views, measured_view_factor, platform_of, post_json, summary
from .media import ffmpeg
from .models import ClipRecord, RightsBasis, Transcript, utcnow
from .niches import NICHES
from .pipeline.metadata import apply_brief, edit_kit, generate_post_kit, load_kit
from .pipeline.render import LAYOUTS, list_variants
from .rights import parse_rights
from .telemetry import RunState
from .vault.client import VaultAuthError, VaultClient, VaultError, VaultUnreachable, normalize_url
from .vault.sync import VaultSync, clip_state, forget_connection, load_connection, overview, save_connection
from .workspace import SourceWorkspace, read_model

_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi"}
CLIP_FILES = {
    "video": ("clip.mp4", "video/mp4"),
    "srt": ("clip.srt", "text/plain"),
    "cover": ("cover.jpg", "image/jpeg"),
}


class JobSettings(BaseModel):
    rights: str = ""
    proof: str | None = None
    note: str | None = None
    creator: str | None = None
    count: int = Field(10, ge=1, le=50)
    min_s: float = Field(20, ge=5, le=600)
    max_s: float = Field(60, ge=10, le=600)
    preset: str = "bold-pop"
    hook_overlay: bool = True
    scorer: Literal["llm", "local", "heuristic"] = "llm"
    layout: str = "auto"
    tighten: bool = True
    gameplay_id: str | None = None
    niche: str = "auto"


class UrlSubmission(JobSettings):
    urls: list[str] = Field(min_length=1, max_length=50)


class Review(BaseModel):
    status: Literal["pending_review", "approved", "rejected"]
    force: bool = False  # approve even though a campaign check fails (the reviewer knows better)


class EditRequest(BaseModel):
    nudge_start: float = Field(0, ge=-5, le=5)
    nudge_end: float = Field(0, ge=-5, le=5)
    hook_line: str | None = Field(None, max_length=120)
    preset: str | None = None
    layout: str | None = None
    tighten: bool | None = None
    words: dict[int, str] = Field(default_factory=dict)


class PostTextEdit(BaseModel):
    posts: dict[str, dict] = Field(default_factory=dict)  # platform -> {caption?, title?, hashtags?}


class CampaignEdit(BaseModel):
    title: str | None = Field(None, max_length=200)
    url: str | None = Field(None, max_length=2048)
    required_hashtags: list[str] = Field(default_factory=list, max_length=30)
    disclosure_hashtags: list[str] = Field(default_factory=list, max_length=10)
    required_mentions: list[str] = Field(default_factory=list, max_length=10)
    min_length_s: float | None = Field(None, ge=1, le=600)
    max_length_s: float | None = Field(None, ge=1, le=600)
    focus: str = Field("", max_length=2000)


class HashtagLists(BaseModel):
    pools: dict[str, list[str]]
    note: str = ""


class NewPost(BaseModel):
    url: str = Field(max_length=2048)
    platform: str | None = None
    account: str = Field("", max_length=128)
    variant: str = Field("", max_length=32)
    posted_at: datetime | None = None
    views: int | None = Field(None, ge=0)
    payout_usd: float | None = Field(None, ge=0)
    note: str = Field("", max_length=1000)
    caption_variant: Literal["", "alt"] = ""
    likes: int | None = Field(None, ge=0)
    comments: int | None = Field(None, ge=0)
    shares: int | None = Field(None, ge=0)
    saves: int | None = Field(None, ge=0)
    avg_watch_s: float | None = Field(None, ge=0, le=3600)
    completion_pct: float | None = Field(None, ge=0, le=100)


class PostUpdate(BaseModel):
    views: int | None = Field(None, ge=0)
    payout_usd: float | None = Field(None, ge=0)
    account: str | None = Field(None, max_length=128)
    note: str | None = Field(None, max_length=1000)
    posted_at: datetime | None = None
    caption_variant: Literal["", "alt"] | None = None
    likes: int | None = Field(None, ge=0)
    comments: int | None = Field(None, ge=0)
    shares: int | None = Field(None, ge=0)
    saves: int | None = Field(None, ge=0)
    avg_watch_s: float | None = Field(None, ge=0, le=3600)
    completion_pct: float | None = Field(None, ge=0, le=100)


class AutoRun(BaseModel):
    videos: int | None = Field(None, ge=1, le=10)
    refresh: bool = False


class CampaignRef(BaseModel):
    campaign_url: str = Field(max_length=2048)
    link: str | None = Field(None, max_length=2048)
    value: bool = True


class VaultConnect(BaseModel):
    url: str = Field(min_length=3, max_length=300)
    key: str = Field(min_length=8, max_length=256)


def create_app(settings: Settings | None = None, queue=None) -> FastAPI:
    settings = settings or get_settings()
    sessions = make_sessions(settings)
    jobq = queue or (RQQueue(settings) if settings.redis_url else LocalQueue(settings, sessions))
    vault = VaultSync(settings, sessions)  # uploads finished clips to the shared vault, if connected

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # clips made from the command line (`clipforge run/process`) show up in Review too
        from .jobs import sync_clips

        if settings.sources_dir.exists():
            for d in sorted(settings.sources_dir.iterdir()):
                if d.is_dir() and _ID.match(d.name):
                    # one broken workspace must not stop the server
                    with contextlib.suppress(Exception):
                        sync_clips(sessions, SourceWorkspace(settings.sources_dir, d.name))
        jobq.start()
        vault.start()
        yield
        vault.stop()
        jobq.stop()

    app = FastAPI(title="ClipForge", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])

    @app.middleware("http")
    async def require_header_on_writes(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-clipforge") != "1":
            return JSONResponse({"detail": "missing X-ClipForge header"}, status_code=403)
        return await call_next(request)

    # ---------------------------------------------------------------- helpers

    def check_settings(s: JobSettings) -> None:
        try:
            parse_rights(s.rights, s.proof, s.note)
        except RightsGateError as e:
            raise HTTPException(422, str(e)) from e
        if s.preset not in PRESETS:
            raise HTTPException(422, f"unknown caption preset {s.preset!r}")
        if s.min_s >= s.max_s or s.max_s > 200:
            raise HTTPException(422, "clip length must satisfy min < max <= 200 seconds")
        if s.scorer == "llm" and settings.llm_api_key is None:
            raise HTTPException(
                422,
                "No LLM API key. Add OPENAI_API_KEY=sk-... to .env, or choose the local or offline picker.",
            )
        if s.scorer == "llm" and (hint := settings.llm_key_hint()):
            raise HTTPException(
                422, f"The cloud API key looks wrong: {hint} Choose the local picker instead."
            )
        if s.scorer == "local":
            from .llm.local import local_llm_status

            st = local_llm_status(settings)
            if not st.ready:
                raise HTTPException(422, st.detail)
        if s.niche != "auto" and s.niche not in NICHES:
            raise HTTPException(422, f"unknown niche {s.niche!r}")
        if s.layout not in LAYOUTS:
            raise HTTPException(422, f"unknown layout {s.layout!r}")
        if s.layout == "stacked":
            from .gameplay import get_gameplay, list_gameplay

            if s.gameplay_id and get_gameplay(settings, s.gameplay_id) is None:
                raise HTTPException(422, "that gameplay video isn't in the library")
            if not list_gameplay(settings):
                raise HTTPException(
                    422, "The stacked layout needs a gameplay video: add one under Gameplay first."
                )

    def add_job(**fields) -> Job:
        job = Job(id=new_job_id(), **fields)
        with sessions.begin() as db:
            db.add(job)
        jobq.enqueue(job.id)
        return job

    def workspace(source_id: str) -> SourceWorkspace:
        if not _ID.match(source_id):
            raise HTTPException(404, "unknown source")
        return SourceWorkspace(settings.sources_dir, source_id)

    def clip_context(source_id: str, clip_id: str) -> tuple[SourceWorkspace, ClipRecord]:
        ws = workspace(source_id)
        rec = read_model(ws.clip_dir(clip_id) / "clip.json", ClipRecord) if _ID.match(clip_id) else None
        if rec is None:
            raise HTTPException(404, "unknown clip")
        return ws, rec

    def job_json(j: Job) -> dict:
        return {
            "id": j.id, "kind": j.kind, "status": j.status, "stage": j.stage, "label": j.label,
            "source_id": j.source_id, "clip_id": j.clip_id, "error": j.error, "created_at": j.created_at,
        }  # fmt: skip

    def clip_checks(ws: SourceWorkspace, rec: ClipRecord, brief: CampaignBrief | None = None, kit=None):
        brief = brief if brief is not None else brief_for_source(settings, ws)
        kit = kit if kit is not None else load_kit(ws, rec.id)
        platforms = list(kit.posts) if kit else posting_platforms(brief, settings.post_platforms)
        return check_clip(
            brief=brief,
            duration_s=float(rec.render.get("duration_s") or rec.candidate.duration),
            has_video=(ws.clip_dir(rec.id) / "clip.mp4").exists(),
            kit=kit,
            platforms=platforms,
        )

    def clip_json(
        row: Clip, ws: SourceWorkspace, rec: ClipRecord, source_title: str, brief: CampaignBrief | None = None,
        posts: list[Post] | None = None, vault_state: dict | None = None,
    ) -> dict:  # fmt: skip
        c = rec.candidate
        kit = load_kit(ws, rec.id)
        checks = clip_checks(ws, rec, brief, kit)
        posts = posts or []
        return {
            "source_id": row.source_id, "clip_id": row.clip_id, "status": row.status, "version": row.version,
            "rank": row.rank, "score": row.score, "title": c.title, "hook_line": c.hook_line, "reason": c.reason,
            "scorer": c.scorer, "breakdown": c.score_breakdown.model_dump(), "llm_score": c.overall_score,
            "signal_score": c.signal_score, "start": c.start, "end": c.end, "duration": round(c.duration, 1),
            "preset": rec.render.get("preset"), "credit": rec.credit.line, "source_title": source_title,
            "has_video": (ws.clip_dir(row.clip_id) / "clip.mp4").exists(),
            "hook_variants": c.hook_variants, "layout": rec.render.get("layout", "center"),
            "requested_layout": rec.render.get("requested_layout", rec.render.get("layout", "center")),
            "tightened_s": rec.render.get("removed_s", 0),
            "tighten": rec.render.get("fingerprint", {}).get("opts", {}).get("tighten", False), "render_notes": rec.render.get("notes", []),
            "output_duration": rec.render.get("duration_s"), "has_post_text": kit is not None,
            "campaign": {"title": brief.title, "url": brief.url, "joined": is_joined(load_state(settings), brief.url)}
            if brief else None,
            "blocking": [x.message for x in blocking(checks)],
            "variants": list_variants(ws, rec.id),
            "posts": {"count": len(posts), "views": sum(p.views or 0 for p in posts),
                      "payout_usd": round(sum(p.payout_usd or 0 for p in posts), 2)},
            "quality": c.quality, "keywords": c.keywords, "niche": ws.niche(),
            "zooms": rec.render.get("zooms", 0), "originality": originality(rec, kit)["score"],
            "platforms_posted": sorted({p.platform for p in posts}),
            "vault": vault_state,
        }  # fmt: skip

    # ---------------------------------------------------------------- routes

    @app.get("/api/config")
    def config():
        from dataclasses import asdict

        from .gameplay import list_gameplay
        from .llm.local import best_scorer, cloud_llm_ok, local_llm_status
        from .niches import public as niche_public

        has_ffmpeg = ffmpeg.ffmpeg_available(settings)
        problems = []
        if not has_ffmpeg:
            problems.append(
                "ffmpeg is not installed, so videos can't be processed yet. Install Homebrew (brew.sh), "
                "then run: brew install ffmpeg"
            )
        if not settings.face_model_path.exists():
            problems.append("Face tracking is off until you run `make face-model` (a 230 KB OpenCV model).")
        local = local_llm_status(settings)
        picker = best_scorer(settings, local)
        hint = settings.llm_key_hint()
        if picker == "heuristic":
            problems.append(
                "No AI clip picker is available: add OPENAI_API_KEY=sk-... to .env, or open "
                f"Ollama and run `ollama pull {settings.local_llm_model}`. Until then clips are picked "
                "from audio signals only."
            )
        elif hint and picker == "local":
            problems.append(
                f"The cloud API key looks wrong ({hint}). Using the free model on this Mac instead."
            )
        return {
            "presets": list(PRESETS),
            "rights": [b.value for b in RightsBasis],
            "has_llm_key": cloud_llm_ok(settings),
            "picker_default": picker,
            "niches": [niche_public(n) for n in NICHES.values()],
            "queue": jobq.name,
            "problems": problems,
            "layouts": list(LAYOUTS),
            "gameplay": [
                {"id": g.id, "title": g.title, "duration_s": g.duration_s} for g in list_gameplay(settings)
            ],
            "post_platforms": settings.post_platforms,
            "local_llm": asdict(local),
            "defaults": {
                "count": settings.clip_count,
                "min_s": settings.clip_min_s,
                "max_s": settings.clip_max_s,
            },
        }

    @app.post("/api/sources", status_code=201)
    def submit_urls(body: UrlSubmission):
        check_settings(body)
        urls = [u.strip() for u in body.urls if u.strip()]
        bad = [u for u in urls if urlparse(u).scheme not in ("http", "https") or not urlparse(u).netloc]
        if bad or not urls:
            raise HTTPException(422, f"not a web URL: {bad[0] if bad else '(empty)'}")
        params = body.model_dump(exclude={"urls"})
        return [
            job_json(add_job(kind="process", input_kind="url", input=u, label=u[:500], params=params))
            for u in urls
        ]

    @app.post("/api/sources/upload", status_code=201)
    def submit_file(file: UploadFile = File(...), options: str = Form(...), original_url: str = Form("")):
        try:
            body = JobSettings.model_validate_json(options)
        except ValueError as e:
            raise HTTPException(422, f"invalid options: {e}") from e
        check_settings(body)
        name = Path(file.filename or "upload.mp4").name
        ext = Path(name).suffix.lower()
        if ext not in VIDEO_EXT:
            raise HTTPException(422, f"unsupported file type {ext or '(none)'}")
        if file.size and file.size > settings.max_upload_mb * 1024 * 1024:
            raise HTTPException(413, f"file is larger than {settings.max_upload_mb} MB")
        updir = settings.data_dir / "uploads"
        updir.mkdir(parents=True, exist_ok=True)
        dest = updir / f"{new_job_id()}{ext}"
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out, 8 * 1024 * 1024)
        params = {**body.model_dump(), "original_url": original_url or None}
        return job_json(
            add_job(kind="process", input_kind="file", input=str(dest), label=Path(name).stem, params=params)
        )

    @app.get("/api/jobs")
    def jobs():
        with sessions() as db:
            rows = db.scalars(select(Job).order_by(Job.created_at.desc()).limit(50)).all()
        out = []
        for j in rows:
            item = job_json(j)
            if j.source_id:
                st = read_model(workspace(j.source_id).run_json, RunState)
                if st:
                    item["economics"] = st.economics()
            out.append(item)
        return out

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: str):
        with sessions.begin() as db:
            job = db.get(Job, job_id)
            if job is None:
                raise HTTPException(404, "unknown job")
            if job.status != "failed":
                raise HTTPException(409, "only failed jobs can be retried")
            from .llm.local import best_scorer, cloud_llm_ok

            if (job.params or {}).get("scorer") == "llm" and not cloud_llm_ok(settings):
                # it failed on the cloud key: retry with the picker that works now
                job.params = {**job.params, "scorer": best_scorer(settings)}
            job.status, job.error = "queued", None
        jobq.enqueue(job_id)
        return job_json(job)

    @app.get("/api/clips")
    def clips():
        conn = load_connection(settings)
        with sessions() as db:
            rows = db.scalars(select(Clip).order_by(Clip.score.desc(), Clip.created_at.desc())).all()
            all_posts = db.scalars(select(Post)).all()
            vault_items = (
                {
                    i.local_id: i
                    for i in db.scalars(
                        select(VaultItem).where(VaultItem.vault == conn.url, VaultItem.kind == "clip")
                    )
                }
                if conn
                else {}
            )
        uploading = (vault.status.get("current") or {}).get("key")

        def vault_state(row: Clip) -> dict | None:
            if conn is None:
                return None
            item = vault_items.get(f"{row.source_id}/{row.clip_id}")
            return {
                "state": clip_state(row, item, settings, uploading),
                "error": item.error if item else None,
            }

        by_clip: dict[tuple[str, str], list[Post]] = {}
        for p in all_posts:
            by_clip.setdefault((p.source_id, p.clip_id), []).append(p)
        out, titles, briefs = [], {}, {}
        for row in rows:
            ws = workspace(row.source_id)
            rec = read_model(ws.clip_dir(row.clip_id) / "clip.json", ClipRecord)
            if rec is None:
                continue  # deleted from disk
            if row.source_id not in titles:
                src = ws.load_source()
                titles[row.source_id] = src.title if src else row.source_id
                briefs[row.source_id] = brief_for_source(settings, ws, src) if src else None
            out.append(
                clip_json(
                    row, ws, rec, titles[row.source_id], briefs[row.source_id],
                    by_clip.get((row.source_id, row.clip_id)), vault_state(row),
                )
            )  # fmt: skip
        return out

    @app.get("/api/clips/{source_id}/{clip_id}/words")
    def clip_words_list(source_id: str, clip_id: str):
        ws, rec = clip_context(source_id, clip_id)
        tr = read_model(ws.transcript_json, Transcript)
        edits = load_edits(ws, clip_id)
        c = apply_to_candidate(rec.candidate, edits)
        return [
            {"i": i, "text": edits.words.get(i, w.text)}
            for i, w in enumerate(tr.words if tr else [])
            if w.end > c.start and w.start < c.end
        ]

    @app.post("/api/clips/{source_id}/{clip_id}/review")
    def review(source_id: str, clip_id: str, body: Review):
        ws, rec = clip_context(source_id, clip_id)
        if body.status == "approved" and not (ws.clip_dir(clip_id) / "clip.mp4").exists():
            raise HTTPException(409, "this clip has no rendered video to approve")
        if body.status == "approved" and not body.force:
            stops = blocking(clip_checks(ws, rec))
            if stops:
                raise HTTPException(409, "Can't approve yet: " + "; ".join(c.message for c in stops))
        with sessions.begin() as db:
            row = db.get(Clip, (source_id, clip_id))
            if row is None:
                raise HTTPException(404, "unknown clip")
            if body.status == "approved" and busy(db, source_id, clip_id):
                raise HTTPException(409, "this clip is re-rendering; review it when that finishes")
            row.status = body.status
            row.reviewed_at = None if body.status == "pending_review" else utcnow()
        vault.nudge()
        return {"status": body.status}

    def busy(db, source_id: str, clip_id: str) -> bool:
        q = select(Job.id).where(
            Job.source_id == source_id, Job.clip_id == clip_id, Job.status.in_(["queued", "running"])
        )
        return db.scalars(q).first() is not None

    @app.post("/api/clips/{source_id}/{clip_id}/edit", status_code=202)
    def edit(source_id: str, clip_id: str, body: EditRequest):
        ws, rec = clip_context(source_id, clip_id)
        src = ws.load_source()
        if body.preset and body.preset not in PRESETS:
            raise HTTPException(422, "unknown caption preset")
        edits = load_edits(ws, clip_id)
        current = apply_to_candidate(rec.candidate, edits)
        start = round(max(0.0, current.start + body.nudge_start), 3)
        end = round(min(src.duration_s or 1e9, current.end + body.nudge_end), 3)
        if not 3 <= end - start <= 200:
            raise HTTPException(422, "the clip would be shorter than 3s or longer than 200s")
        edits.start, edits.end = start, end
        if body.hook_line is not None:
            edits.hook_line = body.hook_line.strip()
        if body.preset:
            edits.preset = body.preset
        if body.layout:
            if body.layout not in LAYOUTS:
                raise HTTPException(422, "unknown layout")
            if body.layout == "stacked":
                from .gameplay import list_gameplay

                if not list_gameplay(settings):
                    raise HTTPException(
                        422, "The stacked layout needs a gameplay video: add one under Gameplay first."
                    )
            edits.layout = body.layout
        if body.tighten is not None:
            edits.tighten = body.tighten
        tr = read_model(ws.transcript_json, Transcript)
        for i, text in body.words.items():
            if tr and 0 <= i < len(tr.words):
                if text.strip() == tr.words[i].text:
                    edits.words.pop(i, None)
                else:
                    edits.words[i] = text.strip()[:80]
        with sessions.begin() as db:
            if busy(db, source_id, clip_id):
                raise HTTPException(409, "this clip is already re-rendering")
            row = db.get(Clip, (source_id, clip_id))
            if row:
                row.status, row.reviewed_at = "pending_review", None  # an edited clip needs a fresh look
        save_edits(ws, clip_id, edits)
        return job_json(
            add_job(
                kind="rerender",
                source_id=source_id,
                clip_id=clip_id,
                label=f"re-render: {rec.candidate.title}"[:500],
                params={},
            )
        )

    # ---------------------------------------------------------------- post text + campaign rules

    @app.get("/api/clips/{source_id}/{clip_id}/post")
    def post_text(source_id: str, clip_id: str):
        ws, rec = clip_context(source_id, clip_id)
        brief = brief_for_source(settings, ws)
        kit = load_kit(ws, clip_id)
        return {
            "kit": kit.model_dump(mode="json") if kit else None,
            "checks": [c.model_dump() for c in clip_checks(ws, rec, brief, kit)],
            "campaign": brief.model_dump(mode="json") if brief else None,
        }

    @app.post("/api/clips/{source_id}/{clip_id}/post/regenerate")
    def regenerate_post_text(source_id: str, clip_id: str):
        ws, rec = clip_context(source_id, clip_id)
        tr = read_model(ws.transcript_json, Transcript)
        if tr is None:
            raise HTTPException(409, "this clip's source has no transcript")
        from .llm.local import best_scorer

        scorer = best_scorer(settings)
        kit, _ = generate_post_kit(
            ws, settings.llm_settings_for(scorer), rec, tr, use_llm=scorer != "heuristic", force=True
        )
        return post_text(source_id, clip_id)

    @app.put("/api/clips/{source_id}/{clip_id}/post")
    def save_post_text(source_id: str, clip_id: str, body: PostTextEdit):
        ws, _ = clip_context(source_id, clip_id)
        try:
            edit_kit(ws, clip_id, body.posts)
        except FileNotFoundError as e:
            raise HTTPException(409, str(e)) from e
        vault.nudge()
        return post_text(source_id, clip_id)

    @app.get("/api/sources/{source_id}/campaign")
    def get_campaign(source_id: str):
        ws = workspace(source_id)
        if not ws.exists():
            raise HTTPException(404, "unknown source")
        brief = brief_for_source(settings, ws)
        return {"campaign": brief.model_dump(mode="json") if brief else None}

    @app.put("/api/sources/{source_id}/campaign")
    def put_campaign(source_id: str, body: CampaignEdit):
        ws = workspace(source_id)
        src = ws.load_source()
        if src is None:
            raise HTTPException(404, "unknown source")
        brief = load_brief(ws) or brief_for_source(settings, ws, src)
        if brief is None:
            brief = CampaignBrief(origin="manual", url=src.rights.proof_url, title=body.title or "Campaign")
        lo, hi = body.min_length_s, body.max_length_s
        if lo and hi and lo >= hi:
            raise HTTPException(422, "minimum length must be below the maximum")
        update = {
            "required_hashtags": [t for t in (norm_tag(x) for x in body.required_hashtags) if len(t) > 1],
            "disclosure_hashtags": [t for t in (norm_tag(x) for x in body.disclosure_hashtags) if len(t) > 1],
            "required_mentions": [m for m in (norm_mention(x) for x in body.required_mentions) if len(m) > 1],
            "min_length_s": lo,
            "max_length_s": hi,
            "focus": body.focus.strip(),
            "saved_at": utcnow(),
        }
        if body.title:
            update["title"] = body.title.strip()
        if body.url:
            update["url"] = body.url.strip()
        brief = brief.model_copy(update=update)
        save_brief(ws, brief)
        for cdir in ws.clips_dir.glob("*") if ws.clips_dir.exists() else []:
            apply_brief(ws, cdir.name, brief)
        return {"campaign": brief.model_dump(mode="json")}

    @app.get("/api/hashtags")
    def get_hashtags():
        hp = load_pools(settings)
        return hp.model_dump(mode="json") | {"starter": hp.updated_at is None}

    @app.put("/api/hashtags")
    def put_hashtags(body: HashtagLists):
        hp = save_pools(settings, body.pools, body.note)
        return hp.model_dump(mode="json") | {"starter": False}

    # ---------------------------------------------------------------- hook variants

    @app.post("/api/clips/{source_id}/{clip_id}/variants", status_code=202)
    def make_variants(source_id: str, clip_id: str):
        ws, rec = clip_context(source_id, clip_id)
        c = apply_to_candidate(rec.candidate, load_edits(ws, clip_id))
        if not [h for h in c.hook_variants if h.strip() != c.hook_line.strip()]:
            raise HTTPException(409, "this clip has no alternative hooks")
        with sessions.begin() as db:
            if busy(db, source_id, clip_id):
                raise HTTPException(409, "this clip is already rendering")
        return job_json(
            add_job(
                kind="variants", source_id=source_id, clip_id=clip_id,
                label=f"hook versions: {rec.candidate.title}"[:500], params={},
            )
        )  # fmt: skip

    @app.get("/api/clips/{source_id}/{clip_id}/variants/{n}")
    def variant_file(source_id: str, clip_id: str, n: int, download: bool = False):
        ws, rec = clip_context(source_id, clip_id)
        v = next((v for v in list_variants(ws, clip_id) if v["n"] == n), None)
        if v is None:
            raise HTTPException(404, "no such version")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", rec.candidate.title).strip("-")[:60] or clip_id
        path = ws.clip_dir(clip_id) / "variants" / v["file"]
        return FileResponse(
            path, media_type="video/mp4", filename=f"{slug}-hook{n}.mp4" if download else None
        )

    # ---------------------------------------------------------------- posts + earnings

    @app.get("/api/clips/{source_id}/{clip_id}/posts")
    def clip_posts(source_id: str, clip_id: str):
        clip_context(source_id, clip_id)
        with sessions() as db:
            rows = db.scalars(
                select(Post)
                .where(Post.source_id == source_id, Post.clip_id == clip_id)
                .order_by(Post.posted_at)
            ).all()
        return [post_json(p) for p in rows]

    @app.post("/api/clips/{source_id}/{clip_id}/posts", status_code=201)
    def add_post(source_id: str, clip_id: str, body: NewPost):
        ws, _ = clip_context(source_id, clip_id)
        u = urlparse(body.url.strip())
        if u.scheme not in ("http", "https") or not u.netloc:
            raise HTTPException(422, "the post link must be a web URL")
        brief = brief_for_source(settings, ws)
        platform = (body.platform or platform_of(body.url)).lower()[:16]
        kit = load_kit(ws, clip_id)
        kp = kit.posts.get(platform) if kit else None
        post = Post(
            id=new_job_id(), source_id=source_id, clip_id=clip_id, url=body.url.strip(),
            platform=platform, account=body.account.strip(),
            variant=body.variant, campaign_url=brief.url if brief else None,
            posted_at=body.posted_at or utcnow(), views=body.views, payout_usd=body.payout_usd, note=body.note,
            views_checked_at=utcnow() if body.views is not None else None,
            caption_variant=body.caption_variant, hashtags=list(kp.hashtags) if kp else None,
            likes=body.likes, comments=body.comments, shares=body.shares, saves=body.saves,
            avg_watch_s=body.avg_watch_s, completion_pct=body.completion_pct,
        )  # fmt: skip
        with sessions.begin() as db:
            db.add(post)
        vault.nudge()
        return post_json(post)

    @app.patch("/api/posts/{post_id}")
    def update_post(post_id: str, body: PostUpdate):
        with sessions.begin() as db:
            post = db.get(Post, post_id)
            if post is None:
                raise HTTPException(404, "unknown post")
            for k, v in body.model_dump(exclude_unset=True).items():
                setattr(post, k, v)
            if "views" in body.model_fields_set:
                post.views_checked_at = utcnow()
            out = post_json(post)
        vault.nudge()
        return out

    @app.delete("/api/posts/{post_id}")
    def delete_post(post_id: str):
        with sessions.begin() as db:
            post = db.get(Post, post_id)
            if post is None:
                raise HTTPException(404, "unknown post")
            db.delete(post)
        vault.nudge()
        return {"deleted": post_id}

    @app.post("/api/posts/{post_id}/refresh")
    def refresh_views(post_id: str):
        with sessions() as db:
            post = db.get(Post, post_id)
            if post is None:
                raise HTTPException(404, "unknown post")
            url = post.url
        try:
            views = fetch_views(url)
        except ClipForgeError as e:
            raise HTTPException(502, str(e)) from e
        with sessions.begin() as db:
            post = db.get(Post, post_id)
            post.views, post.views_checked_at = views, utcnow()
            return post_json(post)

    @app.get("/api/earnings")
    def earnings():
        from .scout.run import load_latest

        with sessions() as db:
            rows = list(db.scalars(select(Post).order_by(Post.posted_at.desc())))
        report = load_latest(settings)
        titles = (
            {s.campaign.url: s.campaign.title for s in (report.ranked + report.unproven)} if report else {}
        )
        clip_titles: dict[tuple[str, str], str] = {}
        for p in rows:
            key = (p.source_id, p.clip_id)
            if key not in clip_titles:
                rec = read_model(workspace(p.source_id).clip_dir(p.clip_id) / "clip.json", ClipRecord)
                clip_titles[key] = rec.candidate.title if rec else p.clip_id
        out = summary(rows)
        for b in out["by_campaign"]:
            b["title"] = titles.get(b["campaign_url"] or "")
        return {
            **out,
            "posts": [
                post_json(p) | {"clip_title": clip_titles[(p.source_id, p.clip_id)]} for p in rows[:300]
            ],
            "view_factor": {
                "measured": measured_view_factor(settings, rows),
                "setting": settings.scout_view_factor,
                "auto": settings.scout_view_factor_auto,
                "used_by_last_scout": report.view_factor if report else None,
                "source_of_last_scout": report.view_factor_source if report else None,
            },
        }

    # ---------------------------------------------------------------- posting coach

    def coach_inputs(s: Settings):
        from . import coach

        with sessions() as db:
            rows = db.scalars(select(Clip)).all()
            posts = list(db.scalars(select(Post)))
        recs: dict[tuple[str, str], tuple[Clip, ClipRecord]] = {}
        for row in rows:
            rec = read_model(workspace(row.source_id).clip_dir(row.clip_id) / "clip.json", ClipRecord)
            if rec is not None:
                recs[(row.source_id, row.clip_id)] = (row, rec)
        obs, base = coach.observations(s, posts, {k: v[1] for k, v in recs.items()})
        return recs, posts, obs, base

    def clip_item(
        ws: SourceWorkspace, rec: ClipRecord, view_factor: float, measured: dict, cache: dict
    ) -> dict:
        from . import coach
        from .ledger import campaign_median_views
        from .scout.run import find_campaign

        brief = brief_for_source(settings, ws)
        camp = None
        if brief and brief.url:
            if brief.url not in cache:
                try:
                    cache[brief.url] = find_campaign(settings, brief.url)
                except Exception:  # an old or corrupt scout report must not break the coach
                    cache[brief.url] = None
            camp = cache[brief.url]
        return {
            "key": (ws.id, rec.id), "rec": rec, "kit": load_kit(ws, rec.id),
            "platforms": coach.clip_platforms(brief, settings), "niche": ws.niche(), "campaign": camp,
            "median_views": campaign_median_views(camp) if camp else None, "view_factor": view_factor,
            "measured": measured, "variants": list_variants(ws, rec.id),
        }  # fmt: skip

    def with_tz(tz: str | None) -> Settings:
        """Settings for an audience time zone chosen on the dashboard (IANA name), if valid."""
        if not tz:
            return settings
        try:
            from zoneinfo import ZoneInfo

            ZoneInfo(tz)
        except Exception as e:
            raise HTTPException(422, f"unknown time zone {tz!r}") from e
        return settings.model_copy(update={"coach_timezone": tz})

    @app.get("/api/coach")
    def coach_overview(niche: str | None = None, tz: str | None = None):
        from collections import Counter

        from . import coach
        from .ledger import effective_view_factor

        settings = with_tz(tz)  # noqa: F841 - shadows the app settings for this request

        recs, posts, obs, base = coach_inputs(settings)
        learned = coach.learn_weights(settings, obs)
        vf, vf_src = effective_view_factor(settings, sessions)
        with_views = [p for p in posts if p.views is not None]
        measured = {pl: sum(1 for p in with_views if p.platform == pl) >= 3 for pl in coach.PLATFORMS}
        cache: dict = {}
        items = [
            clip_item(workspace(sid), rec, vf, measured, cache)
            for (sid, _cid), (row, rec) in recs.items()
            if row.status == "approved"
        ]
        plan = coach.build_plan(settings, items, posts, obs, base, beta=learned["score_beta"])
        niche_counts = Counter(n for n in (workspace(sid).niche() for sid in {k[0] for k in recs}) if n)
        heat_niche = (
            niche if niche in NICHES else (niche_counts.most_common(1)[0][0] if niche_counts else None)
        )
        heat = {}
        for pl in coach.PLATFORMS:
            m, n = coach.personal_matrix(pl, heat_niche, obs)
            heat[pl] = {"matrix": m, "posts": n, "confidence": coach.confidence_label(n)}
        tz = coach.local_tz(settings)
        pending = sum(1 for row, _ in recs.values() if row.status == "pending_review")
        return {
            "timezone": coach.tz_name(tz),
            "niche": heat_niche,
            "plan": plan,
            "heatmaps": heat,
            "insights": coach.insights(obs),
            "hashtags": coach.hashtag_stats(obs)[:30],
            "engagement": coach.engagement_summary(posts),
            "cadence": coach.cadence(posts),
            "learning": {
                "active": learned["active"], "posts": learned["n"], "needed": coach.MIN_POSTS_TO_LEARN_WEIGHTS,
                "weights": learned["weights"], "correlations": learned["correlations"],
            },
            "data": {
                "posts": len(posts), "with_views": len(with_views), "mature": len(obs),
                "approved": len(items), "pending_review": pending, "view_factor": vf, "view_factor_source": vf_src,
            },
            "sources": coach.STUDY_SOURCES,
        }  # fmt: skip

    @app.get("/api/clips/{source_id}/{clip_id}/coach")
    def clip_coach(source_id: str, clip_id: str, tz: str | None = None):
        from . import coach
        from .ledger import effective_view_factor
        from .niches import get_niche

        settings = with_tz(tz)  # noqa: F841 - shadows the app settings for this request

        ws, rec = clip_context(source_id, clip_id)
        _recs, posts, obs, base = coach_inputs(settings)
        learned = coach.learn_weights(settings, obs)
        vf, _src = effective_view_factor(settings, sessions)
        with_views = [p for p in posts if p.views is not None]
        measured = {pl: sum(1 for p in with_views if p.platform == pl) >= 3 for pl in coach.PLATFORMS}
        item = clip_item(ws, rec, vf, measured, {})
        tz = coach.local_tz(settings)
        niche = get_niche(item["niche"])
        posted_here = {p.platform for p in posts if p.source_id == source_id and p.clip_id == clip_id}
        platforms = []
        for pl in item["platforms"]:
            matrix, n = coach.personal_matrix(pl, item["niche"], obs)
            taken = [p.posted_at for p in posts if p.platform == pl]
            slots = coach.upcoming_slots(
                matrix, tz, per_day=settings.coach_posts_per_day, min_gap_h=settings.coach_min_gap_h,
                taken=[t if t.tzinfo else t.replace(tzinfo=coach.UTC) for t in taken],
            )[:3]  # fmt: skip
            for sl in slots:
                v = coach.predicted_views(
                    coach._base_for(item, pl, base),
                    rec.candidate.final_score,
                    sl["lift"],
                    learned["score_beta"],
                )
                sl["predicted_views"] = round(v)
                sl["payout"] = coach.expected_payout(item["campaign"], v)
            kp = item["kit"].posts.get(pl) if item["kit"] else None
            platforms.append(
                {
                    "platform": pl, "label": coach.PLATFORM_LABEL[pl], "posted": pl in posted_here,
                    "slots": slots, "confidence": coach.confidence_label(n),
                    "variant": coach._variant_for(pl, item["variants"]),
                    "hashtags": kp.hashtags if kp else [], "has_alt_caption": bool(kp and kp.alternatives),
                }
            )  # fmt: skip
        tag_stats = {t["tag"]: t for t in coach.hashtag_stats(obs)}
        cap = {s["level"]: s for s in coach._group_stats(obs, coach.GROUPS["caption"][1])}
        alt_better = (
            cap.get("alternative", {}).get("lift", 0) > cap.get("main", {}).get("lift", 0) * 1.1
            and cap.get("alternative", {}).get("n", 0) >= 3
        )
        dur = float(rec.render.get("duration_s") or rec.candidate.duration)
        lo, hi = niche.ideal_s
        tips = []
        if dur > hi + 5:
            tips.append(
                f"{dur:.0f} s is long for {niche.label}: the sweet spot is {lo}-{hi} s. Trim the end if the payoff lands earlier."
            )
        if dur < lo - 5:
            tips.append(
                f"{dur:.0f} s is short for {niche.label} ({lo}-{hi} s): check the payoff isn't cut off."
            )
        if not item["variants"] and len(rec.candidate.hook_variants) > 0:
            tips.append(
                "Render a version per hook and post them on different platforms: the coach learns which hook style wins."
            )
        if (rec.render.get("zooms") or 0) == 0 and rec.render.get("layout") in ("face", "center"):
            tips.append(
                "No punch-in zooms on this clip: re-render to add camera movement (it keeps talking heads from feeling static)."
            )
        if rec.candidate.score_breakdown.payoff and rec.candidate.score_breakdown.payoff < 6:
            tips.append("The payoff scored low: nudge the end so the clip stops right on the punchline.")
        return {
            "niche": {"id": niche.id, "label": niche.label, "ideal_s": list(niche.ideal_s)},
            "platforms": platforms,
            "caption_pick": "alt" if alt_better else "main",
            "caption_reason": (
                "Your alternative captions have been outperforming the main ones."
                if alt_better else "Post the main caption; use the alternative on a second account or platform to test."
            ),
            "hashtag_stats": {t: tag_stats[t.lower()] for kp in platforms for t in kp["hashtags"] if t.lower() in tag_stats},
            "originality": coach.originality(rec, item["kit"]),
            "tips": tips,
            "score": rec.candidate.final_score,
            "learning_active": learned["active"],
        }  # fmt: skip

    @app.get("/api/niches")
    def niche_list():
        from .niches import public

        return [public(n) for n in NICHES.values()]

    refresh_state: dict = {"running": False, "done": 0, "total": 0, "errors": 0}

    @app.post("/api/posts/refresh-all", status_code=202)
    def refresh_all_views():
        """Re-read view counts for public TikTok/YouTube posts from the last 30 days, one at a time."""
        import time
        from datetime import timedelta

        if refresh_state["running"]:
            raise HTTPException(409, "already refreshing")
        cutoff = utcnow() - timedelta(days=30)
        with sessions() as db:
            ids = [
                (p.id, p.url)
                for p in db.scalars(select(Post))
                if p.platform in ("tiktok", "youtube")
                and (p.posted_at if p.posted_at.tzinfo else p.posted_at.replace(tzinfo=cutoff.tzinfo))
                >= cutoff
            ]
        refresh_state.update(running=True, done=0, total=len(ids), errors=0)

        def work():
            try:
                for pid, url in ids:
                    try:
                        views = fetch_views(url)
                        with sessions.begin() as db:
                            post = db.get(Post, pid)
                            if post is not None:
                                post.views, post.views_checked_at = views, utcnow()
                    except Exception:  # noqa: BLE001 - one unreadable post shouldn't stop the rest
                        refresh_state["errors"] += 1
                    refresh_state["done"] += 1
                    time.sleep(1.5)  # be polite to the platforms
            finally:
                refresh_state["running"] = False

        threading.Thread(target=work, name="views-refresh", daemon=True).start()
        return dict(refresh_state)

    @app.get("/api/posts/refresh-all")
    def refresh_all_status():
        return dict(refresh_state)

    # ---------------------------------------------------------------- gameplay library

    @app.get("/api/gameplay")
    def gameplay_list():
        from .gameplay import list_gameplay

        return [
            {"id": g.id, "title": g.title, "duration_s": g.duration_s, "rights": g.rights.basis.value}
            for g in list_gameplay(settings)
        ]

    @app.post("/api/gameplay", status_code=201)
    def gameplay_add(
        file: UploadFile = File(...), rights: str = Form(...), proof: str = Form(""), title: str = Form("")
    ):
        from .gameplay import add_gameplay

        try:
            r = parse_rights(rights, proof or None, None)
        except RightsGateError as e:
            raise HTTPException(422, str(e)) from e
        name = Path(file.filename or "gameplay.mp4").name
        ext = Path(name).suffix.lower()
        if ext not in VIDEO_EXT:
            raise HTTPException(422, f"unsupported file type {ext or '(none)'}")
        updir = settings.data_dir / "uploads"
        updir.mkdir(parents=True, exist_ok=True)
        dest = updir / f"gp-{new_job_id()}{ext}"
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out, 8 * 1024 * 1024)
        try:
            item = add_gameplay(dest, r, settings, title=title or Path(name).stem)
        except ClipForgeError as e:
            raise HTTPException(422, str(e)) from e
        finally:
            dest.unlink(missing_ok=True)  # the library keeps its own hard link / copy
        return {"id": item.id, "title": item.title, "duration_s": item.duration_s}

    @app.get("/api/clips/{source_id}/{clip_id}/{kind}")
    def clip_file(source_id: str, clip_id: str, kind: str, download: bool = False):
        ws, rec = clip_context(source_id, clip_id)
        if kind not in CLIP_FILES:
            raise HTTPException(404, "unknown file")
        name, mime = CLIP_FILES[kind]
        path = ws.clip_dir(clip_id) / name
        if not path.exists():
            raise HTTPException(404, "not rendered")
        slug = re.sub(r"[^A-Za-z0-9]+", "-", rec.candidate.title).strip("-")[:60] or clip_id
        return FileResponse(path, media_type=mime, filename=f"{slug}{path.suffix}" if download else None)

    # ---------------------------------------------------------------- campaign scout

    scout_state: dict = {"running": False, "error": None}
    scout_lock = threading.Lock()

    def scout_item(s) -> dict:
        c, sc = s.campaign, s.score
        return {
            "rank": s.rank, "is_new": s.is_new, "marketplace": c.marketplace, "id": c.id, "url": c.url,
            "title": c.title, "brand": c.brand, "category": c.category, "platforms": c.platforms,
            "cpm": c.cpm_usd, "cpm_min": c.cpm_min_usd, "threshold_views": c.threshold_views,
            "max_payout": c.max_payout_usd, "budget_remaining": c.budget_remaining_usd,
            "budget_total": c.budget_total_usd, "creators": c.creators, "approved_clips": c.approved_clips,
            "ev": sc.ev_per_clip_usd, "median_views": sc.median_views, "p_paid": sc.p_paid, "p_100k": sc.p_100k,
            "runway_days": sc.runway_days, "momentum": sc.momentum, "evidence": sc.evidence,
            "flags": sc.flags, "notes": sc.notes, "source_links": c.source_links[:6],
            "top_clips": [t.model_dump() for t in c.top_clips[:3]], "requires_application": c.requires_application,
        }  # fmt: skip

    @app.get("/api/scout")
    def scout_latest():
        from .scout.run import load_latest
        from .scout.schedule import status as schedule_status

        report = load_latest(settings)
        return {
            "running": scout_state["running"],
            "error": scout_state["error"],
            "schedule": schedule_status(),
            "report": None
            if report is None
            else {
                "generated_at": report.generated_at,
                "marketplaces": report.marketplaces,
                "platforms": report.platforms,
                "errors": report.errors,
                "ranked": [scout_item(s) for s in report.ranked[:30]],
                "unproven": [scout_item(s) for s in report.unproven[:15]],
            },
        }

    @app.post("/api/scout/run", status_code=202)
    def scout_run():
        from .scout.run import run_scout, save_report

        if not scout_lock.acquire(blocking=False):
            raise HTTPException(409, "the scout is already running")

        # Set before the thread starts, so no poll can see "not running" in between.
        scout_state.update(running=True, error=None)

        def work():
            try:
                save_report(settings, run_scout(settings))
            except Exception as e:  # noqa: BLE001 - surfaced to the dashboard
                scout_state["error"] = str(e)
            finally:
                scout_state["running"] = False
                scout_lock.release()

        threading.Thread(target=work, name="scout", daemon=True).start()
        return {"running": True}

    # ---------------------------------------------------------------- autopilot

    auto_state: dict = {"running": False, "step": None, "error": None}
    auto_lock = threading.Lock()

    @app.get("/api/autopilot")
    def autopilot_status():
        from . import autopilot as ap
        from .scout.run import load_latest

        report = load_latest(settings)
        st = ap.load_state(settings)
        rows = []
        if report:
            for s, lk in ap.eligible(report, st)[:20]:
                c = s.campaign
                rows.append(
                    {
                        "url": c.url, "title": c.title, "brand": c.brand, "marketplace": c.marketplace,
                        "likelihood": lk, "ev": ap.expected_clip_value(s), "p_paid": s.score.p_paid,
                        "cpm": c.cpm_usd, "evidence": s.score.evidence, "runway_days": s.score.runway_days,
                        "links": ap.campaign_links(s, st), "saved_links": st["sources"].get(ap.key(c.url), []),
                        "joined": ap.is_joined(st, c.url), "platforms": c.platforms,
                    }
                )  # fmt: skip
        return {
            **auto_state,
            "report_at": report.generated_at if report else None,
            "campaigns": rows,
            "last_run": st["runs"][-1] if st["runs"] else None,
            "joined_count": len(st["joined"]),
            "settings": {
                "videos": settings.autopilot_videos_per_run, "clips_per_video": settings.autopilot_clips_per_video,
            },
        }  # fmt: skip

    @app.post("/api/autopilot/run", status_code=202)
    def autopilot_run(body: AutoRun):
        from datetime import timedelta

        from . import autopilot as ap
        from .llm.local import best_scorer
        from .scout.run import load_latest, run_scout, save_report

        if not auto_lock.acquire(blocking=False):
            raise HTTPException(409, "autopilot is already running")
        auto_state.update(running=True, step="starting", error=None)

        def work():
            try:
                report = load_latest(settings)
                stale = report is None or utcnow() - report.generated_at > timedelta(
                    hours=settings.autopilot_scout_max_age_h
                )
                if (body.refresh or stale) and scout_lock.acquire(blocking=False):
                    try:
                        auto_state["step"] = "finding today's campaigns (about 2 min)"
                        scout_state.update(running=True, error=None)
                        save_report(settings, run_scout(settings))
                    except Exception as e:  # noqa: BLE001 - fall back to the last good list
                        scout_state["error"] = str(e)
                    finally:
                        scout_state["running"] = False
                        scout_lock.release()
                    report = load_latest(settings)
                if report is None:
                    raise ClipForgeError("no campaign list yet: the scout couldn't reach the marketplaces")
                auto_state["step"] = "picking campaigns and source videos"
                st = ap.load_state(settings)
                plan = ap.make_plan(
                    settings, report, st, max_videos=body.videos or settings.autopilot_videos_per_run
                )
                scorer = best_scorer(settings)
                queued = []
                for pick in plan.picks:
                    params = ap.job_params(
                        settings,
                        pick.campaign,
                        scorer=scorer,
                        clips_per_video=settings.autopilot_clips_per_video,
                    )
                    for v in pick.videos:
                        label = f"{pick.campaign.campaign.title[:60]} · {v.get('title') or v['url']}"
                        job = add_job(
                            kind="process", input_kind="url", input=v["url"], label=label[:500], params=params
                        )
                        queued.append(
                            {"job_id": job.id, "url": v["url"], "title": v.get("title") or "",
                             "campaign_url": pick.campaign.campaign.url, "campaign": pick.campaign.campaign.title,
                             "likelihood": pick.likelihood}
                        )  # fmt: skip
                ap.record_run(settings, plan, queued)
                if not queued:
                    auto_state["error"] = (
                        "No new source videos found. Add the official source channel for a few campaigns "
                        "below (once), then run again."
                    )
            except Exception as e:  # noqa: BLE001 - surfaced to the dashboard
                auto_state["error"] = str(e)
            finally:
                auto_state.update(running=False, step=None)
                auto_lock.release()

        threading.Thread(target=work, name="autopilot", daemon=True).start()
        return dict(auto_state)

    @app.post("/api/autopilot/source")
    def autopilot_add_source(body: CampaignRef):
        from . import autopilot as ap

        try:
            if body.value:
                ap.add_source(settings, body.campaign_url, body.link or "")
            else:
                ap.remove_source(settings, body.campaign_url, body.link or "")
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return autopilot_status()

    @app.post("/api/autopilot/joined")
    def autopilot_joined(body: CampaignRef):
        from . import autopilot as ap

        ap.set_joined(settings, body.campaign_url, body.value)
        return autopilot_status()

    @app.post("/api/autopilot/skip")
    def autopilot_skip(body: CampaignRef):
        from . import autopilot as ap

        ap.set_skipped(settings, body.campaign_url, body.value)
        return autopilot_status()

    # ---------------------------------------------------------------- shared vault (docs/VAULT.md)

    @app.get("/api/vault")
    def vault_overview():
        return overview(settings, sessions, vault)

    @app.post("/api/vault/connect")
    def vault_connect(body: VaultConnect):
        try:
            url = normalize_url(body.url)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        key = body.key.strip()
        client = VaultClient(url, key)
        try:
            member = client.me()
        except VaultAuthError as e:
            raise HTTPException(
                422,
                "The vault didn't accept that key. Copy it again (it starts with cfv_ for invited people).",
            ) from e
        except VaultUnreachable as e:
            raise HTTPException(
                422, f"Can't reach {url}. Check the address, and that the vault is running."
            ) from e
        except VaultError as e:
            raise HTTPException(422, f"{url} doesn't look like a ClipForge vault: {e}") from e
        finally:
            client.close()
        save_connection(settings, url, key, member)
        vault.nudge()
        return overview(settings, sessions, vault)

    @app.post("/api/vault/disconnect")
    def vault_disconnect():
        conn = load_connection(settings)
        if conn is not None and conn.from_env:
            raise HTTPException(409, "This vault is set in .env (CLIPFORGE_VAULT_URL). Remove it there.")
        forget_connection(settings)
        return overview(settings, sessions, vault)

    @app.post("/api/vault/sync", status_code=202)
    def vault_sync_now():
        if load_connection(settings) is None:
            raise HTTPException(409, "Connect a vault first.")
        vault.retry()
        return {"ok": True}

    @app.post("/api/vault/clips/{source_id}/{clip_id}", status_code=202)
    def vault_send_clip(source_id: str, clip_id: str):
        ws, _ = clip_context(source_id, clip_id)
        if load_connection(settings) is None:
            raise HTTPException(409, "Connect a vault first.")
        if not (ws.clip_dir(clip_id) / "clip.mp4").exists():
            raise HTTPException(409, "This clip has no rendered video yet.")
        vault.send(source_id, clip_id)
        return {"ok": True}

    dist = PROJECT_ROOT / "web" / "dist"
    if dist.exists():  # production: `npm run build`, then one process serves everything
        app.mount("/", StaticFiles(directory=dist, html=True), name="web")
    return app
