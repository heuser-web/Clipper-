"""ClipForge Vault: the shared library's web app.

Run it:  uvicorn --app-dir src clipforge.vault.server:create_app_from_env --factory
(Render does this from render.yaml; `clipforge vault serve` runs one on this computer.)

Environment:
  VAULT_OWNER_KEY     required, 24+ characters: the owner's key (Render generates one)
  VAULT_OWNER_NAME    the owner's name as the team sees it (default "Owner")
  VAULT_DATA_DIR      where the database and videos live (default ./vault-data)
  VAULT_MAX_VIDEO_MB  the largest video accepted (default 500)

Signing in: a request carries a member key (`Authorization: Bearer ...`, what ClipForge sends)
or a session cookie (the web page swaps your key for one at /api/login). Every write also needs
the header `X-Vault: 1`, which other websites can't make your browser send.

No `from __future__ import annotations` here on purpose: FastAPI reads the type hints of the
routes defined inside create_app, and string hints there can't see the function's own names.
"""

import hashlib
import json
import os
import re
import secrets
import shutil
import time
from collections import defaultdict, deque
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import store as st

STATIC = Path(__file__).parent / "static"
COOKIE = "cfv_session"
MIN_OWNER_KEY = 24
MAX_COVER = 8 * 1024 * 1024
DISK_RESERVE = 200 * 1024 * 1024  # keep this much free so the database can always write
_ID = re.compile(r"^[0-9a-f]{32}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
CSP = (
    "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; "
    "script-src 'self'; connect-src 'self'; manifest-src 'self'; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'; object-src 'none'"
)

Platform = Literal["tiktok", "instagram", "youtube", "other"]


class LoginIn(BaseModel):
    key: str = Field(min_length=8, max_length=256)


class NameIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("name can't be blank")
        return v


class CampaignIn(BaseModel):
    title: str | None = Field(None, max_length=300)
    url: str | None = Field(None, max_length=2048)


class ClipIn(BaseModel):
    origin: str = Field(min_length=1, max_length=200)
    title: str = Field("", max_length=300)
    status: Literal["needs_review", "ready", "rejected"] = "needs_review"
    score: float | None = Field(None, ge=0, le=100)
    duration_s: float | None = Field(None, ge=0, le=36000)
    niche: str | None = Field(None, max_length=40)
    campaign: CampaignIn | None = None
    meta: dict = Field(default_factory=dict)
    video_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    cover_sha256: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")
    restore: bool = False


class PostIn(BaseModel):
    platform: Platform
    url: str = Field("", max_length=2048)
    account: str = Field("", max_length=128)
    posted_at: datetime | None = None
    views: int | None = Field(None, ge=0, le=10**12)
    payout_usd: float | None = Field(None, ge=0, le=10**7)
    origin: str | None = Field(None, max_length=100, pattern=r"^local:[A-Za-z0-9_-]{1,64}$")


class PostPatch(BaseModel):
    platform: Platform | None = None
    url: str | None = Field(None, max_length=2048)
    account: str | None = Field(None, max_length=128)
    posted_at: datetime | None = None
    views: int | None = Field(None, ge=0, le=10**12)
    payout_usd: float | None = Field(None, ge=0, le=10**7)


def slug(title: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", title).strip("-")[:60] or "clip"


def member_json(m) -> dict:
    return {"id": m["id"], "name": m["name"], "role": m["role"]}


def post_json(p, names: dict[str, str]) -> dict:
    return {
        "id": p["id"], "clip_id": p["clip_id"],
        "member": {"id": p["member_id"], "name": names.get(p["member_id"], "Someone")},
        "platform": p["platform"], "url": p["url"], "account": p["account"], "posted_at": p["posted_at"],
        "views": p["views"], "payout_usd": p["payout_usd"], "synced": p["origin"] is not None,
    }  # fmt: skip


def clip_json(row, names: dict[str, str], posts: list, full: bool = False) -> dict:
    cid, v = row["id"], row["version"]
    out = {
        "id": cid, "title": row["title"], "status": row["status"], "score": row["score"],
        "duration_s": row["duration_s"], "niche": row["niche"],
        "campaign": {"title": row["campaign_title"], "url": row["campaign_url"]}
        if row["campaign_title"] or row["campaign_url"] else None,
        "member": {"id": row["member_id"], "name": names.get(row["member_id"], "Someone")},
        "created_at": row["created_at"], "updated_at": row["updated_at"],
        "video_url": f"/files/{cid}/video?v={v}" if row["video_sha256"] else None,
        "download_url": f"/files/{cid}/video?v={v}&download=1" if row["video_sha256"] else None,
        "cover_url": f"/files/{cid}/cover?v={v}" if row["cover_sha256"] else None,
        "video_bytes": row["video_bytes"],
        "posted": {
            "count": len(posts),
            "platforms": sorted({p["platform"] for p in posts}),
            "views": sum(p["views"] or 0 for p in posts),
            "payout_usd": round(sum(p["payout_usd"] or 0 for p in posts), 2),
            "by": sorted({names.get(p["member_id"], "Someone") for p in posts}),
        },
    }  # fmt: skip
    if full:
        out["meta"] = json.loads(row["meta"] or "{}")
        out["posts"] = [post_json(p, names) for p in posts]
    return out


def _index_html() -> str:
    """index.html with cache-busting asset versions (a hash of the files)."""
    h = hashlib.sha256()
    for name in ("app.js", "app.css"):
        h.update((STATIC / name).read_bytes())
    return (STATIC / "index.html").read_text(encoding="utf-8").replace("__V__", h.hexdigest()[:10])


def create_app(data_dir: Path, owner_key: str, owner_name: str = "Owner", max_video_mb: int = 500) -> FastAPI:
    owner_key = owner_key.strip()
    if len(owner_key) < MIN_OWNER_KEY:
        raise ValueError(f"VAULT_OWNER_KEY must be at least {MIN_OWNER_KEY} characters long")
    store = st.Store(Path(data_dir))
    store.ensure_owner(owner_key, " ".join(owner_name.split())[:40] or "Owner")
    max_video = max_video_mb * 1024 * 1024
    index_html = _index_html()
    failed_logins: dict[str, deque] = defaultdict(deque)
    last_touch: dict[str, float] = {}

    app = FastAPI(title="ClipForge Vault", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-vault") != "1":
            return JSONResponse({"detail": "missing X-Vault header"}, status_code=403)
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Content-Security-Policy", CSP)
        if request.url.scheme == "https":
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response

    # ------------------------------------------------------------------ who's asking

    def member(request: Request) -> dict:
        auth = request.headers.get("authorization", "")
        row = None
        if auth[:7].lower() == "bearer ":
            row = store.member_by_key(auth[7:])
        elif token := request.cookies.get(COOKIE):
            row = store.member_by_session(token)
        if row is None:
            raise HTTPException(401, "Sign in with your vault key.")
        m = dict(row)
        if time.monotonic() - last_touch.get(m["id"], -1e9) > 300:  # "last seen", at most every 5 min
            last_touch[m["id"]] = time.monotonic()
            store.touch(m["id"])
        return m

    def owner(m: Annotated[dict, Depends(member)]) -> dict:
        if m["role"] != "owner":
            raise HTTPException(403, "Only the vault's owner can do that.")
        return m

    Me = Annotated[dict, Depends(member)]
    Owner = Annotated[dict, Depends(owner)]

    def visible_clip(clip_id: str):
        row = store.clip(clip_id) if _ID.match(clip_id) else None
        if row is None:
            raise HTTPException(404, "That clip isn't in the vault (it may have been deleted).")
        return row

    def own_clip(clip_id: str, m: dict):
        row = visible_clip(clip_id)
        if row["member_id"] != m["id"]:
            raise HTTPException(403, "Only the person who made this clip can change its files.")
        return row

    def known_member(member_id: str):
        row = store.member(member_id) if _ID.match(member_id) else None
        if row is None or row["removed_at"]:
            raise HTTPException(404, "unknown member")
        return row

    # ------------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse)
    def index():
        return HTMLResponse(index_html, headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/robots.txt", response_class=PlainTextResponse)
    def robots():
        return "User-agent: *\nDisallow: /\n"

    @app.get("/healthz")
    def healthz():
        with store.db() as con:
            con.execute("SELECT 1").fetchone()
        return {"ok": True}

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # ------------------------------------------------------------------ sign in

    @app.post("/api/login")
    def login(body: LoginIn, request: Request, response: Response):
        ip = request.client.host if request.client else "?"
        recent = failed_logins[ip]
        while recent and recent[0] < time.monotonic() - 600:
            recent.popleft()
        if len(recent) >= 10:
            raise HTTPException(429, "Too many wrong keys. Wait 10 minutes and try again.")
        row = store.member_by_key(body.key)
        if row is None:
            recent.append(time.monotonic())
            if len(failed_logins) > 10_000:
                failed_logins.clear()
            raise HTTPException(
                401, "That key didn't work. Check it, or ask the vault's owner for a new one."
            )
        response.set_cookie(
            COOKIE, store.new_session(row["id"]), max_age=st.SESSION_DAYS * 86400, httponly=True,
            samesite="lax", secure=request.url.scheme == "https", path="/",
        )  # fmt: skip
        return member_json(row)

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        if token := request.cookies.get(COOKIE):
            store.end_session(token)
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(m: Me):
        return member_json(m)

    @app.get("/api/me/posts")
    def my_posts(m: Me):
        """Your posts, with the clip each is on (ClipForge uses this to keep its records in step)."""
        return [
            {
                "id": p["id"],
                "clip_id": p["clip_id"],
                "clip_origin": p["clip_origin"],
                "clip_is_mine": p["clip_member_id"] == m["id"],
                "origin": p["origin"],
                "platform": p["platform"],
                "url": p["url"],
                "account": p["account"],
                "posted_at": p["posted_at"],
                "views": p["views"],
                "payout_usd": p["payout_usd"],
            }  # fmt: skip
            for p in store.member_posts(m["id"])
        ]

    # ------------------------------------------------------------------ team

    @app.get("/api/team")
    def team(m: Me):
        return {"me": member_json(m), "members": store.team(), "storage": store.storage()}

    @app.post("/api/members", status_code=201)
    def add_member(body: NameIn, _: Owner):
        row, key = store.add_member(body.name)
        return {"member": member_json(row), "key": key}

    @app.post("/api/members/{member_id}/key")
    def reset_key(member_id: str, m: Owner):
        row = known_member(member_id)
        if row["role"] == "owner":
            raise HTTPException(409, "Your own key is VAULT_OWNER_KEY in Render; change it there.")
        return {"member": member_json(row), "key": store.reset_key(member_id)}

    @app.patch("/api/members/{member_id}")
    def rename_member(member_id: str, body: NameIn, m: Me):
        known_member(member_id)
        if member_id != m["id"] and m["role"] != "owner":
            raise HTTPException(403, "You can only change your own name.")
        return member_json(store.rename(member_id, body.name))

    @app.delete("/api/members/{member_id}")
    def remove_member(member_id: str, m: Owner):
        row = known_member(member_id)
        if row["role"] == "owner":
            raise HTTPException(409, "The owner can't be removed.")
        store.remove_member(member_id)
        return {"removed": member_id}

    # ------------------------------------------------------------------ clips

    @app.get("/api/clips")
    def list_clips(
        m: Me,
        view: Literal["ready", "review", "posted", "all"] = "ready",
        member_id: Annotated[str | None, Query(alias="member", pattern=r"^[0-9a-f]{32}$")] = None,
        q: Annotated[str | None, Query(max_length=100)] = None,
        sort: Literal["new", "score"] = "new",
        limit: Annotated[int, Query(ge=1, le=100)] = 48,
        offset: Annotated[int, Query(ge=0)] = 0,
    ):
        rows, total, counts = store.list_clips(
            view=view, member_id=member_id, q=q, sort=sort, limit=limit, offset=offset
        )
        names = store.names()
        posts = store.posts_for([r["id"] for r in rows])
        return {
            "items": [clip_json(r, names, posts.get(r["id"], [])) for r in rows],
            "total": total,
            "counts": counts,
        }

    @app.get("/api/clips/{clip_id}")
    def get_clip(clip_id: str, m: Me):
        row = visible_clip(clip_id)
        return clip_json(row, store.names(), store.posts_for([clip_id]).get(clip_id, []), full=True)

    @app.post("/api/clips")
    def upsert_clip(body: ClipIn, m: Me):
        """ClipForge sends each finished clip's details here; the answer says which files to upload."""
        meta = json.dumps(body.meta, ensure_ascii=False)
        if len(meta) > 200_000:
            raise HTTPException(413, "This clip's details are too large.")
        camp = body.campaign
        fields = {
            "title": body.title.strip() or "Untitled clip", "status": body.status, "score": body.score,
            "duration_s": body.duration_s, "niche": body.niche, "meta": meta,
            "campaign_title": (camp.title or "").strip() or None if camp else None,
            "campaign_url": st.web_url(camp.url) if camp else None,
        }  # fmt: skip
        try:
            row = store.upsert_clip(m["id"], body.origin, fields, restore=body.restore)
        except st.Gone:
            raise HTTPException(410, "This clip was deleted from the vault.") from None
        have_video = row["video_sha256"]
        return {
            "id": row["id"],
            "need_video": have_video is None
            or (body.video_sha256 is not None and have_video != body.video_sha256),
            "need_cover": body.cover_sha256 is not None and row["cover_sha256"] != body.cover_sha256,
        }

    async def receive_file(clip_id: str, kind: str, request: Request, m: dict) -> dict:
        own_clip(clip_id, m)
        want = request.headers.get("x-content-sha256", "").lower()
        if not _SHA.match(want):
            raise HTTPException(422, "missing X-Content-SHA256 header")
        limit = max_video if kind == "video" else MAX_COVER
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            raise HTTPException(413, f"That file is bigger than the vault accepts ({limit // 2**20} MB).")
        need = int(declared) if declared.isdigit() else limit
        if shutil.disk_usage(store.dir).free - need < DISK_RESERVE:
            raise HTTPException(
                507, "The vault's disk is full. Delete old clips, or give the disk more space in Render."
            )
        tmp = store.tmp_dir / f"{clip_id}.{kind}.{secrets.token_hex(4)}"
        digest, size, head = hashlib.sha256(), 0, b""
        try:
            with tmp.open("wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > limit:
                        raise HTTPException(
                            413, f"That file is bigger than the vault accepts ({limit // 2**20} MB)."
                        )
                    if len(head) < 16:
                        head += chunk[: 16 - len(head)]
                    digest.update(chunk)
                    f.write(chunk)
            if size == 0:
                raise HTTPException(422, "The upload was empty.")
            if digest.hexdigest() != want:
                raise HTTPException(
                    422, "The upload was damaged on the way (checksum mismatch). It will be retried."
                )
            if kind == "video" and head[4:8] != b"ftyp":
                raise HTTPException(415, "That isn't an MP4 video.")
            if kind == "cover" and not head.startswith(b"\xff\xd8\xff"):
                raise HTTPException(415, "That isn't a JPEG image.")
            dest = store.file_path(clip_id, kind)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        if not store.set_file(clip_id, kind, want, size):  # deleted while it was uploading
            shutil.rmtree(store.clip_dir(clip_id), ignore_errors=True)
            raise HTTPException(410, "This clip was deleted from the vault.")
        return {"ok": True, "bytes": size}

    @app.put("/api/clips/{clip_id}/video")
    async def put_video(clip_id: str, request: Request, m: Me):
        return await receive_file(clip_id, "video", request, m)

    @app.put("/api/clips/{clip_id}/cover")
    async def put_cover(clip_id: str, request: Request, m: Me):
        return await receive_file(clip_id, "cover", request, m)

    @app.delete("/api/clips/{clip_id}")
    def delete_clip(clip_id: str, m: Me):
        row = visible_clip(clip_id)
        if row["member_id"] != m["id"] and m["role"] != "owner":
            raise HTTPException(403, "Only the person who made this clip (or the owner) can delete it.")
        store.delete_clip(clip_id)
        return {"deleted": clip_id}

    @app.get("/files/{clip_id}/{kind}")
    def clip_file(clip_id: str, kind: str, m: Me, download: bool = False):
        if kind not in ("video", "cover"):
            raise HTTPException(404, "unknown file")
        row = visible_clip(clip_id)
        path = store.file_path(clip_id, kind)
        if not row[f"{kind}_sha256"] or not path.exists():
            raise HTTPException(404, "That file hasn't arrived yet.")
        media = "video/mp4" if kind == "video" else "image/jpeg"
        if download:
            return FileResponse(path, media_type=media, filename=f"{slug(row['title'])}{path.suffix}")
        return FileResponse(path, media_type=media, headers={"Cache-Control": "private, max-age=604800"})

    # ------------------------------------------------------------------ posts

    @app.post("/api/clips/{clip_id}/posts", status_code=201)
    def add_post(clip_id: str, body: PostIn, m: Me):
        row = visible_clip(clip_id)
        url = st.web_url(body.url)
        if body.url.strip() and url is None:
            raise HTTPException(422, "The post link must start with http:// or https://")
        if body.origin and row["member_id"] != m["id"]:
            raise HTTPException(403, "Synced posts can only be added to your own clips.")
        post = store.upsert_post(
            clip_id, m["id"],
            {"origin": body.origin, "platform": body.platform, "url": url or "", "account": body.account.strip(),
             "posted_at": st.iso(body.posted_at) if body.posted_at else None, "views": body.views,
             "payout_usd": body.payout_usd},
        )  # fmt: skip
        return post_json(post, store.names())

    def own_post(post_id: str, m: dict):
        p = store.post(post_id) if _ID.match(post_id) else None
        if p is None:
            raise HTTPException(404, "unknown post")
        if p["member_id"] != m["id"] and m["role"] != "owner":
            raise HTTPException(403, "Only the person who posted it can change it.")
        return p

    @app.patch("/api/posts/{post_id}")
    def edit_post(post_id: str, body: PostPatch, m: Me):
        p = own_post(post_id, m)
        if p["origin"]:
            raise HTTPException(
                409, "This post is kept in step with its ClipForge. Change it there, on the Analytics page."
            )
        fields = body.model_dump(exclude_unset=True)
        if "url" in fields:
            url = st.web_url(fields["url"])
            if (fields["url"] or "").strip() and url is None:
                raise HTTPException(422, "The post link must start with http:// or https://")
            fields["url"] = url or ""
        if fields.get("posted_at") is not None:
            fields["posted_at"] = st.iso(fields["posted_at"])
        elif "posted_at" in fields:
            del fields["posted_at"]
        for k in ("platform", "account"):
            if fields.get(k) is None:
                fields.pop(k, None)
        return post_json(store.update_post(post_id, fields), store.names())

    @app.delete("/api/posts/{post_id}")
    def delete_post(post_id: str, m: Me):
        own_post(post_id, m)
        store.delete_post(post_id)
        return {"deleted": post_id}

    return app


def create_app_from_env() -> FastAPI:
    key = os.environ.get("VAULT_OWNER_KEY", "")
    if len(key.strip()) < MIN_OWNER_KEY:
        raise RuntimeError(
            f"Set VAULT_OWNER_KEY to a random string of at least {MIN_OWNER_KEY} characters "
            "(Render's blueprint generates one for you)."
        )
    return create_app(
        Path(os.environ.get("VAULT_DATA_DIR") or "vault-data"),
        key,
        os.environ.get("VAULT_OWNER_NAME") or "Owner",
        int(os.environ.get("VAULT_MAX_VIDEO_MB") or 500),
    )
