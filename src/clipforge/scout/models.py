"""Marketplace-neutral campaign records and the scores computed from them."""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from ..models import utcnow


class DailyPoint(BaseModel):
    day: date
    views: int  # views gained across all of the campaign's clips that day
    approved: int  # clips approved that day


class TopClip(BaseModel):
    url: str
    views: int
    platform: str | None = None
    title: str | None = None


class Campaign(BaseModel):
    """One live campaign, normalised across marketplaces. Money is in USD."""

    marketplace: str  # "contentrewards" | "vyro"
    id: str
    url: str
    title: str
    brand: str | None = None
    kind: str = "clipping"  # clipping | ugc | other
    category: str | None = None
    status: str = "active"
    platforms: list[str] = Field(default_factory=list)
    requires_application: bool = False

    # pay
    cpm_usd: float  # best rate per 1,000 views on any platform you post to
    cpm_min_usd: float | None = None  # lowest platform rate (some pay less on YouTube)
    platform_cpm_usd: dict[str, float] = Field(default_factory=dict)
    min_payout_usd: float | None = None  # clip earns nothing below this
    min_views: int | None = None  # explicit view threshold, if the marketplace states one
    max_payout_usd: float | None = None  # cap per clip
    geo_priced: bool = False  # rate depends on where the audience is

    # budget
    budget_total_usd: float | None = None
    budget_spent_usd: float | None = None
    budget_remaining_usd: float | None = None

    # performance (Content Rewards publishes these; Vyro does not)
    creators: int | None = None
    approved_clips: int | None = None
    total_views: int | None = None
    daily: list[DailyPoint] = Field(default_factory=list)
    top_clips: list[TopClip] = Field(default_factory=list)

    launched_at: datetime | None = None
    ends_at: datetime | None = None
    description: str = ""
    source_links: list[str] = Field(default_factory=list)  # where the content to clip lives
    detail_fetched: bool = False  # True when the per-campaign page was read (full metrics)

    # posting rules, where the marketplace publishes them (Vyro does; Content Rewards keeps its
    # rule text behind /api/, which robots.txt disallows, so these stay empty there)
    required_hashtags: list[str] = Field(default_factory=list)  # "#tag"
    disclosure_hashtags: list[str] = Field(default_factory=list)  # paid-post disclosure, e.g. "#ad"
    required_mentions: list[str] = Field(default_factory=list)  # "@handle"
    min_length_s: float | None = None
    max_length_s: float | None = None
    requirements_raw: dict = Field(default_factory=dict)  # marketplace's own requirements object

    @property
    def threshold_views(self) -> float:
        """Views a clip needs before it pays anything."""
        need = float(self.min_views or 0)
        if self.min_payout_usd and self.cpm_usd > 0:
            need = max(need, self.min_payout_usd / self.cpm_usd * 1000)
        return need


class Score(BaseModel):
    """How good a campaign is for us right now. See scoring.py for the model."""

    score: float  # ranking key: expected USD per clip x timing factors
    ev_per_clip_usd: float  # expected payout of one clip
    median_views: float  # typical clip on this campaign
    sigma: float  # spread of log-views (how hit-driven it is)
    p_paid: float  # chance a clip clears the payout threshold
    p_100k: float  # chance a clip passes 100k views ("blows up")
    runway_days: float | None  # days until the budget runs out at the recent spend rate
    momentum: float | None  # last 7 days of views vs the 7 before (1.0 = flat)
    views_per_clip_recent: float | None
    evidence: str  # "measured" | "thin" | "prior"
    flags: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ScoredCampaign(BaseModel):
    campaign: Campaign
    score: Score
    rank: int = 0
    is_new: bool = False  # not in the previous report


class ScoutReport(BaseModel):
    generated_at: datetime = Field(default_factory=utcnow)
    marketplaces: dict[str, int] = Field(default_factory=dict)  # campaigns read per marketplace
    errors: list[str] = Field(default_factory=list)
    platforms: list[str] = Field(default_factory=list)
    ranked: list[ScoredCampaign] = Field(default_factory=list)  # proven: measured view data
    unproven: list[ScoredCampaign] = Field(default_factory=list)  # new or no view data yet
    skipped: dict[str, int] = Field(default_factory=dict)  # reason -> count
    view_factor: float | None = None  # your reach vs. the average clipper, as used for this ranking
    view_factor_source: str | None = None  # "measured" (from logged posts) | "setting" (scout_view_factor)
    prior_mean_views: float | None = None  # marketplace-typical mean views per clip
    prior_sigma: float | None = None
