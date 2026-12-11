"""Expected payout per clip, from each campaign's own view data.

Short-form views are extremely skewed: most clips get a few thousand views and a few get
millions. We model views per clip on a campaign as log-normal, which fits that shape, and fit
it to two numbers the marketplace publishes:

- mean views per approved clip  = total views / approved clips
- the top clip's views          ~ the expected maximum of N draws

For a log-normal with median m and spread s, mean = m * exp(s^2 / 2) and the max of N draws
is about m * exp(s * z_N), where z_N is the normal quantile at 1 - 1/(N+1). Two equations, two
unknowns. Thin data is shrunk toward the marketplace-wide prior.

From the fitted distribution:
  p_paid   P(views >= the payout threshold)
  p_100k   P(views >= 100k)  (the clip "blows up")
  EV       E[min(cap, rate * views / 1000) if views >= threshold else 0], in closed form

Ranking score = EV x runway factor (budget left vs recent burn) x momentum x application factor.
These are estimates from other clippers' results; your own account's reach can differ, which is
what `scout_view_factor` is for.
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass
from datetime import UTC, datetime

from .models import Campaign, Score

DEFAULT_SIGMA = 1.8
# Floor of 1.2: the clips a campaign shows are the ones clippers chose to submit (their better
# posts), often from a few established accounts, so they look tighter than a single new clip
# really is. Fits on live data cluster at 0.8-1.0 without the floor.
SIGMA_RANGE = (1.2, 3.0)
SHRINK_K = 20  # pseudo-clips of prior weight
VIRAL_VIEWS = 100_000
RUNWAY_FULL_DAYS = 7.0  # clips keep earning for about a week after posting


@dataclass(frozen=True)
class Prior:
    mean_views: float
    sigma: float = DEFAULT_SIGMA
    n_campaigns: int = 0


def _phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _inv_phi(p: float) -> float:
    """Acklam's rational approximation of the normal quantile (|error| < 1.2e-9)."""
    p = min(max(p, 1e-12), 1 - 1e-12)
    a = (
        -39.69683028665376,
        220.9460984245205,
        -275.9285104469687,
        138.3577518672690,
        -30.66479806614716,
        2.506628277459239,
    )
    b = (-54.47609879822406, 161.5858368580409, -155.6989798598866, 66.80131188771972, -13.28068155288572)
    c = (
        -0.007784894002430293,
        -0.3223964580411365,
        -2.400758277161838,
        -2.549732539343734,
        4.374664141464968,
        2.938163982698783,
    )
    d = (0.007784695709041462, 0.3224671290700398, 2.445134137142996, 3.754408661907416)
    lo, hi = 0.02425, 1 - 0.02425
    if p < lo:
        q = math.sqrt(-2 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    if p > hi:
        q = math.sqrt(-2 * math.log(1 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1
        )
    q = p - 0.5
    r = q * q
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * q
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    )


def fit_sigma(mean_views: float, top_views: float, n: int) -> float | None:
    """Spread of log-views implied by the mean and the best of n clips. None if not identifiable."""
    if n < 30 or mean_views <= 0 or top_views <= mean_views:
        return None
    z = _inv_phi(1 - 1 / (n + 1))
    gap = math.log(top_views / mean_views)  # = s*z - s^2/2
    disc = z * z - 2 * gap
    s = z - math.sqrt(disc) if disc > 0 else z
    return min(max(s, SIGMA_RANGE[0]), SIGMA_RANGE[1])


def lognormal_payout(
    median: float, sigma: float, rate_per_k: float, threshold: float, cap: float | None
) -> tuple[float, float]:
    """(expected payout, P(paid)) for views ~ LogNormal(ln median, sigma)."""
    if median <= 0 or rate_per_k <= 0:
        return 0.0, 0.0
    mu = math.log(median)
    mean = math.exp(mu + sigma * sigma / 2)

    def p_above(v: float) -> float:
        return 1.0 if v <= 0 else 1 - _phi((math.log(v) - mu) / sigma)

    def partial_mean(a: float, b: float) -> float:  # E[V; a <= V < b]
        ua = -math.inf if a <= 0 else (math.log(a) - mu - sigma * sigma) / sigma
        ub = math.inf if b == math.inf else (math.log(b) - mu - sigma * sigma) / sigma
        fa = 0.0 if ua == -math.inf else _phi(ua)
        fb = 1.0 if ub == math.inf else _phi(ub)
        return mean * max(0.0, fb - fa)

    a = max(threshold, 0.0)
    b = math.inf if not cap else cap / rate_per_k * 1000
    p_paid = p_above(a)
    if b <= a:  # cap below the floor: every paid clip earns the cap
        return (cap or 0.0) * p_paid, p_paid
    ev = rate_per_k / 1000 * partial_mean(a, b)
    if b != math.inf:
        ev += cap * p_above(b)
    return ev, p_paid


def _mean_views(c: Campaign) -> float | None:
    if c.total_views and c.approved_clips:
        return c.total_views / c.approved_clips
    # listing-only records: spent / rate is views paid for (a lower bound on views)
    if c.budget_spent_usd and c.approved_clips and c.cpm_usd > 0:
        return c.budget_spent_usd / c.cpm_usd * 1000 / c.approved_clips
    return None


def build_prior(campaigns: list[Campaign]) -> Prior:
    """Marketplace-wide typical mean views per clip (median across campaigns with data)."""
    means = [m for c in campaigns if (c.approved_clips or 0) >= 30 and (m := _mean_views(c))]
    if not means:
        return Prior(mean_views=8_000.0)
    sigmas = [
        s
        for c in campaigns
        if c.top_clips
        and (m := _mean_views(c))
        and (s := fit_sigma(m, c.top_clips[0].views, c.approved_clips or 0))
    ]
    return Prior(
        mean_views=statistics.median(means),
        sigma=statistics.median(sigmas) if len(sigmas) >= 5 else DEFAULT_SIGMA,
        n_campaigns=len(means),
    )


def _window(c: Campaign, days: int, skip: int = 0) -> tuple[int, int, int]:
    pts = c.daily[: len(c.daily) - skip] if skip else c.daily
    pts = pts[-days:]
    return sum(p.views for p in pts), sum(p.approved for p in pts), len(pts)


LANG_NAMES = {"en": "English", "es": "Spanish", "pt": "Portuguese", "fr": "French", "de": "German"}
_STOPWORDS = {
    "en": frozenset(
        [
            "the",
            "and",
            "to",
            "of",
            "for",
            "with",
            "your",
            "you",
            "is",
            "on",
            "in",
            "this",
            "get",
            "our",
            "are",
            "be",
            "will",
            "it",
            "that",
            "from",
        ]
    ),
    "es": frozenset(
        [
            "el",
            "la",
            "los",
            "las",
            "de",
            "que",
            "y",
            "en",
            "por",
            "para",
            "con",
            "una",
            "un",
            "es",
            "cada",
            "visitas",
            "del",
            "al",
            "se",
            "su",
            "más",
            "como",
            "tu",
        ]
    ),
    "pt": frozenset(
        [
            "o",
            "os",
            "as",
            "de",
            "que",
            "e",
            "em",
            "para",
            "com",
            "uma",
            "um",
            "é",
            "não",
            "mais",
            "você",
            "do",
            "da",
            "dos",
            "das",
            "visualizações",
            "seu",
        ]
    ),
    "fr": frozenset(
        [
            "le",
            "la",
            "les",
            "de",
            "des",
            "et",
            "en",
            "pour",
            "avec",
            "une",
            "un",
            "est",
            "vous",
            "du",
            "au",
            "sur",
            "pas",
            "vues",
            "votre",
        ]
    ),
    "de": frozenset(
        [
            "der",
            "die",
            "das",
            "und",
            "mit",
            "für",
            "ein",
            "eine",
            "ist",
            "nicht",
            "auf",
            "zu",
            "den",
            "von",
            "sie",
            "du",
            "aufrufe",
            "dein",
        ]
    ),
}


def guess_language(text: str) -> str | None:
    """Rough language of a campaign brief from stopword counts. None when unclear."""
    text = re.sub(r"https?://\S+|www\.\S+|@\w+", " ", text.lower())  # ".com" is Portuguese for "with"
    words = re.findall(r"[a-zà-ÿ]+", text)
    if len(words) < 4:
        return None
    counts = {lang: sum(w in sw for w in words) for lang, sw in _STOPWORDS.items()}
    best = max(counts, key=lambda k: counts[k])
    if counts[best] < 3:
        return None
    if best != "en" and counts[best] < counts["en"] * 1.3:
        return None  # mixed or mostly English
    return best


def score_campaign(
    c: Campaign,
    prior: Prior,
    *,
    view_factor: float = 1.0,
    languages: tuple[str, ...] = ("en",),
    now: datetime | None = None,
) -> Score:
    now = now or datetime.now(UTC)
    flags: list[str] = []
    notes: list[str] = []
    n = c.approved_clips or 0

    # --- view distribution ------------------------------------------------------------
    mean_all = _mean_views(c)
    v7, a7, d7 = _window(c, 7)
    recent = v7 / a7 if a7 >= 10 else None
    # geometric blend of lifetime and last-7-days views per clip
    mean_obs = math.sqrt(mean_all * recent) if mean_all and recent else (mean_all or recent)
    if mean_obs and n > 0:
        w = n / (n + SHRINK_K)
        mean = math.exp(w * math.log(mean_obs) + (1 - w) * math.log(prior.mean_views))
        evidence = "measured" if n >= 30 else "thin"
    else:
        mean = prior.mean_views
        evidence = "prior"
    sigma = None
    if c.top_clips and mean_all:
        sigma = fit_sigma(mean_all, max(t.views for t in c.top_clips), n)
    sigma = sigma or prior.sigma
    mean *= view_factor
    median = mean / math.exp(sigma * sigma / 2)

    threshold = c.threshold_views
    ev, p_paid = lognormal_payout(median, sigma, c.cpm_usd, threshold, c.max_payout_usd)
    p_viral = 1 - _phi((math.log(VIRAL_VIEWS) - math.log(median)) / sigma) if median > 0 else 0.0

    # --- timing: is there budget left long enough for a new clip to earn? -------------
    runway = None
    if c.budget_remaining_usd is not None and d7 >= 3 and v7 > 0:
        eff_rate = c.cpm_usd
        if c.total_views and c.budget_spent_usd:
            eff_rate = c.budget_spent_usd / (c.total_views / 1000)  # blended across platforms
        daily_spend = eff_rate * (v7 / d7) / 1000
        if daily_spend > 0:
            runway = c.budget_remaining_usd / daily_spend
    if c.ends_at:
        days_left = (c.ends_at - now).total_seconds() / 86400
        runway = days_left if runway is None else min(runway, days_left)
    if runway is not None:
        f_runway = min(max(runway / RUNWAY_FULL_DAYS, 0.1), 1.0)
        if runway < 2:
            flags.append(f"budget runs out in ~{runway:.1f} days")
    else:
        f_runway = 1.0
    if c.budget_remaining_usd is not None:
        if c.budget_remaining_usd < 50:
            flags.append("budget nearly gone")
        f_runway *= min(max(c.budget_remaining_usd / 300, 0.1), 1.0)

    # --- momentum ---------------------------------------------------------------------
    momentum = None
    prev_v, _, prev_d = _window(c, 7, skip=7)
    if d7 >= 5 and prev_d >= 5 and prev_v > 0:
        momentum = (v7 / d7) / (prev_v / prev_d)
    f_momentum = math.sqrt(min(max(momentum, 0.6), 1.5)) if momentum else 1.0

    # --- fit ----------------------------------------------------------------------------
    f_fit = 1.0
    if n >= 30 and d7 >= 5 and a7 == 0:
        # Old clips still earn, but nobody's new clip got approved: reviews stalled, budget
        # reserved, or the brand stopped accepting. Don't bet on it until it moves again.
        f_fit *= 0.5
        flags.append("no new clips approved in 7 days")
    if c.launched_at and n < 30:
        age = (now - c.launched_at).total_seconds() / 86400
        if age > 14:
            notes.append(f"slow: only {n} approved clips in {age:.0f} days")
        else:
            notes.append(f"launched {age:.0f} days ago")
    if c.requires_application:
        f_fit *= 0.85
        flags.append("apply first")
    if c.geo_priced:
        flags.append("rate depends on audience country")
    lang = guess_language(f"{c.title}\n{c.description}")
    if lang and lang not in languages:
        flags.append(f"{LANG_NAMES[lang]}-language content")
    if c.cpm_min_usd is not None and c.cpm_min_usd < c.cpm_usd * 0.75:
        by_platform = ", ".join(
            f"{p} ${r:g}" for p, r in sorted(c.platform_cpm_usd.items(), key=lambda kv: -kv[1])
        )
        notes.append(
            f"rate per 1k views by platform: {by_platform}. Estimates assume your best-paying platform."
        )
    if threshold > 0:
        notes.append(f"pays from {threshold:,.0f} views (P={p_paid:.0%})")
    if evidence != "measured":
        notes.append(f"{n} approved clips so far: estimate leans on the marketplace prior")
    if not c.detail_fetched:
        notes.append("listing data only")

    return Score(
        score=ev * f_runway * f_momentum * f_fit,
        ev_per_clip_usd=ev,
        median_views=median,
        sigma=sigma,
        p_paid=p_paid,
        p_100k=p_viral,
        runway_days=runway,
        momentum=momentum,
        views_per_clip_recent=recent,
        evidence=evidence,
        flags=flags,
        notes=notes,
    )


def prescore(c: Campaign, prior: Prior) -> float:
    """Cheap rank from listing data, to choose which campaign pages to read in full."""
    mean = _mean_views(c) if (c.approved_clips or 0) >= 5 else None
    per_clip = c.cpm_usd * (mean or prior.mean_views) / 1000
    if c.max_payout_usd:
        per_clip = min(per_clip, c.max_payout_usd)
    budget = c.budget_remaining_usd if c.budget_remaining_usd is not None else 1000.0
    return per_clip * min(max(budget / 2000, 0.05), 1.0)
