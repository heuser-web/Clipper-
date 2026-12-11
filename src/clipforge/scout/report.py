"""Render a ScoutReport as Markdown (data/scout/{day}/report.md and data/scout/latest.md)."""

from __future__ import annotations

from .models import ScoredCampaign, ScoutReport

DETAIL_TOP = 10


def _money(v: float | None) -> str:
    if v is None:
        return "?"
    if v >= 10_000:
        return f"${v / 1000:,.0f}k"
    if v >= 1000:
        return f"${v / 1000:,.1f}k"
    if v >= 10:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


def _views(v: float | None) -> str:
    if v is None:
        return "?"
    if v >= 1e6:
        return f"{v / 1e6:.1f}M"
    if v >= 1e3:
        return f"{v / 1e3:.0f}k" if v >= 10e3 else f"{v / 1e3:.1f}k"
    return f"{v:.0f}"


def _cell(text: str) -> str:
    return text.replace("|", "/").replace("\n", " ").strip()


def _trend(m: float | None) -> str:
    if m is None:
        return "–"
    if m > 5:
        return "↑ >5x"
    if m < 0.2:
        return "↓ <0.2x"
    arrow = "↑" if m >= 1.15 else "↓" if m <= 0.85 else "→"
    return f"{arrow} {m:.1f}x"


def fmt_rate(lo: float | None, hi: float) -> str:
    return f"${lo:g}–{hi:g}" if lo is not None and lo < hi else f"${hi:g}"


def _table_notes(s: ScoredCampaign) -> str:
    short = [n for n in s.score.notes if n.startswith(("slow:", "launched"))]
    return _cell("; ".join(s.score.flags + short))


def fmt_runway(days: float | None) -> str:
    if days is None:
        return "–"
    return "90+ d" if days >= 90 else f"{days:.0f} d"


def _table(items: list[ScoredCampaign]) -> list[str]:
    lines = [
        "| # | Campaign | $/1k | Pays from | Exp. $/clip | Typical clip | P(paid) | P(100k+) | Budget left | Runway | Trend | Notes |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for s in items:
        c, sc = s.campaign, s.score
        name = f"[{_cell(c.title)[:48]}]({c.url})"
        if s.is_new:
            name = "🆕 " + name
        brand = f"<br><sub>{_cell(c.brand or '')} · {c.marketplace}</sub>"
        rate = fmt_rate(c.cpm_min_usd, c.cpm_usd)
        floor = _views(c.threshold_views) + " views" if c.threshold_views else "any"
        runway = fmt_runway(sc.runway_days)
        lines.append(
            f"| {s.rank} | {name}{brand} | {rate} | {floor} | **{_money(sc.ev_per_clip_usd)}** | {_views(sc.median_views)} | "
            f"{sc.p_paid:.0%} | {sc.p_100k:.1%} | {_money(c.budget_remaining_usd)} | {runway} | {_trend(sc.momentum)} | "
            f"{_table_notes(s)} |"
        )
    return lines


def _detail(s: ScoredCampaign) -> list[str]:
    c, sc = s.campaign, s.score
    out = [f"### {s.rank}. {c.title}", ""]
    out.append(
        f"{c.brand or '?'} on {c.marketplace} · {c.category or 'uncategorised'} · posts to {', '.join(c.platforms) or '?'}"
        f" · {c.creators if c.creators is not None else '?'} clippers · {c.approved_clips if c.approved_clips is not None else '?'} approved clips"
    )
    out.append("")
    out.append(
        f"- **Expected ${sc.ev_per_clip_usd:,.2f} per clip.** Typical clip {_views(sc.median_views)} views; "
        f"{sc.p_paid:.0%} of clips get paid; {sc.p_100k:.1%} pass 100k views."
    )
    if c.max_payout_usd:
        out.append(
            f"- Cap ${c.max_payout_usd:,.0f} per clip. Budget {_money(c.budget_remaining_usd)} left of {_money(c.budget_total_usd)}."
        )
    for n in sc.flags + sc.notes:
        out.append(f"- {n}")
    if c.top_clips:
        best = ", ".join(f"[{_views(t.views)}]({t.url})" for t in c.top_clips[:3])
        out.append(f"- What's working (top clips): {best}")
    if c.source_links:
        out.append("- Source content: " + " · ".join(c.source_links[:6]))
    out.append(f'- Clip it: `uv run clipforge run "<video URL>" --rights creator_campaign --proof {c.url}`')
    out.append("")
    return out


def render_markdown(r: ScoutReport) -> str:
    when = r.generated_at.astimezone()
    read = ", ".join(f"{k} {v}" for k, v in r.marketplaces.items()) or "nothing"
    lines = [
        f"# Campaign scout · {when:%a %d %b %Y, %H:%M}",
        "",
        f"Read {read} live campaigns. Ranked for posting to: {', '.join(r.platforms)}.",
    ]
    if r.prior_mean_views:
        lines.append(
            f"Across Content Rewards, a campaign's clips average about {_views(r.prior_mean_views)} views each (median campaign)."
        )
    lines.append("")
    if r.errors:
        lines += ["> **Problems this run:**", *[f"> - {e}" for e in r.errors[:10]], ""]

    lines += ["## Best bets today", ""]
    if r.ranked:
        lines += [
            "Campaigns with enough history to measure. **Exp. $/clip** is the expected payout of one clip,",
            "from this campaign's own view data; the ranking also discounts campaigns whose budget is",
            "about to run out.",
            "",
            *_table(r.ranked[:25]),
            "",
        ]
    else:
        lines += ["Nothing with enough history today.", ""]

    if r.unproven:
        lines += [
            "## New or unproven (worth a test clip)",
            "",
            "Too few approved clips to measure, so estimates use the marketplace average. Early",
            "clippers face less competition, but the payoff is a guess until views come in.",
            "",
            *_table(r.unproven[:15]),
            "",
        ]

    if r.ranked:
        lines += ["## Top picks in detail", ""]
        for s in r.ranked[:DETAIL_TOP]:
            lines += _detail(s)

    if r.skipped:
        lines += ["## Not ranked", ""]
        lines += [f"- {n} × {why}" for why, n in r.skipped.items()]
        lines.append("")

    lines += [
        "---",
        "How to read this: views per clip are modelled as log-normal, fitted to each campaign's mean views",
        "per approved clip and its best clip. P(paid) is the chance a clip clears the campaign's minimum",
        "payout. These are other clippers' results; set `CLIPFORGE_SCOUT_VIEW_FACTOR` below 1 if your",
        "accounts are newer than average. Always read the campaign brief before posting.",
        "",
    ]
    return "\n".join(lines)
