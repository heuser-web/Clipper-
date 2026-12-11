"""Keeps this computer's clips in the shared vault (docs/VAULT.md).

Every finished clip uploads by itself, best first, with its status, scores and post text. When
something changes here (you approve it, edit the caption, re-render it), the vault catches up.
Posts you log here show up in the vault. Posts you log in the vault on your own clips come back
here, so the coach and Analytics count them. A clip you reject before it uploads stays here, and
one deleted from the vault isn't sent again unless you send it yourself.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from ..campaigns import blocking, brief_for_source, brief_path, check_clip, posting_platforms
from ..config import Settings
from ..db import Clip, Job, Post, VaultItem
from ..errors import ClipForgeError
from ..models import ClipRecord, utcnow
from ..pipeline.metadata import kit_path, load_kit
from ..workspace import SourceWorkspace, read_json, read_model, write_json
from .client import (
    VaultAuthError,
    VaultClient,
    VaultError,
    VaultGone,
    VaultUnreachable,
    normalize_url,
    sha256_file,
)
from .store import url_key

log = logging.getLogger(__name__)

STATUS = {"pending_review": "needs_review", "approved": "ready", "rejected": "rejected"}
ORDER = {"approved": 0, "pending_review": 1, "rejected": 2}  # what's ready to post goes first
PLATFORMS = {"tiktok", "instagram", "youtube", "other"}
ERROR_RETRY = timedelta(minutes=15)  # a clip that failed isn't re-sent every pass


# ---------------------------------------------------------------------- the connection


@dataclass(frozen=True)
class Connection:
    url: str
    key: str = field(repr=False)
    from_env: bool = False
    member: dict | None = None  # who the key belonged to when it was connected


def connection_file(settings: Settings) -> Path:
    return settings.data_dir / "vault" / "connection.json"


def load_connection(settings: Settings) -> Connection | None:
    env_key = settings.vault_key.get_secret_value().strip() if settings.vault_key else ""
    if settings.vault_url.strip() and env_key:
        try:
            return Connection(normalize_url(settings.vault_url), env_key, from_env=True)
        except ValueError:
            log.warning("CLIPFORGE_VAULT_URL isn't a usable vault address; ignoring it")
            return None
    try:
        data = read_json(connection_file(settings))
        if not isinstance(data, dict):
            return None
        member = data.get("member") if isinstance(data.get("member"), dict) else None
        return Connection(normalize_url(str(data["url"])), str(data["key"]).strip(), member=member)
    except (OSError, ValueError, KeyError):
        return None


def save_connection(settings: Settings, url: str, key: str, member: dict) -> None:
    path = connection_file(settings)
    write_json(path, {"url": url, "key": key, "member": member, "connected_at": utcnow()})
    os.chmod(path, 0o600)  # the key is a password


def forget_connection(settings: Settings) -> None:
    connection_file(settings).unlink(missing_ok=True)


# ---------------------------------------------------------------------- what a clip looks like there


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _stat(path: Path) -> str:
    try:
        s = path.stat()
        return f"{s.st_size}:{s.st_mtime_ns}"
    except OSError:
        return "-"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _iso(dt: datetime) -> str:
    return _aware(dt).astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse_iso(value: object) -> datetime | None:
    try:
        return _aware(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except ValueError:
        return None


def inputs_sig(settings: Settings, row: Clip, ws: SourceWorkspace) -> str:
    """Changes whenever anything the vault shows for this clip might have changed."""
    cdir = ws.clip_dir(row.clip_id)
    files = (
        cdir / "clip.json", cdir / "clip.mp4", cdir / "cover.jpg", kit_path(ws, row.clip_id),
        ws.niche_json, ws.source_json, brief_path(ws),
    )  # fmt: skip
    parts = [
        row.status,
        row.version,
        f"{row.score:.3f}",
        ",".join(settings.post_platforms),
        *map(_stat, files),
    ]
    return _sha("|".join(parts))[:32]


def clip_payload(settings: Settings, row: Clip, ws: SourceWorkspace, rec: ClipRecord) -> dict:
    src = ws.load_source()
    brief = brief_for_source(settings, ws, src) if src else None
    kit = load_kit(ws, rec.id)
    c = rec.candidate
    duration = float(rec.render.get("duration_s") or c.duration)
    platforms = list(kit.posts) if kit else posting_platforms(brief, settings.post_platforms)
    stops = blocking(
        check_clip(brief=brief, duration_s=duration, has_video=True, kit=kit, platforms=platforms)
    )
    posts = {}
    for name, p in kit.posts.items() if kit else ():
        alts = [p.model_copy(update={"caption": a}).text for a in p.alternatives if a.strip()]
        posts[name] = {"title": p.title, "text": p.text, "hashtags": p.hashtags, "alternatives": alts}
    return {
        "origin": f"{row.source_id}/{row.clip_id}",
        "title": c.title[:300],
        "status": STATUS.get(row.status, "needs_review"),
        "score": round(max(0.0, min(100.0, row.score)), 1),
        "duration_s": round(duration, 2),
        "niche": (ws.niche() or None),
        "campaign": {"title": brief.title[:300], "url": brief.url} if brief else None,
        "meta": {
            "hook": c.hook_line, "reason": c.reason, "quality": c.quality, "keywords": c.keywords,
            "breakdown": c.score_breakdown.model_dump(),
            "source": {"title": src.title, "url": src.original_url, "creator": rec.credit.creator_name} if src else None,
            "credit": rec.credit.line, "posts": posts, "blocking": [s.message for s in stops],
            "made_at": _iso(rec.created_at), "layout": rec.render.get("layout"),
        },
    }  # fmt: skip


# ---------------------------------------------------------------------- the worker


class VaultSync:
    """Background sync: a pass every `vault_sync_interval_s`, or straight away after `nudge()`."""

    def __init__(self, settings: Settings, sessions: sessionmaker[Session], http: httpx.Client | None = None):
        self.settings = settings
        self.sessions = sessions
        self._http = http
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._pass = threading.Lock()
        self._thread: threading.Thread | None = None
        self._force: set[str] = set()  # "source/clip" to send even if rejected or deleted there
        self._retry_errors = False
        self.status: dict = {
            "phase": "idle", "current": None, "last_sync_at": None, "last_error": None,
            "last_summary": None, "member": None, "team": None,
        }  # fmt: skip

    # -- control

    def start(self) -> None:
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="vault-sync", daemon=True)
            self._thread.start()
            self._wake.set()  # first pass right away

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def nudge(self) -> None:
        self._wake.set()

    def send(self, source_id: str, clip_id: str) -> None:
        """Send this clip even if it was rejected here or deleted from the vault."""
        self._force.add(f"{source_id}/{clip_id}")
        self.nudge()

    def retry(self) -> None:
        self._retry_errors = True
        self.nudge()

    def _loop(self) -> None:
        interval = max(5.0, self.settings.vault_sync_interval_s)
        delay = interval
        while True:
            self._wake.wait(delay)
            self._wake.clear()
            if self._stop.is_set():
                return
            conn = load_connection(self.settings)
            if conn is None:
                self.status.update(phase="off", current=None, last_error=None)
                delay = interval
                continue
            try:
                self.run_once(conn)
                delay = interval
            except VaultUnreachable as e:
                self._failed(str(e))
                delay = min(max(delay * 2, 30.0), 600.0)  # the vault restarting or the Wi-Fi dropping
            except VaultAuthError as e:
                self._failed(str(e))
                delay = 300.0
            except Exception as e:  # keep the worker alive whatever happens; say what went wrong
                log.exception("vault sync failed")
                self._failed(f"Vault sync stopped on an error: {e}")
                delay = 120.0

    def _failed(self, message: str) -> None:
        self.status.update(phase="error", current=None, last_error=message)

    # -- one pass

    def run_once(self, conn: Connection) -> dict:
        with self._pass:
            client = VaultClient(conn.url, conn.key, http=self._http)
            summary = {"uploaded": 0, "updated": 0, "failed": 0, "posts": 0, "imported": 0}
            try:
                self.status.update(phase="syncing", last_error=None)
                self.status["member"] = client.me()
                retry, self._retry_errors = self._retry_errors, False
                self._sync_clips(client, conn, summary, retry)
                self._sync_posts(client, conn, summary, retry)
                with contextlib.suppress(VaultError):
                    self.status["team"] = client.team()
                self.status.update(phase="idle", last_sync_at=utcnow(), last_summary=summary)
                return summary
            finally:
                self.status["current"] = None
                client.close()

    def _items(self, db: Session, conn: Connection, kind: str) -> dict[str, VaultItem]:
        q = select(VaultItem).where(VaultItem.vault == conn.url, VaultItem.kind == kind)
        return {i.local_id: i for i in db.scalars(q)}

    def _save(self, conn: Connection, kind: str, local_id: str, **fields) -> None:
        with self.sessions.begin() as db:
            item = db.get(VaultItem, (conn.url, kind, local_id))
            if item is None:
                item = VaultItem(vault=conn.url, kind=kind, local_id=local_id)
                db.add(item)
            for k, v in fields.items():
                setattr(item, k, v)
            item.updated_at = utcnow()

    def _waiting_on_error(self, item: VaultItem | None, retry: bool) -> bool:
        return (
            item is not None and item.state == "error" and not retry
            and datetime.now(UTC) - _aware(item.updated_at) < ERROR_RETRY
        )  # fmt: skip

    def _sync_clips(self, client: VaultClient, conn: Connection, summary: dict, retry: bool) -> None:
        with self.sessions() as db:
            rows = list(db.scalars(select(Clip)))
            busy = {
                j.source_id
                for j in db.scalars(select(Job).where(Job.status.in_(("queued", "running"))))
                if j.source_id
            }
            items = self._items(db, conn, "clip")
        rows.sort(key=lambda r: (ORDER.get(r.status, 1), -r.score))
        for row in rows:
            if self._stop.is_set():
                return
            key = f"{row.source_id}/{row.clip_id}"
            item, forced = items.get(key), key in self._force
            if row.source_id in busy:  # being processed or re-rendered: wait for the finished files
                continue
            if not forced and item is not None and item.state == "deleted":
                continue
            if (
                not forced
                and item is None
                and (row.status == "rejected" or not self.settings.vault_auto_upload)
            ):
                continue
            ws = SourceWorkspace(self.settings.sources_dir, row.source_id)
            if not (ws.clip_dir(row.clip_id) / "clip.mp4").exists():
                continue
            sig = inputs_sig(self.settings, row, ws)
            unchanged = not forced and item is not None and item.sig == sig
            if unchanged and (item.state == "done" or self._waiting_on_error(item, retry)):
                continue
            try:
                self._send_clip(client, conn, row, ws, item, sig, forced, summary)
            except (VaultUnreachable, VaultAuthError):
                raise
            except VaultGone:
                self._save(conn, "clip", key, state="deleted", error=None, sig=sig)
            except (VaultError, OSError, ValueError, ClipForgeError) as e:
                summary["failed"] += 1
                self._save(conn, "clip", key, state="error", error=str(e)[:900], sig=sig)
            self._force.discard(key)

    def _send_clip(
        self, client: VaultClient, conn: Connection, row: Clip, ws: SourceWorkspace, item: VaultItem | None,
        sig: str, forced: bool, summary: dict,
    ) -> None:  # fmt: skip
        key = f"{row.source_id}/{row.clip_id}"
        cdir = ws.clip_dir(row.clip_id)
        rec = read_model(cdir / "clip.json", ClipRecord)
        if rec is None:
            raise ValueError("this clip's clip.json is missing")
        payload = clip_payload(self.settings, row, ws, rec)
        meta_hash = _sha(json.dumps(payload, sort_keys=True, default=str))[:32]
        video, cover = cdir / "clip.mp4", cdir / "cover.jpg"
        video_sha = sha256_file(video)
        cover_sha = sha256_file(cover) if cover.exists() else None
        if (
            item is not None and item.state == "done" and not forced and item.meta_hash == meta_hash
            and item.video_sha == video_sha and item.cover_sha == cover_sha
        ):  # fmt: skip
            self._save(conn, "clip", key, sig=sig)  # only file times changed
            return
        res = client.upsert_clip(
            payload | {"video_sha256": video_sha, "cover_sha256": cover_sha, "restore": forced}
        )
        rid = res["id"]
        if res.get("need_video"):
            total = video.stat().st_size
            self.status["current"] = {"key": key, "title": rec.candidate.title, "sent": 0, "total": total}

            def progress(sent: int, total: int) -> None:
                self.status["current"] = {
                    "key": key,
                    "title": rec.candidate.title,
                    "sent": sent,
                    "total": total,
                }

            client.upload(rid, "video", video, video_sha, progress=progress)
            summary["uploaded"] += 1
        else:
            summary["updated"] += 1
        if res.get("need_cover") and cover_sha:
            client.upload(rid, "cover", cover, cover_sha)
        self.status["current"] = None
        self._save(
            conn, "clip", key, remote_id=rid, state="done", error=None, sig=sig, meta_hash=meta_hash,
            video_sha=video_sha, cover_sha=cover_sha,
        )  # fmt: skip

    def _sync_posts(self, client: VaultClient, conn: Connection, summary: dict, retry: bool) -> None:
        with self.sessions() as db:
            clip_items = self._items(db, conn, "clip")
            posts = list(db.scalars(select(Post)))
            sent = self._items(db, conn, "post")
        clips = {k: i.remote_id for k, i in clip_items.items() if i.state == "done" and i.remote_id}
        if not clips and not sent:
            return
        # 1. Posts you logged in the vault, on clips this computer made: bring them here.
        have = {(p.source_id, p.clip_id, url_key(p.url)) for p in posts if p.url}
        for rp in client.my_posts():
            origin = str(rp.get("clip_origin") or "")
            if (
                rp.get("origin")
                or not rp.get("url")
                or not rp.get("clip_is_mine")
                or clips.get(origin) != rp.get("clip_id")
            ):
                continue
            source_id, clip_id = origin.split("/", 1)
            link = (source_id, clip_id, url_key(rp["url"]))
            if link not in have and self._import_post(source_id, clip_id, rp):
                have.add(link)
                summary["imported"] += 1
        # 2. Posts logged here: send new and changed ones.
        live = set()
        for p in posts:
            live.add(p.id)
            rid = clips.get(f"{p.source_id}/{p.clip_id}")
            if rid is None:
                continue
            payload = {
                "origin": f"local:{p.id}", "platform": p.platform if p.platform in PLATFORMS else "other",
                "url": p.url, "account": (p.account or "")[:128], "posted_at": _iso(p.posted_at),
                "views": p.views, "payout_usd": p.payout_usd,
            }  # fmt: skip
            h = _sha(json.dumps(payload, sort_keys=True))[:32]
            item = sent.get(p.id)
            unchanged = item is not None and item.meta_hash == h and item.sig == rid
            if unchanged and (item.state == "done" or self._waiting_on_error(item, retry)):
                continue
            try:
                res = client.upsert_post(rid, payload)
            except (VaultUnreachable, VaultAuthError):
                raise
            except VaultError as e:
                self._save(conn, "post", p.id, state="error", error=str(e)[:900], meta_hash=h, sig=rid)
                continue
            self._save(
                conn, "post", p.id, remote_id=res["id"], state="done", error=None, meta_hash=h, sig=rid
            )
            summary["posts"] += 1
        # 3. Posts deleted here: delete them there too.
        for pid, item in sent.items():
            if pid not in live:
                if item.remote_id:
                    client.delete_post(item.remote_id)
                with self.sessions.begin() as db:
                    gone = db.get(VaultItem, (conn.url, "post", pid))
                    if gone is not None:
                        db.delete(gone)

    def _import_post(self, source_id: str, clip_id: str, rp: dict) -> bool:
        ws = SourceWorkspace(self.settings.sources_dir, source_id)
        try:
            brief = brief_for_source(self.settings, ws)
        except Exception:  # a broken brief mustn't stop the post from coming home
            brief = None
        kit = load_kit(ws, clip_id)
        platform = rp.get("platform") if rp.get("platform") in PLATFORMS else "other"
        kp = kit.posts.get(platform) if kit else None
        views = rp.get("views")
        with self.sessions.begin() as db:
            if db.get(Clip, (source_id, clip_id)) is None:
                return False
            db.add(
                Post(
                    id=uuid.uuid4().hex, source_id=source_id, clip_id=clip_id, platform=platform,
                    url=str(rp["url"])[:2048], account=str(rp.get("account") or "")[:128],
                    campaign_url=brief.url if brief else None,
                    posted_at=_parse_iso(rp.get("posted_at")) or utcnow(),
                    views=views, views_checked_at=utcnow() if views is not None else None,
                    payout_usd=rp.get("payout_usd"), hashtags=list(kp.hashtags) if kp else None,
                    note="Logged in the shared vault",
                )
            )  # fmt: skip
        return True


# ---------------------------------------------------------------------- for the dashboard


def clip_state(row: Clip, item: VaultItem | None, settings: Settings, current_key: str | None) -> str:
    """in_vault | uploading | waiting | error | deleted | kept (rejected here, never sent) | off"""
    key = f"{row.source_id}/{row.clip_id}"
    if current_key == key:
        return "uploading"
    if item is None:
        if row.status == "rejected":
            return "kept"
        return "waiting" if settings.vault_auto_upload else "off"
    return {"done": "in_vault", "error": "error", "deleted": "deleted"}.get(item.state, "waiting")


def overview(settings: Settings, sessions: sessionmaker[Session], sync: VaultSync) -> dict:
    conn = load_connection(settings)
    st = sync.status
    out: dict = {
        "connected": conn is not None,
        "url": conn.url if conn else None,
        "from_env": bool(conn and conn.from_env),
        "auto_upload": settings.vault_auto_upload,
        "member": st.get("member") or (conn.member if conn else None),
        "team": st.get("team"),
        "status": {k: st.get(k) for k in ("phase", "current", "last_sync_at", "last_error", "last_summary")},
        "counts": {},
        "problems": [],
    }
    if conn is None:
        return out
    with sessions() as db:
        rows = list(db.scalars(select(Clip)))
        items = {
            i.local_id: i
            for i in db.scalars(
                select(VaultItem).where(VaultItem.vault == conn.url, VaultItem.kind == "clip")
            )
        }
    current = (st.get("current") or {}).get("key")
    counts: dict[str, int] = {}
    for row in rows:
        ws = SourceWorkspace(settings.sources_dir, row.source_id)
        if not (ws.clip_dir(row.clip_id) / "clip.mp4").exists():
            continue
        item = items.get(f"{row.source_id}/{row.clip_id}")
        state = clip_state(row, item, settings, current)
        counts[state] = counts.get(state, 0) + 1
        if state == "error" and item is not None:
            rec = read_model(ws.clip_dir(row.clip_id) / "clip.json", ClipRecord)
            out["problems"].append({
                "source_id": row.source_id, "clip_id": row.clip_id,
                "title": rec.candidate.title if rec else row.clip_id, "error": item.error,
            })  # fmt: skip
    out["counts"] = counts
    return out
