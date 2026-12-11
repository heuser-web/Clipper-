"""Vyro (vyro.com): a smaller marketplace with big-name roster campaigns.

/campaigns is public and embeds every live campaign: pay rate, budget left, minimum views per
clip, end date and the media links to clip from. It publishes no view statistics, so Vyro
campaigns are scored on the cross-marketplace prior and listed as unproven.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from .http import Fetcher
from .models import Campaign
from .nextdata import page_dicts

log = logging.getLogger(__name__)

BASE = "https://vyro.com"
LISTING = BASE + "/campaigns"


def _f(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _dt(v) -> datetime | None:
    if not isinstance(v, str) or not v:
        return None
    try:
        d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def _tags(values, prefix: str) -> list[str]:
    out: list[str] = []
    for v in values if isinstance(values, list) else []:
        if isinstance(v, str) and (t := v.strip().lstrip("#@").strip()):
            tag = prefix + t
            if tag not in out:
                out.append(tag)
    return out


def posting_rules(req: dict) -> dict:
    """Campaign fields for Vyro's `requirements` object (all optional)."""
    text = req.get("text") if isinstance(req.get("text"), dict) else {}
    video = req.get("video") if isinstance(req.get("video"), dict) else {}
    return {
        "required_hashtags": _tags(text.get("hashtags"), "#"),
        "disclosure_hashtags": _tags(text.get("ftcDisclosureHashtags"), "#"),
        "required_mentions": _tags(text.get("mentions") or text.get("tags"), "@"),
        "min_length_s": _f(video.get("minLength")),
        "max_length_s": _f(video.get("maxLength")),
        "requirements_raw": req,
    }


def parse_campaigns(html: str, platforms: list[str]) -> tuple[list[Campaign], dict[str, int]]:
    out: dict[str, Campaign] = {}
    skipped: dict[str, int] = {}
    for d in page_dicts(html):
        if not (
            d.get("slug") and isinstance(d.get("payoutModel"), dict) and isinstance(d.get("budget"), dict)
        ):
            continue
        pm = d["payoutModel"]
        if str(pm.get("model", "")).upper() != "CPM":
            skipped["not CPM"] = skipped.get("not CPM", 0) + 1
            continue
        if d.get("visibility") not in (None, "public") or d.get("isLocked"):
            skipped["private or locked"] = skipped.get("private or locked", 0) + 1
            continue
        status = d.get("status")
        status = status.get("id") if isinstance(status, dict) else status
        targeting = d.get("targeting") or {}
        camp_platforms = [p for p in targeting.get("platforms") or [] if isinstance(p, str)]
        base_rate = _f(pm.get("payRate")) or _f(d.get("headlineRate")) or 0.0
        platform_rates = {
            k: r
            for k, v in (pm.get("platformRates") or {}).items()
            if (r := _f(v if not isinstance(v, dict) else v.get("payRate"))) is not None
        }
        rates = {p: platform_rates.get(p, base_rate) for p in camp_platforms} or {"any": base_rate}
        usable = [r for p, r in rates.items() if p in platforms or p == "any"]
        req = d.get("requirements") if isinstance(d.get("requirements"), dict) else {}
        budget = d["budget"]
        links = [
            m.get("url")
            for m in ((d.get("media") or {}).get("links") or [])
            if isinstance(m, dict) and m.get("url")
        ]
        kind = d.get("type") or "clipping"
        out[d["slug"]] = Campaign(
            marketplace="vyro",
            id=d["slug"],
            url=f"{BASE}/campaigns/{d['slug']}",
            title=d.get("name") or d["slug"],
            brand=(d.get("workspace") or {}).get("name"),
            kind=kind if kind in ("clipping", "ugc") else "other",
            status=status or "active",
            platforms=camp_platforms,
            cpm_usd=max(usable) if usable else 0.0,
            cpm_min_usd=min(usable) if usable else None,
            platform_cpm_usd={k: v for k, v in rates.items() if k != "any"},
            min_views=int(_f(req.get("minViewsPerClip")) or 0) or None,
            budget_total_usd=_f(budget.get("value")),
            budget_spent_usd=_f(budget.get("spent")),
            budget_remaining_usd=_f(budget.get("remaining")),
            launched_at=_dt(d.get("startDate")),
            ends_at=_dt(d.get("endDate")),
            source_links=links,
            detail_fetched=True,
            **posting_rules(req),
        )
    return list(out.values()), skipped


def fetch(fetcher: Fetcher, platforms: list[str]) -> tuple[list[Campaign], list[str]]:
    try:
        html = fetcher.get(LISTING)
    except Exception as e:  # noqa: BLE001
        return [], [f"vyro: {e}"]
    campaigns, skipped = parse_campaigns(html, platforms)
    if skipped:
        log.info("vyro: skipped %s", skipped)
    if not campaigns:
        return [], ["vyro: no campaigns found on /campaigns (empty, or the page layout changed)"]
    return campaigns, []
