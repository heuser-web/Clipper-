"""SQLAlchemy models. SQLite now; set CLIPFORGE_DATABASE_URL for Postgres.

The source workspace on disk stays the source of truth for media and artifacts.
The database holds what must be queried or changed by people: jobs and review status.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from sqlalchemy import JSON, DateTime, String, create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from .config import Settings
from .models import utcnow


class Base(DeclarativeBase):
    pass


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # process | rerender
    status: Mapped[str] = mapped_column(
        String(16), default="queued", index=True
    )  # queued|running|done|failed
    stage: Mapped[str | None] = mapped_column(String(32), default=None)
    input_kind: Mapped[str | None] = mapped_column(String(8), default=None)  # url | file
    input: Mapped[str | None] = mapped_column(String(2048), default=None)
    label: Mapped[str] = mapped_column(String(512), default="")
    source_id: Mapped[str | None] = mapped_column(String(64), default=None, index=True)
    clip_id: Mapped[str | None] = mapped_column(String(64), default=None)
    params: Mapped[dict] = mapped_column(JSON, default=dict)  # rights, creator, clip settings
    error: Mapped[str | None] = mapped_column(String(4000), default=None)
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Clip(Base):
    __tablename__ = "clips"
    source_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    clip_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="pending_review", index=True)
    score: Mapped[float] = mapped_column(default=0.0, index=True)
    rank: Mapped[int] = mapped_column(default=0)
    version: Mapped[str] = mapped_column(String(16), default="")  # changes on every re-render
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Post(Base):
    """One place a clip was posted, and what it earned. Views/payout are typed in or refreshed."""

    __tablename__ = "posts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    clip_id: Mapped[str] = mapped_column(String(64), index=True)
    platform: Mapped[str] = mapped_column(String(16))  # tiktok | instagram | youtube | other
    url: Mapped[str] = mapped_column(String(2048))
    account: Mapped[str] = mapped_column(String(128), default="")
    variant: Mapped[str] = mapped_column(String(32), default="")  # "" = main hook, "hook2" = a variant
    campaign_url: Mapped[str | None] = mapped_column(String(2048), default=None, index=True)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    views: Mapped[int | None] = mapped_column(default=None)
    views_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    payout_usd: Mapped[float | None] = mapped_column(default=None)
    note: Mapped[str] = mapped_column(String(1000), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Engagement, typed in from each app's analytics (optional; the coach uses what it gets).
    likes: Mapped[int | None] = mapped_column(default=None)
    comments: Mapped[int | None] = mapped_column(default=None)
    shares: Mapped[int | None] = mapped_column(default=None)
    saves: Mapped[int | None] = mapped_column(default=None)
    avg_watch_s: Mapped[float | None] = mapped_column(default=None)  # average watch time
    completion_pct: Mapped[float | None] = mapped_column(default=None)  # % who watched to the end
    caption_variant: Mapped[str] = mapped_column(String(16), default="")  # "" main caption, "alt"
    hashtags: Mapped[list | None] = mapped_column(JSON, default=None)  # tags used, snapshot at logging


class VaultItem(Base):
    """What this computer has sent to a shared vault (docs/VAULT.md), so it only sends changes."""

    __tablename__ = "vault_items"
    vault: Mapped[str] = mapped_column(String(512), primary_key=True)  # the vault's address
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)  # clip | post
    local_id: Mapped[str] = mapped_column(String(160), primary_key=True)  # "source/clip" or a post id
    remote_id: Mapped[str | None] = mapped_column(String(64), default=None)
    state: Mapped[str] = mapped_column(String(16), default="done")  # done | error | deleted
    error: Mapped[str | None] = mapped_column(String(1000), default=None)
    sig: Mapped[str | None] = mapped_column(String(64), default=None)  # what the local files looked like
    meta_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    video_sha: Mapped[str | None] = mapped_column(String(64), default=None)
    cover_sha: Mapped[str | None] = mapped_column(String(64), default=None)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def make_sessions(settings: Settings) -> sessionmaker[Session]:
    url = settings.resolved_database_url()
    sqlite = url.startswith("sqlite")
    if sqlite and url.startswith("sqlite:///"):
        Path(url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30} if sqlite else {})
    if sqlite:

        @event.listens_for(engine, "connect")
        def _pragmas(conn, _record):
            conn.execute("PRAGMA journal_mode=WAL")  # API reads while the worker writes

    Base.metadata.create_all(engine)  # creates new tables (e.g. posts)
    add_missing_columns(engine)
    return sessionmaker(engine, expire_on_commit=False)


def add_missing_columns(engine) -> list[str]:
    """Add columns that the models have and an older database doesn't (nullable/defaulted only).

    Enough for additive changes without Alembic. Returns the "table.column" names added."""
    added: list[str] = []
    insp = inspect(engine)
    for table in Base.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have:
                continue
            ddl = col.type.compile(dialect=engine.dialect)
            default = ""
            if col.default is not None and getattr(col.default, "is_scalar", False):
                v = col.default.arg
                default = f" DEFAULT '{v}'" if isinstance(v, str) else f" DEFAULT {v}"
            with engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN "{col.name}" {ddl}{default}'))
            added.append(f"{table.name}.{col.name}")
    return added
