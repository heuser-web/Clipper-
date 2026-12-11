"""Earnings: where each clip was posted, how many views it got, what it paid, and what that
says about your account's reach.

Views can be typed in, or refreshed from the public post page with yt-dlp (works for public
TikTok and YouTube posts; Instagram usually needs a login, so type those in). Payouts come
from the marketplace dashboard and are typed in.

The campaign scout estimates $/clip from *other* clippers' results. Once you have a few posts
on scouted campaigns, `measured_view_factor` compares your views with each campaign's typical
clip and gives the ratio the scout should use instead of a guess.
"""

from __future__ import annotations

import logging
import math
import statistics
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

from .config import Settings
from .db import Post
from .errors import ClipForgeError

log = logging.getLogger(__name__)

MATURE_AFTER = timedelta(days=3)  # most short-form views arrive in the first few days
MIN_POSTS_FOR_FACTOR = 3
SHRINK_POSTS = 5  # pseudo-posts pulling a small sample toward 1.0


def platform_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if "tiktok" in host:
        return "tiktok"
    if "instagram" in host:
        return "instagram"
    if "youtube" in host or host == "youtu.be":
        return "youtube"
    return "other"


def fetch_views(url: str) -> int:
    """Current view count of a public post, read with yt-dlp (no download)."""
    import yt_dlp

    opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": 20,
        "noplaylist": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # yt-dlp raises many types; all mean "couldn't read it"
        msg = str(e).splitlines()[0][:300] if str(e) else type(e).__name__
        raise ClipForgeError(f"couldn't read views from {platform_of(url)}: {msg}") from e
    views = (info or {}).get("view_count")
    if views is None:
        raise ClipForgeError(
            "the post page doesn't show a view count (private, or needs a login); type it in"
        )
    return int(views)


def post_json(p: Post) -> dict:
    return {
        "id": p.id, "source_id": p.source_id, "clip_id": p.clip_id, "platform": p.platform, "url": p.url,
        "account": p.account, "variant": p.variant, "campaign_url": p.campaign_url, "posted_at": p.posted_at,
        "views": p.views, "views_checked_at": p.views_checked_at, "payout_usd": p.payout_usd, "note": p.note,
        "likes": p.likes, "comments": p.comments, "shares": p.shares, "saves": p.saves,
        "avg_watch_s": p.avg_watch_s, "completion_pct": p.completion_pct,
        "caption_variant": p.caption_variant or "", "hashtags": p.hashtags or [],
    }  # fmt: skip


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def summary(rows: list[Post]) -> dict:
    """Totals, plus breakdowns by month, platform and campaign."""

    def bucket() -> dict:
        return {"posts": 0, "views": 0, "payout_usd": 0.0, "with_views": 0}

    def add(b: dict, p: Post) -> None:
        b["posts"] += 1
        if p.views is not None:
            b["views"] += p.views
            b["with_views"] += 1
        b["payout_usd"] = round(b["payout_usd"] + (p.payout_usd or 0.0), 2)

    total = bucket()
    by_month: dict[str, dict] = defaultdict(bucket)
    by_platform: dict[str, dict] = defaultdict(bucket)
    by_campaign: dict[str, dict] = defaultdict(bucket)
    for p in rows:
        add(total, p)
        add(by_month[_aware(p.posted_at).strftime("%Y-%m")], p)
        add(by_platform[p.platform], p)
        add(by_campaign[p.campaign_url or ""], p)
    for b in (total, *by_month.values(), *by_platform.values(), *by_campaign.values()):
        b["views_per_post"] = round(b["views"] / b["with_views"]) if b["with_views"] else None
        b["usd_per_1k_views"] = round(b["payout_usd"] / b["views"] * 1000, 3) if b["views"] else None
    return {
        "total": total,
        "by_month": [{"month": k, **v} for k, v in sorted(by_month.items(), reverse=True)],
        "by_platform": [{"platform": k, **v} for k, v in sorted(by_platform.items())],
        "by_campaign": [{"campaign_url": k or None, **v} for k, v in by_campaign.items()],
    }


def _key(url: str) -> str:
    return url.strip().rstrip("/").split("?")[0].lower()


def campaign_median_views(c) -> float | None:
    """Typical (median) views per clip on a campaign, from its published totals."""
    from .scout.scoring import DEFAULT_SIGMA, fit_sigma

    n = c.approved_clips or 0
    if not (c.total_views and n >= 10):
        return None
    mean = c.total_views / n
    top = max((t.views for t in c.top_clips), default=0)
    sigma = (fit_sigma(mean, top, n) if top else None) or DEFAULT_SIGMA
    return mean / math.exp(sigma * sigma / 2)


def measured_view_factor(settings: Settings, rows: list[Post], now: datetime | None = None) -> dict | None:
    """Your views vs. each campaign's typical clip, as one factor. None until there's enough data.

    Uses posts that are at least 3 days old, have a view count, and belong to a campaign in the
    latest scout report with enough published data. The ratio is a geometric mean (view counts
    are heavy-tailed), shrunk toward 1.0 while the sample is small.
    """
    from .scout.run import load_latest

    now = now or datetime.now(UTC)
    report = load_latest(settings)
    index = {_key(s.campaign.url): s.campaign for s in ((report.ranked + report.unproven) if report else [])}
    logs, campaigns = [], set()
    medians: dict[str, float | None] = {}
    for p in rows:
        if p.views is None or not p.campaign_url or now - _aware(p.posted_at) < MATURE_AFTER:
            continue
        k = _key(p.campaign_url)
        if k not in medians:
            camp = index.get(k)
            medians[k] = campaign_median_views(camp) if camp else None
        med = medians[k]
        if not med:
            continue
        logs.append(math.log(max(p.views, 1)) - math.log(med))
        campaigns.add(p.campaign_url)
    if len(logs) < MIN_POSTS_FOR_FACTOR:
        return {"factor": None, "posts": len(logs), "needed": MIN_POSTS_FOR_FACTOR}
    raw = statistics.fmean(logs)
    w = len(logs) / (len(logs) + SHRINK_POSTS)
    factor = min(max(math.exp(w * raw), 0.02), 5.0)
    return {
        "factor": round(factor, 3),
        "raw": round(math.exp(raw), 3),
        "posts": len(logs),
        "campaigns": len(campaigns),
    }


def effective_view_factor(settings: Settings, sessions=None) -> tuple[float, str]:
    """The factor the scout should use, and where it came from ("measured" or "setting")."""
    if settings.scout_view_factor_auto:
        try:
            from sqlalchemy import select

            from .db import make_sessions

            url = settings.resolved_database_url()
            if (
                sessions is None
                and url.startswith("sqlite:///")
                and not Path(url.removeprefix("sqlite:///")).exists()
            ):
                return settings.scout_view_factor, "setting"  # no dashboard database yet: nothing logged
            sessions = sessions or make_sessions(settings)
            with sessions() as db:
                rows = list(db.scalars(select(Post)))
            m = measured_view_factor(settings, rows)
            if m and m.get("factor"):
                return m["factor"], "measured"
        except Exception as e:  # never let the ledger break the scout
            log.warning("measured view factor unavailable: %s", e)
    return settings.scout_view_factor, "setting"
