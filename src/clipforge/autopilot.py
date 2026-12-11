"""Autopilot: one click from "which campaigns pay" to finished clips waiting in Review.

1. Rank the latest scout report by what a clip is likely to earn, discounted by how sure we
   are (measured vs. thin data), how long the budget lasts, and whether it's stalled.
2. Find source videos for each campaign: video or channel links in the brief, plus the
   official source you saved for that campaign once (many briefs share footage only after
   you join). Channels are listed newest-first with yt-dlp; long-form uploads you haven't
   clipped yet are picked.
3. Queue them as normal jobs (rights = creator_campaign, proof = the campaign page), so the
   campaign's rules, length limits, hashtags and disclosure are applied, and the clips land in
   Review with post text ready.

It never joins campaigns or logs in anywhere: you join each campaign yourself (once), and
`joined` just records that you did, so clips for campaigns you haven't joined are flagged.
Only a campaign's own content is clipped: its brief's links or the source you added for it.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime

from .config import Settings
from .models import utcnow
from .scout.models import ScoredCampaign, ScoutReport
from .workspace import SourceWorkspace, read_json, write_json

log = logging.getLogger(__name__)

VIDEO_HOST = re.compile(
    r"^https?://([a-z0-9-]+\.)*(youtube\.com|youtu\.be|twitch\.tv|kick\.com|vimeo\.com|rumble\.com)/", re.I
)
_URL = re.compile(r"https?://[^\s)>\]\"']+", re.I)
_SINGLE_VIDEO = re.compile(
    r"(youtube\.com/(watch\?|shorts/|live/)|youtu\.be/|twitch\.tv/videos/|kick\.com/[^/]+/videos?/|vimeo\.com/\d+|rumble\.com/v)",
    re.I,
)
EVIDENCE_WEIGHT = {"measured": 1.0, "thin": 0.75, "prior": 0.5}
MIN_SOURCE_S = 8 * 60  # long-form only: short uploads rarely hold 3+ standalone moments
MAX_SOURCE_S = 4 * 3600
CHANNEL_SCAN = 12  # newest uploads looked at per channel


# --------------------------------------------------------------------------- state


def state_path(settings: Settings):
    return settings.data_dir / "autopilot" / "state.json"


def load_state(settings: Settings) -> dict:
    data = read_json(state_path(settings))
    data = data if isinstance(data, dict) else {}
    for k in ("sources", "joined", "used", "skip"):
        data.setdefault(k, {})
    data.setdefault("runs", [])
    return data


def save_state(settings: Settings, state: dict) -> None:
    state["runs"] = state["runs"][-30:]
    write_json(state_path(settings), state)


def key(url: str) -> str:
    return (
        url.strip().rstrip("/").split("?")[0].lower()
        if "youtube.com/watch" not in url
        else url.strip().lower()
    )


def add_source(settings: Settings, campaign_url: str, link: str) -> dict:
    link = link.strip()
    if not VIDEO_HOST.match(link):
        raise ValueError("add a YouTube, Twitch, Kick, Vimeo or Rumble channel or video link")
    st = load_state(settings)
    links = st["sources"].setdefault(key(campaign_url), [])
    if link not in links:
        links.append(link)
    save_state(settings, st)
    return st


def remove_source(settings: Settings, campaign_url: str, link: str) -> dict:
    st = load_state(settings)
    st["sources"][key(campaign_url)] = [x for x in st["sources"].get(key(campaign_url), []) if x != link]
    save_state(settings, st)
    return st


def set_joined(settings: Settings, campaign_url: str, joined: bool) -> dict:
    st = load_state(settings)
    if joined:
        st["joined"][key(campaign_url)] = utcnow().isoformat()
    else:
        st["joined"].pop(key(campaign_url), None)
    save_state(settings, st)
    return st


def set_skipped(settings: Settings, campaign_url: str, skip: bool) -> dict:
    st = load_state(settings)
    if skip:
        st["skip"][key(campaign_url)] = True
    else:
        st["skip"].pop(key(campaign_url), None)
    save_state(settings, st)
    return st


def is_joined(state: dict, campaign_url: str | None) -> bool:
    return bool(campaign_url) and key(campaign_url) in state["joined"]  # type: ignore[arg-type]


# --------------------------------------------------------------------------- ranking


def likelihood(s: ScoredCampaign) -> float:
    """Expected $ per clip, discounted for thin evidence, short runway and stalled campaigns."""
    sc = s.score
    w = EVIDENCE_WEIGHT.get(sc.evidence, 0.5)
    runway = 1.0 if sc.runway_days is None else min(1.0, max(0.0, sc.runway_days) / 7.0)
    stalled = 0.4 if any("stall" in f.lower() or "no new" in f.lower() for f in sc.flags) else 1.0
    return round(sc.ev_per_clip_usd * w * runway * stalled * (0.5 + 0.5 * sc.p_paid), 3)


def campaign_links(s: ScoredCampaign, state: dict) -> list[str]:
    """Source links for a campaign: the ones you saved first, then the brief's."""
    c = s.campaign
    found = list(state["sources"].get(key(c.url), []))
    for u in [*c.source_links, *_URL.findall(c.description or "")]:
        u = u.rstrip(".,;")
        if VIDEO_HOST.match(u) and u not in found:
            found.append(u)
    return found


# --------------------------------------------------------------------------- source videos


def _channel_url(link: str) -> str:
    """A YouTube channel's uploads tab (the bare channel URL lists its home page)."""
    if re.match(r"^https?://(www\.)?youtube\.com/(@[^/]+|channel/[^/]+|c/[^/]+|user/[^/]+)/?$", link, re.I):
        return link.rstrip("/") + "/videos"
    return link


def list_videos(link: str, limit: int = CHANNEL_SCAN) -> list[dict]:
    """Newest videos behind a link: itself if it's one video, else the channel's latest uploads."""
    if _SINGLE_VIDEO.search(link):
        return [{"url": link, "title": "", "duration": None}]
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "extract_flat": "in_playlist", "playlistend": limit,
            "skip_download": True, "socket_timeout": 20}  # fmt: skip
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(_channel_url(link), download=False) or {}
    except Exception as e:  # yt-dlp raises many types; all mean "couldn't list it"
        log.warning("couldn't list %s: %s", link, str(e).splitlines()[0][:200] if str(e) else e)
        return []
    out = []
    for e in info.get("entries") or []:
        if not isinstance(e, dict):
            continue
        url = e.get("url") or e.get("webpage_url")
        if url and not url.startswith("http") and e.get("id"):
            url = f"https://www.youtube.com/watch?v={e['id']}"
        if url:
            out.append({"url": url, "title": e.get("title") or "", "duration": e.get("duration")})
    return out


def already_clipped(settings: Settings) -> set[str]:
    """Video URLs that already have a source workspace (any run, any campaign)."""
    seen: set[str] = set()
    if settings.sources_dir.exists():
        for d in settings.sources_dir.iterdir():
            src = SourceWorkspace(settings.sources_dir, d.name).load_source() if d.is_dir() else None
            if src:
                for u in (src.input, src.original_url):
                    if u:
                        seen.add(key(u))
    return seen


# --------------------------------------------------------------------------- the plan


@dataclass
class Pick:
    campaign: ScoredCampaign
    likelihood: float
    videos: list[dict] = field(default_factory=list)


@dataclass
class Plan:
    picks: list[Pick] = field(default_factory=list)
    needs_source: list[ScoredCampaign] = field(default_factory=list)  # good campaigns with no usable link
    skipped: list[tuple[ScoredCampaign, str]] = field(default_factory=list)


def eligible(
    report: ScoutReport, state: dict, *, include_unproven: bool = True
) -> list[tuple[ScoredCampaign, float]]:
    pool = [*report.ranked, *(report.unproven if include_unproven else [])]
    out = []
    for s in pool:
        if state["skip"].get(key(s.campaign.url)):
            continue
        if s.campaign.requires_application and not is_joined(state, s.campaign.url):
            continue  # the brand has to approve you first
        out.append((s, likelihood(s)))
    return sorted(out, key=lambda x: -x[1])


def make_plan(
    settings: Settings,
    report: ScoutReport,
    state: dict,
    *,
    max_videos: int = 3,
    per_campaign: int = 1,
    lister=list_videos,
) -> Plan:
    plan = Plan()
    done = already_clipped(settings) | set(state["used"])
    queued = 0
    for s, lk in eligible(report, state):
        if queued >= max_videos:
            break
        if lk <= 0:
            plan.skipped.append((s, "expected payout is ~$0"))
            continue
        links = campaign_links(s, state)
        if not links:
            if len(plan.needs_source) < 8:
                plan.needs_source.append(s)
            continue
        pick = Pick(s, lk)
        for link in links:
            for v in lister(link):
                if len(pick.videos) >= per_campaign or queued + len(pick.videos) >= max_videos:
                    break
                d = v.get("duration")
                if key(v["url"]) in done or (d is not None and not (MIN_SOURCE_S <= d <= MAX_SOURCE_S)):
                    continue
                pick.videos.append(v)
                done.add(key(v["url"]))
            if len(pick.videos) >= per_campaign:
                break
        if pick.videos:
            plan.picks.append(pick)
            queued += len(pick.videos)
        else:
            plan.skipped.append((s, "no new long-form video found in its source links"))
    return plan


def job_params(settings: Settings, s: ScoredCampaign, *, scorer: str, clips_per_video: int) -> dict:
    """The same options the Create page sends, for one campaign source video."""
    return {
        "rights": "creator_campaign", "proof": s.campaign.url, "note": "autopilot", "creator": None,
        "count": clips_per_video, "min_s": settings.clip_min_s, "max_s": settings.clip_max_s,
        "preset": settings.caption_preset, "hook_overlay": True, "scorer": scorer, "layout": "auto",
        "tighten": True, "gameplay_id": None, "niche": "auto",
    }  # fmt: skip


def record_run(settings: Settings, plan: Plan, queued: list[dict]) -> dict:
    st = load_state(settings)
    now = datetime.now(UTC).isoformat()
    for q in queued:
        st["used"][key(q["url"])] = {"campaign": q["campaign_url"], "at": now}
    run = {
        "at": now,
        "queued": queued,
        "needs_source": [{"title": s.campaign.title, "url": s.campaign.url} for s in plan.needs_source],
        "skipped": [{"title": s.campaign.title, "reason": why} for s, why in plan.skipped][:10],
    }
    st["runs"].append(run)
    save_state(settings, st)
    return run


def expected_clip_value(s: ScoredCampaign) -> float:
    return round(s.score.ev_per_clip_usd, 2) if math.isfinite(s.score.ev_per_clip_usd) else 0.0
