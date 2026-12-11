"""The vault's database (SQLite) and files.

{data}/vault.db            members, sign-in sessions, clips, posts
{data}/clips/{ab}/{id}/    video.mp4, cover.jpg
{data}/tmp/                uploads in progress (same disk, so finishing one is a rename)

Keys are long random strings; only their SHA-256 is stored. A deleted clip keeps a tombstone
row, so the creator's ClipForge doesn't quietly upload it again.
"""

from __future__ import annotations

import hashlib
import secrets
import shutil
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

SESSION_DAYS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    key_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    removed_at TEXT
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members(id),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY,
    member_id TEXT NOT NULL REFERENCES members(id),
    origin TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'needs_review',
    score REAL,
    duration_s REAL,
    niche TEXT,
    campaign_title TEXT,
    campaign_url TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    video_sha256 TEXT,
    video_bytes INTEGER NOT NULL DEFAULT 0,
    cover_sha256 TEXT,
    cover_bytes INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    deleted_at TEXT,
    UNIQUE (member_id, origin)
);
CREATE INDEX IF NOT EXISTS clips_by_created ON clips (deleted_at, created_at);
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    clip_id TEXT NOT NULL REFERENCES clips(id),
    member_id TEXT NOT NULL REFERENCES members(id),
    origin TEXT,
    platform TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    url_key TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    posted_at TEXT NOT NULL,
    views INTEGER,
    payout_usd REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (member_id, origin)
);
CREATE INDEX IF NOT EXISTS posts_by_clip ON posts (clip_id);
"""

CLIP_FIELDS = ("title", "status", "score", "duration_s", "niche", "campaign_title", "campaign_url", "meta")


class Gone(Exception):
    """The clip was deleted from the vault; re-uploading it needs an explicit restore."""


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def now() -> str:
    return iso(datetime.now(UTC))


def new_id() -> str:
    return uuid.uuid4().hex


def new_key() -> str:
    return "cfv_" + secrets.token_urlsafe(32)


def key_hash(key: str) -> str:
    return hashlib.sha256(key.strip().encode()).hexdigest()


def web_url(url: str | None) -> str | None:
    """An http(s) link, or None. Anything else (javascript:, data:, file paths) is dropped."""
    url = (url or "").strip()
    if not url:
        return None
    try:
        u = urlsplit(url)
    except ValueError:
        return None
    if u.scheme.lower() not in ("http", "https") or not u.netloc:
        return None
    return url


def url_key(url: str) -> str:
    """Matches one post logged twice: no fragment or tracking query (YouTube keeps its ?v=)."""
    u = urlsplit(url.strip())
    query = ""
    if u.path.rstrip("/") == "/watch":
        query = next((p for p in u.query.split("&") if p.startswith("v=")), "")
    host = u.netloc.lower().removeprefix("www.").removeprefix("m.")
    return urlunsplit(("https", host, u.path.rstrip("/"), query, ""))


class Store:
    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.clips_dir = self.dir / "clips"
        self.tmp_dir = self.dir / "tmp"
        for d in (self.dir, self.clips_dir, self.tmp_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.db_path = self.dir / "vault.db"
        con = sqlite3.connect(self.db_path)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
        finally:
            con.close()
        for leftover in self.tmp_dir.iterdir():  # uploads cut off by a restart
            if leftover.is_file():
                leftover.unlink(missing_ok=True)

    @contextmanager
    def db(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.db_path, timeout=30)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            if write:
                con.execute("BEGIN IMMEDIATE")  # take the write lock before reading what we'll change
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    # ------------------------------------------------------------------ files

    def clip_dir(self, clip_id: str) -> Path:
        return self.clips_dir / clip_id[:2] / clip_id

    def file_path(self, clip_id: str, kind: str) -> Path:
        return self.clip_dir(clip_id) / ("video.mp4" if kind == "video" else "cover.jpg")

    # ---------------------------------------------------------------- members

    def ensure_owner(self, key: str, name: str) -> None:
        """The owner signs in with VAULT_OWNER_KEY. Changing that variable changes the key
        (and signs the owner out everywhere)."""
        h = key_hash(key)
        with self.db(write=True) as con:
            owner = con.execute(
                "SELECT id, key_hash FROM members WHERE role = 'owner' AND removed_at IS NULL"
            ).fetchone()
            clash = con.execute("SELECT id FROM members WHERE key_hash = ?", (h,)).fetchone()
            if clash is not None and (owner is None or clash["id"] != owner["id"]):
                raise ValueError("VAULT_OWNER_KEY is the same as a member's key; pick a different one")
            if owner is None:
                con.execute(
                    "INSERT INTO members (id, name, role, key_hash, created_at) VALUES (?, ?, 'owner', ?, ?)",
                    (new_id(), name, h, now()),
                )
            elif owner["key_hash"] != h:
                con.execute("UPDATE members SET key_hash = ? WHERE id = ?", (h, owner["id"]))
                con.execute("DELETE FROM sessions WHERE member_id = ?", (owner["id"],))

    def member_by_key(self, key: str) -> sqlite3.Row | None:
        with self.db() as con:
            return con.execute(
                "SELECT * FROM members WHERE key_hash = ? AND removed_at IS NULL", (key_hash(key),)
            ).fetchone()

    def member_by_session(self, token: str) -> sqlite3.Row | None:
        with self.db() as con:
            return con.execute(
                "SELECT m.* FROM sessions s JOIN members m ON m.id = s.member_id "
                "WHERE s.token_hash = ? AND s.expires_at > ? AND m.removed_at IS NULL",
                (key_hash(token), now()),
            ).fetchone()

    def new_session(self, member_id: str) -> str:
        token = secrets.token_urlsafe(32)
        expires = iso(datetime.now(UTC) + timedelta(days=SESSION_DAYS))
        with self.db(write=True) as con:
            con.execute("DELETE FROM sessions WHERE expires_at <= ?", (now(),))
            con.execute(
                "INSERT INTO sessions (token_hash, member_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
                (key_hash(token), member_id, now(), expires),
            )
        return token

    def end_session(self, token: str) -> None:
        with self.db(write=True) as con:
            con.execute("DELETE FROM sessions WHERE token_hash = ?", (key_hash(token),))

    def touch(self, member_id: str) -> None:
        with self.db(write=True) as con:
            con.execute("UPDATE members SET last_seen_at = ? WHERE id = ?", (now(), member_id))

    def member(self, member_id: str) -> sqlite3.Row | None:
        with self.db() as con:
            return con.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()

    def names(self) -> dict[str, str]:
        with self.db() as con:
            rows = con.execute("SELECT id, name, removed_at FROM members").fetchall()
        return {r["id"]: r["name"] + (" (left)" if r["removed_at"] else "") for r in rows}

    def add_member(self, name: str) -> tuple[sqlite3.Row, str]:
        key, mid = new_key(), new_id()
        with self.db(write=True) as con:
            con.execute(
                "INSERT INTO members (id, name, role, key_hash, created_at) VALUES (?, ?, 'member', ?, ?)",
                (mid, name, key_hash(key), now()),
            )
            return con.execute("SELECT * FROM members WHERE id = ?", (mid,)).fetchone(), key

    def reset_key(self, member_id: str) -> str:
        key = new_key()
        with self.db(write=True) as con:
            con.execute("UPDATE members SET key_hash = ? WHERE id = ?", (key_hash(key), member_id))
            con.execute("DELETE FROM sessions WHERE member_id = ?", (member_id,))
        return key

    def remove_member(self, member_id: str) -> None:
        """Their key and sign-ins stop working; their clips and posts stay, credited to them."""
        with self.db(write=True) as con:
            con.execute("UPDATE members SET removed_at = ? WHERE id = ?", (now(), member_id))
            con.execute("DELETE FROM sessions WHERE member_id = ?", (member_id,))

    def rename(self, member_id: str, name: str) -> sqlite3.Row:
        with self.db(write=True) as con:
            con.execute("UPDATE members SET name = ? WHERE id = ?", (name, member_id))
            return con.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()

    def team(self) -> list[dict]:
        with self.db() as con:
            rows = con.execute(
                """
                SELECT m.id, m.name, m.role, m.created_at, m.last_seen_at,
                  (SELECT COUNT(*) FROM clips c WHERE c.member_id = m.id AND c.deleted_at IS NULL
                     AND c.video_sha256 IS NOT NULL) AS clips,
                  (SELECT COUNT(*) FROM clips c WHERE c.member_id = m.id AND c.deleted_at IS NULL
                     AND c.video_sha256 IS NOT NULL AND c.status = 'ready') AS ready,
                  (SELECT COUNT(*) FROM posts p WHERE p.member_id = m.id) AS posts,
                  (SELECT COALESCE(SUM(p.views), 0) FROM posts p WHERE p.member_id = m.id) AS views,
                  (SELECT COALESCE(SUM(p.payout_usd), 0) FROM posts p WHERE p.member_id = m.id) AS payout_usd
                FROM members m WHERE m.removed_at IS NULL
                ORDER BY m.role = 'owner' DESC, m.created_at
                """
            ).fetchall()
        return [dict(r) | {"payout_usd": round(r["payout_usd"], 2)} for r in rows]

    def storage(self) -> dict:
        with self.db() as con:
            used = con.execute(
                "SELECT COALESCE(SUM(video_bytes + cover_bytes), 0) FROM clips WHERE deleted_at IS NULL"
            ).fetchone()[0]
        disk = shutil.disk_usage(self.dir)
        return {"used_bytes": used, "free_bytes": disk.free, "disk_bytes": disk.total}

    # ------------------------------------------------------------------ clips

    def upsert_clip(self, member_id: str, origin: str, fields: dict, restore: bool = False) -> sqlite3.Row:
        """Create or update the clip this member's ClipForge knows as `origin`."""
        t = now()
        with self.db(write=True) as con:
            row = con.execute(
                "SELECT id, deleted_at FROM clips WHERE member_id = ? AND origin = ?", (member_id, origin)
            ).fetchone()
            values = [fields.get(k) for k in CLIP_FIELDS]
            if row is None:
                cid = new_id()
                con.execute(
                    f"INSERT INTO clips (id, member_id, origin, {', '.join(CLIP_FIELDS)}, created_at, updated_at) "
                    f"VALUES (?, ?, ?, {', '.join('?' for _ in CLIP_FIELDS)}, ?, ?)",
                    (cid, member_id, origin, *values, t, t),
                )
            else:
                if row["deleted_at"] and not restore:
                    raise Gone(origin)
                cid = row["id"]
                sets = ", ".join(f"{k} = ?" for k in CLIP_FIELDS)
                con.execute(
                    f"UPDATE clips SET {sets}, updated_at = ?, deleted_at = NULL WHERE id = ?",
                    (*values, t, cid),
                )
            return con.execute("SELECT * FROM clips WHERE id = ?", (cid,)).fetchone()

    def clip(self, clip_id: str) -> sqlite3.Row | None:
        with self.db() as con:
            return con.execute(
                "SELECT * FROM clips WHERE id = ? AND deleted_at IS NULL", (clip_id,)
            ).fetchone()

    def set_file(self, clip_id: str, kind: str, sha: str, size: int) -> bool:
        col = "video" if kind == "video" else "cover"
        with self.db(write=True) as con:
            cur = con.execute(
                f"UPDATE clips SET {col}_sha256 = ?, {col}_bytes = ?, version = version + 1, updated_at = ? "
                "WHERE id = ? AND deleted_at IS NULL",
                (sha, size, now(), clip_id),
            )
            return cur.rowcount == 1

    def delete_clip(self, clip_id: str) -> None:
        with self.db(write=True) as con:
            con.execute(
                "UPDATE clips SET deleted_at = ?, video_sha256 = NULL, video_bytes = 0, cover_sha256 = NULL, "
                "cover_bytes = 0, version = version + 1 WHERE id = ?",
                (now(), clip_id),
            )
        shutil.rmtree(self.clip_dir(clip_id), ignore_errors=True)

    def list_clips(
        self, *, view: str, member_id: str | None, q: str | None, sort: str, limit: int, offset: int
    ) -> tuple[list[sqlite3.Row], int, dict[str, int]]:
        """One page of clips (only ones whose video has arrived), the total, and per-tab counts."""
        base, args = ["c.deleted_at IS NULL", "c.video_sha256 IS NOT NULL"], []
        if member_id:
            base.append("c.member_id = ?")
            args.append(member_id)
        if q and q.strip():
            pat = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            base.append("(c.title LIKE ? ESCAPE '\\' OR c.campaign_title LIKE ? ESCAPE '\\')")
            args += [pat, pat]
        posted = "EXISTS (SELECT 1 FROM posts p WHERE p.clip_id = c.id)"
        views = {
            "ready": "c.status = 'ready'",
            "review": "c.status = 'needs_review'",
            "posted": posted,
            "all": "1 = 1",
        }
        order = "c.score DESC, c.created_at DESC" if sort == "score" else "c.created_at DESC, c.rowid DESC"
        where = " AND ".join([*base, views.get(view, views["all"])])
        with self.db() as con:
            counts = {
                k: con.execute(
                    f"SELECT COUNT(*) FROM clips c WHERE {' AND '.join([*base, cond])}", args
                ).fetchone()[0]
                for k, cond in views.items()
            }
            rows = con.execute(
                f"SELECT c.* FROM clips c WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?",
                [*args, limit, offset],
            ).fetchall()
        return rows, counts.get(view, counts["all"]), counts

    # ------------------------------------------------------------------ posts

    def posts_for(self, clip_ids: list[str]) -> dict[str, list[sqlite3.Row]]:
        out: dict[str, list[sqlite3.Row]] = {}
        if not clip_ids:
            return out
        with self.db() as con:
            for i in range(0, len(clip_ids), 500):
                part = clip_ids[i : i + 500]
                for r in con.execute(
                    f"SELECT * FROM posts WHERE clip_id IN ({', '.join('?' for _ in part)}) ORDER BY posted_at",
                    part,
                ):
                    out.setdefault(r["clip_id"], []).append(r)
        return out

    def post(self, post_id: str) -> sqlite3.Row | None:
        with self.db() as con:
            return con.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()

    def upsert_post(self, clip_id: str, member_id: str, d: dict) -> sqlite3.Row:
        """Log a post. The same link logged twice by one person is one post; a post synced from
        someone's ClipForge (`origin`) takes over a matching one they logged here by hand."""
        t = now()
        key = url_key(d["url"]) if d["url"] else ""
        with self.db(write=True) as con:
            row = None
            if d.get("origin"):
                row = con.execute(
                    "SELECT * FROM posts WHERE member_id = ? AND origin = ?", (member_id, d["origin"])
                ).fetchone()
            if row is None and key:
                row = con.execute(
                    "SELECT * FROM posts WHERE member_id = ? AND clip_id = ? AND origin IS NULL AND url_key = ?",
                    (member_id, clip_id, key),
                ).fetchone()
            if row is None and not key and not d.get("origin"):  # "I posted this" without a link yet
                row = con.execute(
                    "SELECT * FROM posts WHERE member_id = ? AND clip_id = ? AND origin IS NULL AND url = '' "
                    "AND platform = ?",
                    (member_id, clip_id, d["platform"]),
                ).fetchone()
            if row is None:
                pid = new_id()
                con.execute(
                    "INSERT INTO posts (id, clip_id, member_id, origin, platform, url, url_key, account, posted_at, "
                    "views, payout_usd, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        pid, clip_id, member_id, d.get("origin"), d["platform"], d["url"], key, d["account"],
                        d["posted_at"] or t, d["views"], d["payout_usd"], t, t,
                    ),
                )  # fmt: skip
            else:
                pid = row["id"]
                # numbers: a new value wins; a blank one keeps what's there (payout typed in later)
                views = d["views"] if d["views"] is not None else row["views"]
                payout = d["payout_usd"] if d["payout_usd"] is not None else row["payout_usd"]
                con.execute(
                    "UPDATE posts SET origin = COALESCE(?, origin), platform = ?, url = ?, url_key = ?, "
                    "account = ?, posted_at = ?, views = ?, payout_usd = ?, updated_at = ? WHERE id = ?",
                    (
                        d.get("origin"), d["platform"], d["url"] or row["url"], key or row["url_key"],
                        d["account"] or row["account"], d["posted_at"] or row["posted_at"], views, payout, t, pid,
                    ),
                )  # fmt: skip
            return con.execute("SELECT * FROM posts WHERE id = ?", (pid,)).fetchone()

    def update_post(self, post_id: str, fields: dict) -> sqlite3.Row:
        if "url" in fields:
            fields["url_key"] = url_key(fields["url"]) if fields["url"] else ""
        allowed = ("platform", "url", "url_key", "account", "posted_at", "views", "payout_usd")
        sets = {k: v for k, v in fields.items() if k in allowed}
        with self.db(write=True) as con:
            if sets:
                con.execute(
                    f"UPDATE posts SET {', '.join(f'{k} = ?' for k in sets)}, updated_at = ? WHERE id = ?",
                    (*sets.values(), now(), post_id),
                )
            return con.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()

    def delete_post(self, post_id: str) -> None:
        with self.db(write=True) as con:
            con.execute("DELETE FROM posts WHERE id = ?", (post_id,))

    def member_posts(self, member_id: str) -> list[sqlite3.Row]:
        with self.db() as con:
            return con.execute(
                "SELECT p.*, c.origin AS clip_origin, c.member_id AS clip_member_id FROM posts p "
                "JOIN clips c ON c.id = p.clip_id WHERE p.member_id = ? ORDER BY p.created_at",
                (member_id,),
            ).fetchall()
