"""One scout run: read the marketplaces, score every live campaign, write the daily report."""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime, timedelta

from ..config import Settings
from ..errors import ClipForgeError
from ..workspace import read_json, write_json
from . import contentrewards, vyro
from .http import Fetcher, PoliteFetcher
from .models import Campaign, ScoredCampaign, ScoutReport
from .report import render_markdown
from .scoring import DEFAULT_SIGMA, SIGMA_RANGE, Prior, build_prior, prescore, score_campaign

log = logging.getLogger(__name__)

MARKETPLACES = ("contentrewards", "vyro")
NEW_SLOTS = 12  # detail pages reserved for campaigns launched in the last 3 days
MIN_EVIDENCE_CLIPS = 30  # fewer approved clips than this -> "unproven" list


def _eligible(c: Campaign, platforms: list[str], skipped: Counter) -> bool:
    if c.status != "active":
        skipped[f"not active ({c.status})"] += 1
    elif c.kind != "clipping":
        skipped[f"{c.kind} (needs original filming, not clipping)"] += 1
    elif c.platforms and not set(c.platforms) & set(platforms):
        skipped["pays only on platforms you don't post to"] += 1
    elif c.cpm_usd <= 0:
        skipped["no per-view rate on your platforms"] += 1
    elif c.budget_remaining_usd is not None and c.budget_remaining_usd <= 1:
        skipped["budget used up"] += 1
    else:
        return True
    return False


def previous_ids(settings: Settings, today: str) -> set[str] | None:
    """Campaign keys from the most recent earlier report (None on the first run)."""
    root = settings.scout_dir
    if not root.exists():
        return None
    days = sorted(
        p.name for p in root.iterdir() if p.is_dir() and p.name < today and (p / "report.json").exists()
    )
    if not days:
        return None
    data = read_json(root / days[-1] / "report.json") or {}
    ids = set()
    for section in ("ranked", "unproven"):
        for item in data.get(section, []):
            camp = item.get("campaign", {})
            ids.add(f"{camp.get('marketplace')}:{camp.get('id')}")
    return ids


def run_scout(
    settings: Settings,
    fetcher: Fetcher | None = None,
    *,
    marketplaces: tuple[str, ...] = MARKETPLACES,
    detail_limit: int | None = None,
    now: datetime | None = None,
) -> ScoutReport:
    now = now or datetime.now(UTC)
    platforms = [p.lower() for p in settings.scout_platforms]
    detail_limit = settings.scout_detail_limit if detail_limit is None else detail_limit
    own = fetcher is None
    fetcher = fetcher or PoliteFetcher(settings.scout_user_agent, delay_s=settings.scout_delay_s)
    report = ScoutReport(generated_at=now, platforms=platforms)
    skipped: Counter = Counter()
    pool: list[Campaign] = []

    try:
        if "contentrewards" in marketplaces:
            listed, errs = contentrewards.fetch_listing(fetcher, settings.scout_max_pages)
            report.errors += errs
            report.marketplaces["contentrewards"] = len(listed)
            prior = build_prior(listed)
            live = [c for c in listed if _eligible(c, platforms, skipped)]

            # Shortlist: best by listing data, plus fresh launches (their listing data is thin).
            fresh_cut = now - timedelta(days=3)
            fresh = sorted(
                (c for c in live if c.launched_at and c.launched_at >= fresh_cut),
                key=lambda c: c.cpm_usd * min(c.budget_remaining_usd or 0, 20_000),
                reverse=True,
            )[: min(NEW_SLOTS, detail_limit // 4)]
            chosen = {c.id for c in fresh}
            for c in sorted(live, key=lambda c: prescore(c, prior), reverse=True):
                if len(chosen) >= detail_limit:
                    break
                chosen.add(c.id)
            skipped["not in today's top shortlist (listing data only)"] += len(live) - len(chosen)

            done = 0
            for c in live:
                if c.id not in chosen:
                    continue
                try:
                    full = contentrewards.fetch_detail(fetcher, c, platforms)
                except Exception as e:  # noqa: BLE001 - keep going; report it
                    report.errors.append(f"contentrewards {c.id} ({c.title}): {e}")
                    continue
                done += 1
                if _eligible(full, platforms, skipped):
                    pool.append(full)
            log.info("contentrewards: %d listed, %d live, %d read in full", len(listed), len(live), done)
            prior = build_prior(pool + [c for c in live if c.id not in chosen])
        else:
            prior = build_prior([])

        if "vyro" in marketplaces:
            vy, errs = vyro.fetch(fetcher, platforms)
            report.errors += errs
            report.marketplaces["vyro"] = len(vy)
            pool += [c for c in vy if _eligible(c, platforms, skipped)]
    finally:
        if own and isinstance(fetcher, PoliteFetcher):
            fetcher.close()

    report.skipped = dict(skipped.most_common())
    return rank(settings, report, pool, prior)


def rank(settings: Settings, report: ScoutReport, pool: list[Campaign], prior: Prior) -> ScoutReport:
    """Score `pool` and split it into the report's ranked (proven) and unproven lists."""
    from ..ledger import effective_view_factor

    before = previous_ids(settings, report_day(report))
    view_factor, report.view_factor_source = effective_view_factor(settings)
    report.view_factor = view_factor
    scored = []
    for c in pool:
        s = score_campaign(
            c,
            prior,
            view_factor=view_factor,
            languages=tuple(settings.scout_languages),
            now=report.generated_at,
        )
        is_new = before is not None and f"{c.marketplace}:{c.id}" not in before
        scored.append(ScoredCampaign(campaign=c, score=s, is_new=is_new))
    scored.sort(key=lambda x: x.score.score, reverse=True)

    report.ranked, report.unproven = [], []
    for s in scored:
        proven = (s.campaign.approved_clips or 0) >= MIN_EVIDENCE_CLIPS and bool(s.campaign.daily)
        (report.ranked if proven else report.unproven).append(s)
    for i, s in enumerate(report.ranked, 1):
        s.rank = i
    for i, s in enumerate(report.unproven, 1):
        s.rank = i
    report.prior_mean_views = prior.mean_views
    report.prior_sigma = prior.sigma
    return report


def load_latest(settings: Settings) -> ScoutReport | None:
    """The newest report that actually read campaigns (skips empty offline runs)."""
    data = read_json(settings.scout_dir / "latest.json")
    rep = ScoutReport.model_validate(data) if data else None
    if rep is not None and is_empty_fetch(rep):
        for day in sorted((d for d in settings.scout_dir.iterdir() if d.is_dir()), reverse=True):
            older = read_json(day / "report.json")
            if older:
                cand = ScoutReport.model_validate(older)
                if not is_empty_fetch(cand):
                    return cand
    return rep


def find_campaign(settings: Settings, url: str | None) -> Campaign | None:
    """The campaign behind a proof link (e.g. a source's rights.proof_url), from the latest report.

    "Clip for this campaign" in the dashboard sets rights=creator_campaign and proof_url to the
    campaign's page URL; this turns that URL back into the full record (brief, platforms, rates).
    Only campaigns that made the latest report's ranked or unproven lists are found.
    """
    if not url:
        return None
    want = url.strip().split("?")[0].split("#")[0].rstrip("/").lower()
    report = load_latest(settings)
    if report is None:
        return None
    for s in report.ranked + report.unproven:
        if s.campaign.url.rstrip("/").lower() == want:
            return s.campaign
    return None


def rescore_latest(settings: Settings) -> ScoutReport:
    """Re-rank the last fetched campaigns with current settings, without any network access."""
    last = load_latest(settings)
    if last is None:
        raise ClipForgeError("No earlier scout report to re-rank. Run `clipforge scout` once first.")
    pool = [s.campaign for s in last.ranked + last.unproven]
    prior = Prior(
        mean_views=last.prior_mean_views or 8_000.0,
        sigma=max(last.prior_sigma or DEFAULT_SIGMA, SIGMA_RANGE[0]),
    )
    report = last.model_copy(update={"ranked": [], "unproven": []})
    return rank(settings, report, pool, prior)


def report_day(report: ScoutReport) -> str:
    """Reports are filed under the local calendar day they ran."""
    return report.generated_at.astimezone().date().isoformat()


def is_empty_fetch(report: ScoutReport) -> bool:
    """Nothing was read from any marketplace (offline, DNS down, Mac just woke up)."""
    return not any(report.marketplaces.values()) and not report.ranked and not report.unproven


def save_report(settings: Settings, report: ScoutReport) -> dict[str, str]:
    """Write the dated report. `latest` moves only when the run actually read campaigns, so a
    run that fired while offline can't wipe out yesterday's list."""
    out = settings.scout_dir / report_day(report)
    md = render_markdown(report)
    write_json(out / "report.json", report)
    (out / "report.md").write_text(md, encoding="utf-8")
    if is_empty_fetch(report) and load_latest(settings) is not None:
        return {"json": str(out / "report.json"), "markdown": str(out / "report.md"), "kept_latest": "1"}
    write_json(settings.scout_dir / "latest.json", report)
    (settings.scout_dir / "latest.md").write_text(md, encoding="utf-8")
    return {"json": str(out / "report.json"), "markdown": str(out / "report.md")}
