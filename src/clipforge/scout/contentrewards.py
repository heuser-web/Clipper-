"""Content Rewards (contentrewards.com): the largest pay-per-view clipping marketplace.

Two public page types are read (robots.txt allows both; /api/ is off limits and never used):

- /c/discover/clipping?page=N  lists live clipping campaigns, 100 per page, with rate, budget,
  spent, creator and submission counts.
- /c/campaigns/{id}            one campaign, with per-platform payouts, the payout floor and cap,
  30 days of daily views and approvals, and the top clips with their view counts.

Every listed campaign gets a listing-level record. Only a shortlist gets its detail page fetched,
to keep the daily run to a few minutes of polite requests.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime

from .http import Fetcher, FetchError
from .models import Campaign, DailyPoint, TopClip
from .nextdata import dehydrated_queries, find_query, page_dicts

log = logging.getLogger(__name__)

BASE = "https://contentrewards.com"
LISTING = BASE + "/c/discover/clipping?page={page}"
DETAIL = BASE + "/c/campaigns/{id}"
_URL = re.compile(r"https?://[^\s<>\"')\]]+")


def _f(v) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _i(v) -> int | None:
    f = _f(v)
    return int(f) if f is not None else None


def _dt(v) -> datetime | None:
    if isinstance(v, (int, float)) and v > 0:
        return datetime.fromtimestamp(v / 1000, UTC)
    if isinstance(v, str) and v:
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def links_in(text: str) -> list[str]:
    seen: list[str] = []
    for u in _URL.findall(text or ""):
        u = u.rstrip(".,;:!")
        if u not in seen:
            seen.append(u)
    return seen


# --- listing ----------------------------------------------------------------------------


def parse_listing(html: str) -> list[dict]:
    """Campaign cards on one listing page (deduplicated by id)."""
    cards: dict[str, dict] = {}
    for d in page_dicts(html):
        camps = d.get("campaigns")
        if isinstance(camps, list) and "pageIndex" in d:
            for c in camps:
                if isinstance(c, dict) and c.get("id") and "availableBudgetRaw" in c:
                    cards[c["id"]] = c
    return list(cards.values())


def card_to_campaign(c: dict) -> Campaign:
    rate = _f(c.get("payoutSortRaw")) or 0.0
    spent = _f(c.get("budgetSpentRaw"))
    total = _f(c.get("budgetTotalRaw"))
    remaining = _f(c.get("availableBudgetRaw"))
    if remaining is None and total is not None and spent is not None:
        remaining = max(0.0, total - spent)
    max_cents = _f(c.get("maxPayoutCents"))
    desc = c.get("description") or ""
    return Campaign(
        marketplace="contentrewards",
        id=c["id"],
        url=DETAIL.format(id=c["id"]),
        title=(c.get("title") or "").strip() or "(untitled)",
        brand=c.get("brand"),
        kind="clipping",
        category=c.get("category"),
        platforms=list(c.get("platforms") or []),
        requires_application=bool(c.get("requiresApplication")),
        cpm_usd=rate,
        max_payout_usd=max_cents / 100 if max_cents else None,
        budget_total_usd=total,
        budget_spent_usd=spent,
        budget_remaining_usd=remaining,
        creators=_i(c.get("creatorCountRaw")),
        approved_clips=_i(c.get("submissionCountRaw")),
        launched_at=_dt(c.get("launchedAtMs")),
        description=desc,
        source_links=links_in(desc),
        status="scheduled" if c.get("opensAt") else "active",
    )


def fetch_listing(fetcher: Fetcher, max_pages: int = 15) -> tuple[list[Campaign], list[str]]:
    """All live clipping campaigns (CPM ones only), plus non-fatal errors."""
    out: dict[str, Campaign] = {}
    errors: list[str] = []
    skipped_types: dict[str, int] = {}
    for page in range(1, max_pages + 1):
        url = LISTING.format(page=page)
        try:
            html = fetcher.get(url)
        except Exception as e:  # noqa: BLE001 - one bad page shouldn't lose the others
            errors.append(f"contentrewards listing page {page}: {e}")
            break
        cards = parse_listing(html)
        new = 0
        for c in cards:
            if c["id"] in out:
                continue
            # "pool" (shared prize pool) and "perPost" (flat fee) campaigns pay differently and
            # aren't modelled yet.
            if (c.get("type") or "cpm") != "cpm":
                skipped_types[c.get("type")] = skipped_types.get(c.get("type"), 0) + 1
                continue
            out[c["id"]] = card_to_campaign(c)
            new += 1
        log.info("contentrewards page %d: %d cards, %d new", page, len(cards), new)
        if not cards or new == 0 or f"page={page + 1}" not in html:
            break
    if skipped_types:
        log.info("contentrewards: skipped non-CPM campaigns %s", skipped_types)
    return list(out.values()), errors


# --- detail -----------------------------------------------------------------------------


def _daily(metrics: dict) -> list[DailyPoint]:
    points = metrics.get("chartPoints") or []
    updated = _dt(metrics.get("metricsUpdatedAt"))
    partial_day: date | None = updated.date() if updated else None
    out = []
    for p in points:
        bucket = _dt(p.get("bucket"))
        if bucket is None:
            continue
        out.append(
            DailyPoint(
                day=bucket.date(),
                views=_i(p.get("totalViews")) or 0,
                approved=_i(p.get("approvedSubmissionCount")) or 0,
            )
        )
    out.sort(key=lambda p: p.day)
    # The bucket for the day the metrics were refreshed is still filling up.
    if out and (partial_day is None or out[-1].day >= partial_day):
        out.pop()
    return out


def apply_detail(c: Campaign, html: str, platforms: list[str]) -> Campaign:
    """Fill `c` from its campaign page. Leaves listing values where the page lacks a field."""
    q = dehydrated_queries(html)
    card = find_query(q, "campaigns", "discover-card", c.id)
    detail = find_query(q, "campaigns", "detail", c.id)
    if not isinstance(card, dict) and not isinstance(detail, dict):
        raise FetchError(f"campaign {c.id}: page has no campaign data (layout changed?)")
    card = card if isinstance(card, dict) else {}
    detail = detail if isinstance(detail, dict) else {}
    upd: dict = {"detail_fetched": True}

    status = card.get("status") or detail.get("status")
    if status:
        upd["status"] = status
    kinds = card.get("contentTypes") or [
        t.get("id")
        for t in ((detail.get("configuration") or {}).get("content") or {}).get("contentTypes", [])
    ]
    if kinds:
        upd["kind"] = "clipping" if "clipping" in kinds else str(kinds[0])

    # payouts per platform; fall back to the configuration block on the detail query
    payouts = card.get("payouts") or [
        {
            "platform": p.get("platform"),
            "rateCents": p.get("rate"),
            "minPayoutCents": p.get("minPayout"),
            "maxPayoutCents": p.get("maxPayout"),
            "payoutType": "cpm",
        }
        for p in ((detail.get("configuration") or {}).get("payoutModel") or [])
        if isinstance(p, dict)
    ]
    rates: dict[str, float] = {}
    mins: list[float] = []
    maxes: list[float] = []
    for p in payouts:
        if (p.get("payoutType") or "cpm") != "cpm" or not p.get("platform"):
            continue
        r = _f(p.get("rateCents"))
        if r is None:
            continue
        rates[p["platform"]] = r / 100
        if (m := _f(p.get("minPayoutCents"))) is not None and p["platform"] in platforms:
            mins.append(m / 100)
        if (m := _f(p.get("maxPayoutCents"))) is not None and p["platform"] in platforms:
            maxes.append(m / 100)
    if rates:
        usable = {k: v for k, v in rates.items() if k in platforms}
        upd["platform_cpm_usd"] = rates
        upd["platforms"] = sorted(rates)
        if usable:
            upd["cpm_usd"] = max(usable.values())
            upd["cpm_min_usd"] = min(usable.values())
        else:
            upd["cpm_usd"] = 0.0  # pays only on platforms you don't post to
    if mins:
        upd["min_payout_usd"] = min(mins)
    if maxes:
        upd["max_payout_usd"] = max(maxes)

    metrics = card.get("metrics") or detail.get("metrics") or {}
    budget_cents = _f(card.get("budgetCents")) or _f((detail.get("configuration") or {}).get("budget"))
    spent_cents = _f(metrics.get("budgetSpentCents"))
    if budget_cents:
        upd["budget_total_usd"] = budget_cents / 100
    if spent_cents is not None:
        upd["budget_spent_usd"] = spent_cents / 100
        if budget_cents:
            upd["budget_remaining_usd"] = max(0.0, (budget_cents - spent_cents) / 100)
    for src, dst in (
        ("creatorCount", "creators"),
        ("approvedSubmissionCount", "approved_clips"),
        ("totalViews", "total_views"),
    ):
        if (v := _i(metrics.get(src))) is not None:
            upd[dst] = v
    upd["daily"] = _daily(metrics)
    upd["top_clips"] = [
        TopClip(
            url=t.get("postUrl") or "",
            views=_i(t.get("totalViews")) or 0,
            platform=t.get("platform"),
            title=t.get("title"),
        )
        for t in (metrics.get("topClips") or [])
        if isinstance(t, dict) and t.get("postUrl")
    ]
    upd["geo_priced"] = bool(card.get("geoPriced"))
    if (launched := _dt(card.get("launchDate") or detail.get("launchDate"))) is not None:
        upd["launched_at"] = launched
    desc = card.get("description") or detail.get("description") or c.description
    refs = []
    for r in card.get("referenceMaterials") or []:
        if isinstance(r, dict):
            refs += [v for v in r.values() if isinstance(v, str) and v.startswith("http")]
    upd["description"] = desc
    upd["source_links"] = list(dict.fromkeys(links_in(desc) + refs))
    return Campaign.model_validate(c.model_dump() | upd)


def fetch_detail(fetcher: Fetcher, c: Campaign, platforms: list[str]) -> Campaign:
    return apply_detail(c, fetcher.get(c.url), platforms)
