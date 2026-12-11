"""Posting coach: when to post each clip, with which caption and hashtags, and what's working.

How it decides, in order of evidence:

1. **A prior from published studies.** Posting-time studies (Buffer, Sprout Social, Metricool,
   Hootsuite, Virlo; see docs/RESEARCH.md) disagree on exact slots, so the prior is a blend:
   an audience-activity curve plus a bump for each study's top slots, shifted by the niche's
   audience (niches.py). It is a starting point, labelled as such.
2. **Your own posts.** Every logged post with a view count (3+ days old) becomes a residual:
   log(views) minus your typical log(views) on that platform. Residuals are pooled by weekday
   and 3-hour block and shrunk toward the prior (empirical Bayes), so one lucky post can't move
   the schedule much, while a consistent pattern takes over as it accumulates.
3. **Insights** compare groups of your posts (length, hook type, caption question, hashtag
   count, time of day, platform...) with the same shrinkage, and say how sure they are.
4. **The clip picker learns too.** Once 8+ posts have views, the rubric dimensions that track
   your views get more weight (data/coach/weights.json, read by the highlight stage).

Predicted views use your typical views per platform (or a campaign's typical clip times your
reach factor, or a new-account default), scaled by the clip's score and the slot's lift. They
are estimates for ranking, not promises.
"""

from __future__ import annotations

import logging
import math
import os
import re
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from . import niches
from .config import Settings
from .db import Post
from .models import RUBRIC_KEYS, ClipRecord
from .pipeline.scoring import RESEARCH_WEIGHTS
from .workspace import write_json

log = logging.getLogger(__name__)

PLATFORMS = ("tiktok", "instagram", "youtube")
PLATFORM_LABEL = {"tiktok": "TikTok", "instagram": "Instagram Reels", "youtube": "YouTube Shorts"}
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MATURE_AFTER = timedelta(days=3)  # most short-form views arrive in the first few days
SLOT_SHRINK = 3.0  # pseudo-posts pulling a time block toward the prior
GROUP_SHRINK = 4.0  # pseudo-posts pulling an insight group toward "no difference"
MIN_POSTS_TO_LEARN_WEIGHTS = 8
# Cold-start typical views for a new account (Buffer's 11M-post TikTok study: the median post
# gets ~500 views whatever the posting frequency). Replaced by your own median once you log posts.
COLD_MEDIAN_VIEWS = {"tiktok": 500.0, "instagram": 350.0, "youtube": 300.0}
VIEW_SIGMA = 1.4  # spread of log(views) for one post; short-form views are very heavy-tailed
SCORE_BETA = 0.35 / 15  # log-views per final-score point before your data says otherwise
# A slot a day later is worth this much less: clips earn most in their first week and campaign
# budgets run down, so a slightly better slot on Sunday shouldn't hold a clip back from tonight.
URGENCY_PER_DAY = 0.92

# Relative share of people scrolling at each local hour (0-23).
ACTIVITY = (
    0.42, 0.30, 0.22, 0.18, 0.17, 0.22, 0.36, 0.52, 0.62, 0.70, 0.75, 0.80,
    0.86, 0.86, 0.86, 0.90, 0.95, 0.98, 1.00, 1.00, 1.00, 0.95, 0.80, 0.60,
)  # fmt: skip

_ALL = niches.ALL_DAYS
_WD = niches.WEEKDAYS
_WE = niches.WEEKEND
# Each study's top slots, as (days, hour, weight, width in hours). Weights reflect sample size.
STUDY_BUMPS: dict[str, tuple[niches.Bump, ...]] = {
    "tiktok": (
        ((6,), 9, 0.55, 1.5),
        ((0,), 13, 0.4, 1.5),
        ((6,), 13, 0.4, 1.5),
        ((5,), 17, 0.45, 2.0),  # Buffer 7.1M
        ((1, 2, 3), 16, 0.45, 2.0),  # Sprout Social: Tue-Thu 2-6 pm
        (_ALL, 16, 0.3, 1.5),  # Virlo 1.29M: 4 pm ET
        (_ALL, 20, 0.4, 1.5),
        ((6,), 20, 0.25, 1.5),  # Metricool 2.3M: ~8 pm, Sunday peak
        ((1,), 22, 0.2, 1.5),  # PostEverywhere: Tue 9 pm-midnight
        ((3,), 10, 0.15, 1.5),
        ((5,), 12, 0.15, 1.5),  # Hootsuite 2025
    ),
    "instagram": (
        ((3,), 9, 0.45, 1.5),
        ((2,), 12, 0.45, 1.5),
        ((2,), 18, 0.45, 1.5),  # Buffer 9.6M
        (_ALL, 19, 0.35, 2.0),  # Reels: evenings from 6 pm (Buffer)
        ((0,), 15, 0.2, 1.5),
        ((1,), 16, 0.25, 3.0),
        ((2,), 16, 0.25, 4.0),
        ((3,), 13, 0.2, 1.0),  # Sprout
        ((2, 3), 20, 0.25, 1.5),
    ),
    "youtube": (
        ((4,), 16, 0.55, 1.5),  # Buffer: Friday 4 pm for Shorts
        ((1, 2, 3), 16, 0.4, 2.0),  # Tue-Thu 2-6 pm
        (_WD, 20, 0.35, 1.0),  # weekday 7-9 pm, 8 pm peak
        (_WE, 11, 0.25, 2.0),
    ),
}
STUDY_SOURCES = [
    {"name": "Buffer", "detail": "7.1M TikTok, 9.6M Instagram, 52M cross-platform posts", "url": "https://buffer.com/resources/best-time-to-post-social-media/"},
    {"name": "Sprout Social", "detail": "~2B engagements; weekday afternoons", "url": "https://sproutsocial.com/insights/best-time-to-post-on-tiktok/"},
    {"name": "Metricool", "detail": "2.3M TikTok posts from 92k accounts", "url": "https://metricool.com/tiktok-trends/"},
    {"name": "Virlo", "detail": "1.29M US TikTok videos", "url": "https://virlo.ai/data/best-time-to-post-on-tiktok"},
]  # fmt: skip


# --------------------------------------------------------------------------- time zone


def local_tz(settings: Settings) -> tzinfo:
    if settings.coach_timezone:
        try:
            return ZoneInfo(settings.coach_timezone)
        except Exception:
            log.warning("unknown CLIPFORGE_COACH_TIMEZONE %r; using this computer's", settings.coach_timezone)
    target = os.path.realpath("/etc/localtime")
    if "zoneinfo/" in target:
        try:
            return ZoneInfo(target.split("zoneinfo/", 1)[1])
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo or UTC


def tz_name(tz: tzinfo) -> str:
    return getattr(tz, "key", None) or datetime.now(tz).tzname() or "local"


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# --------------------------------------------------------------------------- priors


def prior_matrix(platform: str, niche_id: str | None = None) -> list[list[float]]:
    """7x24 multiplicative lift for posting at (weekday, hour), mean 1.0 over the week."""
    bumps = [*STUDY_BUMPS.get(platform, STUDY_BUMPS["tiktok"]), *niches.get_niche(niche_id).bumps]
    m = []
    for d in range(7):
        row = []
        for h in range(24):
            b = sum(w * math.exp(-0.5 * ((h - bh) / width) ** 2) for days, bh, w, width in bumps if d in days)
            row.append(ACTIVITY[h] * (1.0 + b))
        m.append(row)
    mean = sum(map(sum, m)) / (7 * 24)
    return [[round(v / mean, 4) for v in row] for row in m]


# --------------------------------------------------------------------------- your posts


@dataclass
class Obs:
    """One mature post with views, joined with what we know about its clip."""

    post: Post
    platform: str
    views: int
    resid: float  # log(views) - your typical log(views) on this platform
    local: datetime
    clip: ClipRecord | None
    kit_caption: str
    hashtags: list[str]
    niche: str | None


def _baselines(posts: list[Post]) -> dict[str, float]:
    """Typical log(views) per platform (median), falling back to all platforms, then cold start."""
    by: dict[str, list[float]] = defaultdict(list)
    for p in posts:
        by[p.platform].append(math.log(max(p.views or 0, 1)))
    everyone = [v for vs in by.values() for v in vs]
    out = {}
    for plat in {*PLATFORMS, *by}:
        vs = by.get(plat, [])
        if len(vs) >= 3:
            out[plat] = statistics.median(vs)
        elif len(everyone) >= 3:
            out[plat] = statistics.median(everyone)
        else:
            out[plat] = math.log(COLD_MEDIAN_VIEWS.get(plat, 400.0))
    return out


def observations(
    settings: Settings,
    posts: list[Post],
    clips: dict[tuple[str, str], ClipRecord],
    now: datetime | None = None,
) -> tuple[list[Obs], dict[str, float]]:
    from .pipeline.metadata import load_kit
    from .workspace import SourceWorkspace

    now = now or datetime.now(UTC)
    tz = local_tz(settings)
    mature = [p for p in posts if p.views is not None and now - _aware(p.posted_at) >= MATURE_AFTER]
    base = _baselines(mature)
    kits: dict[tuple[str, str], object] = {}
    obs = []
    for p in mature:
        key = (p.source_id, p.clip_id)
        if key not in kits:
            kits[key] = load_kit(SourceWorkspace(settings.sources_dir, p.source_id), p.clip_id)
        kit = kits[key]
        kp = kit.posts.get(p.platform) if kit is not None else None  # type: ignore[attr-defined]
        caption = ""
        if kp is not None:
            caption = (
                kp.alternatives[0] if p.caption_variant == "alt" and kp.alternatives else kp.caption
            ) or ""
        tags = list(p.hashtags or (kp.hashtags if kp is not None else []))
        obs.append(
            Obs(
                post=p, platform=p.platform, views=int(p.views or 0),
                resid=math.log(max(p.views or 0, 1)) - base.get(p.platform, base.get("tiktok", 6.2)),
                local=_aware(p.posted_at).astimezone(tz), clip=clips.get(key), kit_caption=caption,
                hashtags=[t.lower() for t in tags],
                niche=SourceWorkspace(settings.sources_dir, p.source_id).niche(),
            )
        )  # fmt: skip
    return obs, base


def personal_matrix(platform: str, niche_id: str | None, obs: list[Obs]) -> tuple[list[list[float]], int]:
    """The prior, moved toward your results per (weekday, 3-hour block). Returns (matrix, posts used)."""
    prior = prior_matrix(platform, niche_id)
    mine = [o for o in obs if o.platform == platform]
    if not mine:
        return prior, 0
    sums: dict[tuple[int, int], list[float]] = defaultdict(list)
    for o in mine:
        sums[(o.local.weekday(), o.local.hour // 3)].append(o.resid)
    out = [row[:] for row in prior]
    for (d, blk), rs in sums.items():
        n = len(rs)
        hours = range(blk * 3, blk * 3 + 3)
        prior_block = math.log(sum(prior[d][h] for h in hours) / 3)
        # your residuals are relative to your own typical post, the prior to the week's mean slot
        delta = (n / (n + SLOT_SHRINK)) * (statistics.fmean(rs) - prior_block)
        for h in hours:
            out[d][h] = round(prior[d][h] * math.exp(delta), 4)
    mean = sum(map(sum, out)) / (7 * 24)
    return [[round(v / mean, 4) for v in row] for row in out], len(mine)


def confidence_label(n: int) -> str:
    if n >= 20:
        return "your data"
    if n >= 5:
        return "early signal from your posts"
    return "research averages (log posts to personalise)"


# --------------------------------------------------------------------------- slots and schedule


def upcoming_slots(
    matrix: list[list[float]],
    tz: tzinfo,
    *,
    now: datetime | None = None,
    days: int = 7,
    per_day: int = 2,
    min_gap_h: float = 3.0,
    taken: list[datetime] | None = None,
) -> list[dict]:
    """Best upcoming posting times (on the hour), best first, respecting a daily cap and gap."""
    now = (now or datetime.now(UTC)).astimezone(tz)
    start = (now + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    cands = []
    for i in range(days * 24):
        t = start + timedelta(hours=i)
        lift = matrix[t.weekday()][t.hour]
        cands.append((lift * URGENCY_PER_DAY ** (i / 24), lift, t))
    cands.sort(key=lambda x: (-x[0], x[2]))
    chosen: list[datetime] = list(taken or [])
    out = []
    for _rank, lift, t in cands:
        same_day = [c for c in chosen if c.astimezone(tz).date() == t.date()]
        if len(same_day) >= per_day:
            continue
        if any(abs((c - t).total_seconds()) < min_gap_h * 3600 for c in chosen):
            continue
        chosen.append(t)
        out.append(
            {
                "at": t.isoformat(),
                "label": f"{DAYS[t.weekday()]} {t:%-I %p}".replace(" 0", " "),
                "lift": round(lift, 3),
            }
        )
    return out


def predicted_views(base_log: float, final_score: float, lift: float, beta: float = SCORE_BETA) -> float:
    """Median predicted views for one post: your typical post, scaled by clip score and slot."""
    return math.exp(base_log + beta * (final_score - 60.0)) * lift


def expected_payout(campaign, views_median: float) -> dict | None:
    """Expected $ and P(paid) for a post with this median view estimate on a scouted campaign."""
    if campaign is None or not campaign.cpm_usd:
        return None
    from .scout.scoring import lognormal_payout

    ev, p_paid = lognormal_payout(
        views_median, VIEW_SIGMA, campaign.cpm_usd, campaign.threshold_views, campaign.max_payout_usd
    )
    return {"usd": round(ev, 2), "p_paid": round(p_paid, 3), "cpm": campaign.cpm_usd}


def originality(rec: ClipRecord, kit) -> dict:
    """What makes this clip yours, not a re-upload. TikTok keeps unoriginal re-uploads off the
    For You feed; YouTube and Instagram also limit reach for reposted content."""
    r = rec.render
    fp = r.get("fingerprint", {})
    checks = [
        ("hook", "On-screen hook in the first seconds", fp.get("hook") is not None),
        ("captions", "Animated word-by-word captions", (r.get("caption_pages") or 0) > 0),
        ("zooms", "Punch-in zooms (camera movement)", (r.get("zooms") or 0) > 0),
        ("tight", "Pauses and filler cut", (r.get("removed_s") or 0) > 0.3),
        ("frame", "Reframed for vertical (face tracking or layout)", r.get("layout") in ("face", "letterbox", "stacked")),
        ("text", "Your own caption text", kit is not None and kit.generated_by in ("llm", "edited")),
    ]  # fmt: skip
    done = sum(1 for _i, _l, ok in checks if ok)
    return {
        "score": done,
        "of": len(checks),
        "checks": [{"id": i, "label": label, "ok": ok} for i, label, ok in checks],
        "verdict": "strong" if done >= 5 else "ok" if done >= 4 else "weak",
    }


# --------------------------------------------------------------------------- insights


def _hook_type(text: str) -> str:
    t = text.strip()
    if t.endswith("?"):
        return "question"
    if re.search(r"\d|\$|%", t):
        return "number"
    if re.match(r"(?i)^(stop|never|don'?t|why|how|this|you)\b", t):
        return "direct"
    return "statement"


def _daypart(h: int) -> str:
    if 5 <= h < 11:
        return "morning (5-11)"
    if 11 <= h < 15:
        return "midday (11-3)"
    if 15 <= h < 18:
        return "afternoon (3-6)"
    if 18 <= h < 22:
        return "evening (6-10)"
    return "late night (10-5)"


def _length_bucket(s: float) -> str:
    return "under 25 s" if s < 25 else "25-40 s" if s < 40 else "40-60 s" if s < 60 else "over 60 s"


GROUPS = {
    "length": ("Clip length", lambda o: _length_bucket(float(o.clip.render.get("duration_s") or o.clip.candidate.duration)) if o.clip else None),
    "hook": ("Hook type", lambda o: _hook_type(o.clip.candidate.hook_line) if o.clip else None),
    "question": ("Caption ends with a question", lambda o: ("yes" if o.kit_caption.rstrip().endswith("?") else "no") if o.kit_caption else None),
    "tags": ("Hashtags used", lambda o: "0-2" if len(o.hashtags) <= 2 else "3-4" if len(o.hashtags) <= 4 else "5+"),
    "daypart": ("Time of day", lambda o: _daypart(o.local.hour)),
    "weekend": ("Day", lambda o: "weekend" if o.local.weekday() >= 5 else "weekday"),
    "variant": ("Hook version", lambda o: o.post.variant or "main hook"),
    "caption": ("Caption version", lambda o: "alternative" if o.post.caption_variant == "alt" else "main"),
    "niche": ("Niche", lambda o: niches.get_niche(o.niche).label if o.niche else None),
    "zooms": ("Punch-in zooms", lambda o: ("on" if (o.clip.render.get("zooms") or 0) > 0 else "off") if o.clip else None),
}  # fmt: skip


def _group_stats(obs: list[Obs], key) -> list[dict]:
    by: dict[str, list[float]] = defaultdict(list)
    for o in obs:
        try:
            k = key(o)
        except Exception:
            k = None
        if k is not None:
            by[k].append(o.resid)
    if len(by) < 2:
        return []
    overall = statistics.fmean([r for rs in by.values() for r in rs])
    sd = statistics.pstdev([r for rs in by.values() for r in rs]) or 1.0
    out = []
    for level, rs in by.items():
        n = len(rs)
        diff = statistics.fmean(rs) - overall
        shrunk = diff * n / (n + GROUP_SHRINK)
        se = sd / math.sqrt(n)
        z = abs(diff) / se if se else 0.0
        out.append({"level": level, "n": n, "lift": round(math.exp(shrunk), 3), "z": round(z, 2)})
    return sorted(out, key=lambda x: -x["lift"])


def _strength(z: float, n: int) -> str:
    if z >= 2.0 and n >= 8:
        return "strong"
    if z >= 1.3 and n >= 4:
        return "medium"
    return "weak"


def insights(obs: list[Obs]) -> list[dict]:
    """Plain-language findings, strongest first. Only groups with 3+ posts and a 20%+ gap."""
    out = []
    for gid, (label, key) in GROUPS.items():
        stats = _group_stats(obs, key)
        for s in stats:
            if s["n"] < 3 or abs(math.log(s["lift"])) < math.log(1.2):
                continue
            more = s["lift"] >= 1
            out.append(
                {
                    "group": gid, "label": label, "level": s["level"], "n": s["n"], "lift": s["lift"],
                    "confidence": _strength(s["z"], s["n"]),
                    "text": (
                        f"{label}: {s['level']} gets {s['lift']:.1f}x your typical views ({s['n']} posts)"
                        if more else
                        f"{label}: {s['level']} gets {1 / s['lift']:.1f}x fewer views than your typical post ({s['n']} posts)"
                    ),
                }
            )  # fmt: skip
    rank = {"strong": 0, "medium": 1, "weak": 2}
    return sorted(out, key=lambda x: (rank[x["confidence"]], -abs(math.log(x["lift"]))))[:12]


def hashtag_stats(obs: list[Obs]) -> list[dict]:
    """Per-tag lift (shrunk), tags used on 2+ posts."""
    by: dict[str, list[float]] = defaultdict(list)
    for o in obs:
        for t in set(o.hashtags):
            by[t].append(o.resid)
    out = []
    for tag, rs in by.items():
        if len(rs) < 2:
            continue
        n = len(rs)
        lift = math.exp(statistics.fmean(rs) * n / (n + GROUP_SHRINK))
        out.append(
            {
                "tag": tag,
                "n": n,
                "lift": round(lift, 3),
                "verdict": "keep" if lift >= 1.1 else "drop" if lift <= 0.75 else "neutral",
            }
        )
    return sorted(out, key=lambda x: -x["lift"])


def engagement_summary(posts: list[Post]) -> dict:
    """Averages of the engagement numbers you've typed in (rates per view)."""

    def rate(attr: str) -> float | None:
        xs = [getattr(p, attr) / p.views for p in posts if getattr(p, attr) is not None and p.views]
        return round(statistics.fmean(xs), 4) if xs else None

    comp = [p.completion_pct for p in posts if p.completion_pct is not None]
    watch = [p.avg_watch_s for p in posts if p.avg_watch_s is not None]
    return {
        "completion_pct": round(statistics.fmean(comp), 1) if comp else None,
        "avg_watch_s": round(statistics.fmean(watch), 1) if watch else None,
        "share_rate": rate("shares"),
        "comment_rate": rate("comments"),
        "save_rate": rate("saves"),
        "like_rate": rate("likes"),
        "posts_with_engagement": sum(1 for p in posts if any(getattr(p, a) is not None for a in ("likes", "shares", "completion_pct"))),
    }  # fmt: skip


# --------------------------------------------------------------------------- learning the rubric


def learn_weights(settings: Settings, obs: list[Obs]) -> dict:
    """Shift rubric weights toward the dimensions that track your views, and save them.

    weight_k = prior_k * exp(eta * corr_k), eta growing with the sample (n / (n + 20)), then
    normalised. With few posts this stays at the research weights."""
    rows = [o for o in obs if o.clip is not None]
    n = len(rows)
    result = {
        "active": False,
        "n": n,
        "weights": dict(RESEARCH_WEIGHTS),
        "correlations": {},
        "score_beta": SCORE_BETA,
    }
    if n >= 3:
        xs = [o.clip.candidate.final_score for o in rows]  # type: ignore[union-attr]
        ys = [o.resid for o in rows]
        if statistics.pstdev(xs) > 1:
            slope = statistics.covariance(xs, ys) / statistics.variance(xs)
            w = n / (n + 10)
            result["score_beta"] = round(max(0.0, (1 - w) * SCORE_BETA + w * slope), 5)
    if n >= MIN_POSTS_TO_LEARN_WEIGHTS:
        eta = 1.5 * n / (n + 20)
        ys = [o.resid for o in rows]
        new = {}
        for k in RUBRIC_KEYS:
            xs = [float(getattr(o.clip.candidate.score_breakdown, k, 0.0)) for o in rows]  # type: ignore[union-attr]
            corr = 0.0
            if statistics.pstdev(xs) > 0 and statistics.pstdev(ys) > 0:
                corr = statistics.correlation(xs, ys)
            result["correlations"][k] = round(corr, 3)
            new[k] = RESEARCH_WEIGHTS.get(k, 0.05) * math.exp(eta * corr)
        total = sum(new.values())
        result["weights"] = {k: round(v / total, 4) for k, v in new.items()}
        result["active"] = True
    result["updated_at"] = datetime.now(UTC).isoformat()
    write_json(settings.data_dir / "coach" / "weights.json", result)
    return result


# --------------------------------------------------------------------------- the plan


def clip_platforms(brief, settings: Settings) -> list[str]:
    from .campaigns import posting_platforms

    return [p for p in posting_platforms(brief, settings.post_platforms) if p in PLATFORMS]


def build_plan(
    settings: Settings,
    items: list[dict],
    posts: list[Post],
    obs: list[Obs],
    base: dict[str, float],
    *,
    beta: float = SCORE_BETA,
    now: datetime | None = None,
) -> list[dict]:
    """Assign approved clips to the best open slots, best clip first, per platform.

    items: [{key, rec, kit, platforms, niche, campaign, median_views (campaign typical or None), view_factor}]"""
    tz = local_tz(settings)
    now = now or datetime.now(UTC)
    posted = {(p.source_id, p.clip_id, p.platform) for p in posts}
    taken: dict[str, list[datetime]] = defaultdict(list)
    for p in posts:  # posts in the last day or scheduled ahead still occupy their slot
        t = _aware(p.posted_at)
        if t > now - timedelta(hours=settings.coach_min_gap_h):
            taken[p.platform].append(t.astimezone(tz))
    queue = sorted(items, key=lambda it: -it["rec"].candidate.final_score)
    plan = []
    slots_by_plat: dict[str, list[dict]] = {}
    for plat in PLATFORMS:
        niche_votes = [it["niche"] for it in queue if plat in it["platforms"] and it["niche"]]
        niche_id = statistics.mode(niche_votes) if niche_votes else None
        matrix, _n = personal_matrix(plat, niche_id, obs)
        need = sum(1 for it in queue if plat in it["platforms"] and (*it["key"], plat) not in posted)
        days = max(7, math.ceil(need / max(1, settings.coach_posts_per_day)) + 1)
        slots_by_plat[plat] = upcoming_slots(
            matrix, tz, now=now, days=days, per_day=settings.coach_posts_per_day,
            min_gap_h=settings.coach_min_gap_h, taken=taken[plat],
        )  # fmt: skip
    used: dict[str, int] = defaultdict(int)
    for it in queue:
        rec = it["rec"]
        for plat in it["platforms"]:
            if (*it["key"], plat) in posted:
                continue
            slots = slots_by_plat.get(plat) or []
            i = used[plat]
            if i >= len(slots):
                continue
            used[plat] += 1
            slot = slots[i]
            views = predicted_views(_base_for(it, plat, base), rec.candidate.final_score, slot["lift"], beta)
            kp = it["kit"].posts.get(plat) if it["kit"] is not None else None
            plan.append(
                {
                    "source_id": rec.source_id, "clip_id": rec.id, "title": rec.candidate.title,
                    "platform": plat, "at": slot["at"], "label": slot["label"], "lift": slot["lift"],
                    "score": rec.candidate.final_score, "predicted_views": round(views),
                    "payout": expected_payout(it["campaign"], views),
                    "caption": kp.text if kp else None, "title_text": kp.title if kp else None,
                    "hashtags": kp.hashtags if kp else [],
                    "variant": _variant_for(plat, it["variants"]),
                }
            )  # fmt: skip
    plan.sort(key=lambda x: x["at"])
    return plan


def _base_for(item: dict, plat: str, base: dict[str, float]) -> float:
    """Typical log(views) to start from: yours once measured, else the campaign's typical clip
    times your reach factor, else a new-account default."""
    if item.get("measured", {}).get(plat):
        return base[plat]
    med = item.get("median_views")
    if med:
        return math.log(max(1.0, med * item.get("view_factor", 1.0)))
    return base.get(plat, math.log(COLD_MEDIAN_VIEWS.get(plat, 400.0)))


def _variant_for(platform: str, variants: list[dict]) -> str:
    """Spread hook versions over platforms so the A/B test happens on its own."""
    order = {"tiktok": 0, "instagram": 1, "youtube": 2}[platform]
    if order == 0 or not variants:
        return ""
    v = variants[(order - 1) % len(variants)]
    return f"hook{v['n']}"


def cadence(posts: list[Post], now: datetime | None = None) -> dict:
    """Posts per week over the last 4 weeks, and what the frequency data suggests."""
    now = now or datetime.now(UTC)
    recent = [p for p in posts if now - _aware(p.posted_at) <= timedelta(days=28)]
    per_plat = {plat: round(sum(1 for p in recent if p.platform == plat) / 4, 1) for plat in PLATFORMS}
    return {
        "per_week": per_plat,
        "advice": (
            "Post every day if you can: in Buffer's study of 11M TikTok posts, accounts posting 6-10 times "
            "a week got ~29% more views per post than once a week, and 11+ got ~34% (diminishing returns). "
            "Quality first: a weak clip posted to fill a slot trains the feed to show you less."
        ),
    }
