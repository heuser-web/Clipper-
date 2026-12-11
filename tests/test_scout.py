"""Campaign scout: page parsing, the payout model, ranking, reports and scheduling.

Pages are synthetic but use the real wire format (Next.js flight rows inside
`self.__next_f.push` scripts), including the two quirks that broke an earlier parser:
text rows with no trailing newline, and hint rows with no id.
"""

from __future__ import annotations

import json
import math
import plistlib
import random
import statistics
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from clipforge.config import Settings
from clipforge.scout import contentrewards, nextdata, schedule, vyro
from clipforge.scout.http import FetchError, PoliteFetcher
from clipforge.scout.models import Campaign, DailyPoint, TopClip
from clipforge.scout.report import render_markdown
from clipforge.scout.run import load_latest, rescore_latest, run_scout, save_report
from clipforge.scout.scoring import (
    Prior,
    fit_sigma,
    guess_language,
    lognormal_payout,
    score_campaign,
)

NOW = datetime(2026, 12, 10, 4, 30, tzinfo=UTC)
PLATFORMS = ["tiktok", "instagram", "youtube"]


# --------------------------------------------------------------------------- page builders


def flight_html(*rows: str) -> str:
    payload = "".join(rows)
    cut = len(payload) // 2  # two chunks, split mid-row, like the real pages
    chunks = [payload[:cut], payload[cut:]]
    scripts = "".join(f"<script>self.__next_f.push([1,{json.dumps(c)}])</script>" for c in chunks)
    return f"<!DOCTYPE html><html><body>{scripts}</body></html>"


def text_row(row_id: str, text: str) -> str:
    return f"{row_id}:T{len(text.encode('utf-8')):x},{text}"  # no newline after T rows


def json_row(row_id: str, value: object) -> str:
    return f"{row_id}:{json.dumps(value)}\n"


PREAMBLE = (
    '0:{"P":null,"b":"build"}\n'
    ':HL["https://contentrewards.com/x.css","style"]\n'
    '1:I["123",["static/chunk.js"],"default"]\n'
)


def card(cid: str, **kw) -> dict:
    base = {
        "id": cid,
        "title": f"Campaign {cid}",
        "brand": "Brand",
        "category": "Gaming",
        "platforms": ["tiktok", "instagram", "youtube"],
        "requiresApplication": False,
        "availableBudgetRaw": 4000.0,
        "budgetSpentRaw": 1000.0,
        "budgetTotalRaw": 5000.0,
        "creatorCountRaw": 30,
        "submissionCountRaw": 100,
        "payoutSortRaw": 1.0,
        "maxPayoutCents": 50000,
        "launchedAtMs": int((NOW - timedelta(days=20)).timestamp() * 1000),
        "opensAt": None,
        "type": "cpm",
        "description": "Get paid to clip. Source: https://www.youtube.com/@creator",
    }
    base.update(kw)
    return base


def listing_page(cards: list[dict], *, next_page: int | None) -> str:
    half = len(cards) // 2
    tree = [
        "$",
        "$L6",
        None,
        {
            "initialResults": [
                {"campaigns": cards[:half], "nextCursor": "abc", "pageIndex": 0},
                {"campaigns": cards[half:], "nextCursor": None, "pageIndex": 1},
            ]
        },
    ]
    link = f'<a href="/c/discover/clipping?page={next_page}">next</a>' if next_page else ""
    return flight_html(PREAMBLE, text_row("a4", "Intro — “quoted” text"), json_row("a5", tree)).replace(
        "</body>", link + "</body>"
    )


def chart(days: int, views_per_day: int, approved_per_day: int, end: date | None = None) -> list[dict]:
    end = end or NOW.date()
    pts = []
    for i in range(days, -1, -1):  # last bucket = today (partial)
        d = end - timedelta(days=i)
        pts.append(
            {
                "bucket": f"{d.isoformat()}T00:00:00.000Z",
                "totalViews": views_per_day,
                "approvedSubmissionCount": approved_per_day,
            }
        )
    return pts


def detail_page(cid: str, **kw) -> str:
    data = {
        "id": cid,
        "status": "active",
        "contentTypes": ["clipping"],
        "budgetCents": 500000,
        "geoPriced": False,
        "launchDate": (NOW - timedelta(days=20)).isoformat(),
        "description": "Clip the podcast: https://www.youtube.com/@creator",
        "referenceMaterials": [{"url": "https://drive.example.com/assets"}],
        "payouts": [
            {
                "platform": "tiktok",
                "rateCents": 100,
                "minPayoutCents": 500,
                "maxPayoutCents": 50000,
                "payoutType": "cpm",
            },
            {
                "platform": "instagram",
                "rateCents": 100,
                "minPayoutCents": 500,
                "maxPayoutCents": 50000,
                "payoutType": "cpm",
            },
            {
                "platform": "youtube",
                "rateCents": 50,
                "minPayoutCents": 500,
                "maxPayoutCents": 50000,
                "payoutType": "cpm",
            },
        ],
        "metrics": {
            "approvedSubmissionCount": 300,
            "budgetSpentCents": 100000,
            "creatorCount": 40,
            "totalViews": 3_000_000,
            "metricsUpdatedAt": NOW.isoformat(),
            "chartPoints": chart(20, 150_000, 15),
            "topClips": [
                {
                    "postUrl": "https://www.tiktok.com/@a/video/1",
                    "totalViews": 600_000,
                    "platform": "tiktok",
                    "title": "best",
                },
                {
                    "postUrl": "https://www.tiktok.com/@b/video/2",
                    "totalViews": 200_000,
                    "platform": "tiktok",
                    "title": "2nd",
                },
            ],
        },
    }
    data.update(kw)
    queries = {
        "state": {
            "queries": [
                {
                    "dehydratedAt": 1,
                    "state": {"data": {"id": "me"}},
                    "queryKey": ["user", "me"],
                    "queryHash": '["user","me"]',
                },
                {
                    "dehydratedAt": 1,
                    "state": {"data": data},
                    "queryKey": "$42:props:state:queries:1:queryKey",  # flight back-reference, not a list
                    "queryHash": json.dumps(["campaigns", "discover-card", cid], separators=(",", ":")),
                },
            ]
        }
    }
    return flight_html(PREAMBLE, text_row("b1", "x" * 50), json_row("b2", ["$", "$L9", None, queries]))


VYRO_ITEM = {
    "id": "v1",
    "slug": "show-clips-AB12",
    "type": "clipping",
    "name": "Show Clips",
    "workspace": {"name": "Network"},
    "targeting": {"languages": ["en"], "platforms": ["youtube", "tiktok", "instagram"]},
    "payoutModel": {"model": "CPM", "payRate": 2, "platformRates": {}},
    "budget": {"value": 4000, "spent": 500, "remaining": 3500},
    "visibility": "public",
    "isLocked": False,
    "requirements": {
        "minViewsPerClip": 5000,
        "text": {
            "hashtags": ["#ShowName", "ShowName", " #Clips "],
            "ftcDisclosureHashtags": ["#NetworkPartner"],
        },
        "video": {"minLength": 15},
    },
    "media": {"links": [{"url": "https://f.io/abc"}]},
    "status": {"id": "active"},
    "startDate": (NOW - timedelta(days=2)).isoformat(),
    "endDate": (NOW + timedelta(days=9)).isoformat(),
}


def vyro_page(*items: dict) -> str:
    return flight_html(PREAMBLE, json_row("c1", ["$", "$Lc2", None, {"campaigns": list(items)}]))


class FakeFetcher:
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.calls: list[str] = []

    def get(self, url: str) -> str:
        self.calls.append(url)
        if url not in self.pages:
            raise FetchError(f"{url}: HTTP 404")
        return self.pages[url]


# --------------------------------------------------------------------------- parsing


def test_flight_parser_handles_text_rows_and_hint_rows():
    html = listing_page([card("a"), card("b")], next_page=None)
    values = nextdata.flight_values(nextdata.flight_payload(html))
    assert any(isinstance(v, list) and v[:2] == ["$", "$L6"] for v in values)
    assert {c["id"] for c in contentrewards.parse_listing(html)} == {"a", "b"}


def test_flight_parser_falls_back_on_unknown_format():
    payload = "garbage that is not a row\n5:" + json.dumps({"campaigns": [card("z")], "pageIndex": 0}) + "\n"
    html = f"<script>self.__next_f.push([1,{json.dumps(payload)}])</script>"
    assert [c["id"] for c in contentrewards.parse_listing(html)] == ["z"]


def test_flight_dollar_escape_is_undone():
    # On the wire React sends a string that starts with "$" as "$$..." (to tell it apart from
    # "$L6"-style references). The parser must give back the real text.
    html = listing_page(
        [card("a", title="$$7,500 Show Clipping", budgetSpentLabel="$$36.3K")], next_page=None
    )
    parsed = contentrewards.parse_listing(html)[0]
    assert parsed["title"] == "$7,500 Show Clipping" and parsed["budgetSpentLabel"] == "$36.3K"
    assert nextdata.unescape(["$L6", "$undefined", "$$x", "a$$b"]) == ["$L6", "$undefined", "$x", "a$$b"]


def test_card_to_campaign_maps_listing_fields():
    c = contentrewards.card_to_campaign(card("a", payoutSortRaw=1.5, opensAt="2026-12-20"))
    assert c.cpm_usd == 1.5 and c.max_payout_usd == 500 and c.budget_remaining_usd == 4000
    assert c.approved_clips == 100 and c.status == "scheduled"
    assert c.source_links == ["https://www.youtube.com/@creator"]
    assert c.url == "https://contentrewards.com/c/campaigns/a"


def test_apply_detail_reads_payouts_metrics_and_drops_partial_day():
    base = contentrewards.card_to_campaign(card("a"))
    c = contentrewards.apply_detail(base, detail_page("a"), ["tiktok", "youtube"])
    assert c.detail_fetched and c.status == "active" and c.kind == "clipping"
    assert c.platform_cpm_usd == {"tiktok": 1.0, "instagram": 1.0, "youtube": 0.5}
    assert c.cpm_usd == 1.0 and c.cpm_min_usd == 0.5  # only the platforms you post to
    assert c.min_payout_usd == 5.0 and c.threshold_views == 5000
    assert c.total_views == 3_000_000 and c.approved_clips == 300
    assert c.budget_total_usd == 5000 and c.budget_remaining_usd == 4000
    assert len(c.daily) == 20 and c.daily[-1].day == NOW.date() - timedelta(days=1)
    assert c.top_clips[0].views == 600_000
    assert "https://drive.example.com/assets" in c.source_links


def test_apply_detail_rejects_page_without_data():
    base = contentrewards.card_to_campaign(card("a"))
    with pytest.raises(FetchError, match="no campaign data"):
        contentrewards.apply_detail(base, flight_html(PREAMBLE), PLATFORMS)


def test_fetch_listing_follows_pages_and_skips_non_cpm():
    pages = {
        contentrewards.LISTING.format(page=1): listing_page([card("a"), card("b")], next_page=2),
        contentrewards.LISTING.format(page=2): listing_page(
            [card("c"), card("d", type="pool")], next_page=None
        ),
    }
    camps, errors = contentrewards.fetch_listing(FakeFetcher(pages), max_pages=5)
    assert {c.id for c in camps} == {"a", "b", "c"} and errors == []


def test_vyro_parses_public_campaigns_and_skips_locked():
    locked = VYRO_ITEM | {"slug": "locked-1", "isLocked": True}
    flat = VYRO_ITEM | {"slug": "flat-1", "payoutModel": {"model": "FLAT", "payRate": 50}}
    camps, skipped = vyro.parse_campaigns(vyro_page(VYRO_ITEM, locked, flat), PLATFORMS)
    assert [c.id for c in camps] == ["show-clips-AB12"]
    c = camps[0]
    assert c.cpm_usd == 2 and c.min_views == 5000 and c.budget_remaining_usd == 3500
    assert c.ends_at is not None and c.source_links == ["https://f.io/abc"]
    assert c.required_hashtags == ["#ShowName", "#Clips"] and c.disclosure_hashtags == ["#NetworkPartner"]
    assert c.required_mentions == [] and c.min_length_s == 15 and c.max_length_s is None
    assert c.requirements_raw["minViewsPerClip"] == 5000
    assert skipped == {"private or locked": 1, "not CPM": 1}


# --------------------------------------------------------------------------- payout model


def test_lognormal_payout_matches_simulation():
    rng = random.Random(7)
    median, sigma, rate, threshold, cap = 5000.0, 1.6, 1.5, 4000.0, 60.0
    sims = [median * math.exp(sigma * rng.gauss(0, 1)) for _ in range(200_000)]
    pays = [0.0 if v < threshold else min(cap, rate * v / 1000) for v in sims]
    ev, p_paid = lognormal_payout(median, sigma, rate, threshold, cap)
    assert ev == pytest.approx(statistics.fmean(pays), rel=0.02)
    assert p_paid == pytest.approx(sum(v >= threshold for v in sims) / len(sims), abs=0.005)


def test_lognormal_payout_edge_cases():
    assert lognormal_payout(0, 1.5, 1.0, 0, None) == (0.0, 0.0)
    ev, p = lognormal_payout(1000, 1.0, 1.0, 0, None)  # no floor, no cap: rate x mean
    assert p == 1.0 and ev == pytest.approx(1000 * math.exp(0.5) / 1000)
    ev, p = lognormal_payout(1000, 1.0, 1.0, 50_000, 10.0)  # cap below the floor
    assert ev == pytest.approx(10.0 * p)


def test_fit_sigma_recovers_spread_from_mean_and_max():
    rng = random.Random(3)
    for true_sigma in (1.4, 2.0, 2.6):
        n = 400
        vals = [3000 * math.exp(true_sigma * rng.gauss(0, 1)) for _ in range(n)]
        est = fit_sigma(statistics.fmean(vals), max(vals), n)
        assert est == pytest.approx(true_sigma, abs=0.5)
    assert fit_sigma(1000, 5000, 10) is None  # too few clips
    assert fit_sigma(1000, 900, 100) is None  # top below mean: inconsistent data


def _campaign(**kw) -> Campaign:
    base = dict(
        marketplace="contentrewards", id="x", url="https://contentrewards.com/c/campaigns/x", title="Clip the show",
        description="Get paid to clip the show and post it to your page.", cpm_usd=1.0, min_payout_usd=2.0,
        max_payout_usd=300.0, budget_remaining_usd=5000.0, budget_spent_usd=2000.0, approved_clips=200,
        total_views=2_000_000, creators=40, detail_fetched=True,
        daily=[DailyPoint(day=NOW.date() - timedelta(days=i), views=100_000, approved=10) for i in range(14, 0, -1)],
        top_clips=[TopClip(url="https://t/1", views=400_000)],
    )  # fmt: skip
    base.update(kw)
    return Campaign(**base)


PRIOR = Prior(mean_views=7000.0, sigma=1.6)


def test_score_rewards_higher_rate_and_penalises_short_runway():
    good = score_campaign(_campaign(), PRIOR, now=NOW)
    pricier = score_campaign(_campaign(cpm_usd=2.0), PRIOR, now=NOW)
    assert pricier.ev_per_clip_usd > good.ev_per_clip_usd
    assert good.evidence == "measured" and 0 < good.p_paid <= 1

    # $100/day burn (100k views/day at $1/1k): $150 left is 1.5 days of budget
    short = score_campaign(_campaign(budget_remaining_usd=150.0), PRIOR, now=NOW)
    assert short.runway_days == pytest.approx(1.5)
    assert short.score < good.score / 3
    assert any("runs out" in f for f in short.flags)


def test_score_flags_stalled_campaigns():
    stalled_daily = [
        DailyPoint(day=NOW.date() - timedelta(days=i), views=50_000, approved=0) for i in range(7, 0, -1)
    ]
    s = score_campaign(_campaign(daily=stalled_daily), PRIOR, now=NOW)
    assert "no new clips approved in 7 days" in s.flags


def test_thin_data_shrinks_toward_prior():
    hot = _campaign(
        approved_clips=3, total_views=3_000_000, daily=[], top_clips=[]
    )  # 1M views/clip on 3 clips
    s = score_campaign(hot, PRIOR, now=NOW)
    assert s.evidence == "thin"
    raw_mean = 1_000_000
    assert s.median_views * math.exp(s.sigma**2 / 2) < raw_mean / 5


def test_view_factor_lowers_expectations():
    avg = score_campaign(_campaign(), PRIOR, now=NOW)
    new_account = score_campaign(_campaign(), PRIOR, view_factor=0.3, now=NOW)
    assert new_account.median_views == pytest.approx(avg.median_views * 0.3)
    assert new_account.p_paid < avg.p_paid


@pytest.mark.parametrize(
    ("text", "lang"),
    [
        (
            "Gana $3 por cada mil vistas creando clips para la campaña oficial de la serie con audiencias de México",
            "es",
        ),
        ("Get paid to clip the podcast and post it to your page with the hashtag", "en"),
        (
            "Get paid to clip Hunter's content. https://www.instagram.com/x https://www.tiktok.com/@x https://youtube.com/x",
            None,
        ),
    ],
)
def test_guess_language(text, lang):
    assert guess_language(text) == lang


def test_foreign_language_campaign_is_flagged():
    es = _campaign(
        title="Clips Hablando",
        description="Gana dinero por cada mil visitas con los mejores clips de la semana para el canal",
    )
    assert "Spanish-language content" in score_campaign(es, PRIOR, now=NOW).flags
    assert not any("language" in f for f in score_campaign(es, PRIOR, languages=("en", "es"), now=NOW).flags)


# --------------------------------------------------------------------------- end to end


def _market(settings: Settings, *, extra_card: dict | None = None) -> FakeFetcher:
    cards = [
        card("big", submissionCountRaw=300),
        card("fresh", submissionCountRaw=2, launchedAtMs=int((NOW - timedelta(hours=10)).timestamp() * 1000)),
    ]
    cards += [card("tiny", availableBudgetRaw=0.0), card("x-only", platforms=["x"])]
    if extra_card:
        cards.append(extra_card)
    fresh_metrics = {
        "approvedSubmissionCount": 2, "budgetSpentCents": 500, "creatorCount": 2, "totalViews": 20_000,
        "metricsUpdatedAt": NOW.isoformat(), "chartPoints": chart(1, 10_000, 1), "topClips": [],
    }  # fmt: skip
    pages = {
        contentrewards.LISTING.format(page=1): listing_page(cards, next_page=None),
        contentrewards.DETAIL.format(id="big"): detail_page("big"),
        contentrewards.DETAIL.format(id="fresh"): detail_page("fresh", metrics=fresh_metrics),
        vyro.LISTING: vyro_page(VYRO_ITEM),
    }
    if extra_card:
        pages[contentrewards.DETAIL.format(id=extra_card["id"])] = detail_page(extra_card["id"])
    return FakeFetcher(pages)


def test_run_scout_ranks_and_separates_unproven(settings: Settings):
    fetcher = _market(settings)
    report = run_scout(settings, fetcher, now=NOW)
    assert report.marketplaces == {"contentrewards": 4, "vyro": 1}
    assert [s.campaign.id for s in report.ranked] == ["big"]
    assert {s.campaign.id for s in report.unproven} == {"fresh", "show-clips-AB12"}
    assert report.skipped["budget used up"] == 1
    assert report.skipped["pays only on platforms you don't post to"] == 1
    assert report.errors == []
    assert not any(u.endswith("/tiny") or u.endswith("/x-only") for u in fetcher.calls)  # never fetched
    assert report.ranked[0].score.ev_per_clip_usd > 0


def test_detail_errors_are_reported_not_fatal(settings: Settings):
    fetcher = _market(settings)
    del fetcher.pages[contentrewards.DETAIL.format(id="big")]
    report = run_scout(settings, fetcher, now=NOW)
    assert report.ranked == [] and any("big" in e for e in report.errors)
    assert {s.campaign.id for s in report.unproven} == {"fresh", "show-clips-AB12"}


def test_save_report_marks_new_campaigns_and_rescore_works_offline(settings: Settings):
    first = run_scout(settings, _market(settings), now=NOW - timedelta(days=1))
    save_report(settings, first)
    assert not any(s.is_new for s in first.ranked)  # first run: nothing to compare with

    second = run_scout(
        settings, _market(settings, extra_card=card("newbie", submissionCountRaw=250)), now=NOW
    )
    paths = save_report(settings, second)
    new = {s.campaign.id for s in second.ranked + second.unproven if s.is_new}
    assert new == {"newbie"}

    md = Path(paths["markdown"]).read_text(encoding="utf-8")
    assert "Best bets today" in md and "🆕" in md and "--rights creator_campaign --proof" in md
    assert load_latest(settings).generated_at == second.generated_at

    lower = settings.model_copy(update={"scout_view_factor": 0.3})
    again = rescore_latest(lower)
    before = {s.campaign.id: s.score.median_views for s in second.ranked}
    for s in again.ranked:
        assert s.score.median_views == pytest.approx(before[s.campaign.id] * 0.3)


def test_render_markdown_without_results():
    from clipforge.scout.models import ScoutReport

    md = render_markdown(ScoutReport(generated_at=NOW, errors=["contentrewards listing page 1: HTTP 503"]))
    assert "Problems this run" in md and "Nothing with enough history today" in md


# --------------------------------------------------------------------------- http + schedule + config


def test_polite_fetcher_obeys_robots_and_retries():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-Agent: *\nAllow: /\nDisallow: /api/\n")
        if req.url.path == "/flaky" and seen.count("/flaky") == 1:
            return httpx.Response(429, headers={"Retry-After": "3"})
        return httpx.Response(200, text="ok")

    sleeps: list[float] = []
    f = PoliteFetcher(
        "TestBot/1.0",
        delay_s=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=sleeps.append,
    )
    with pytest.raises(FetchError, match="robots.txt disallows"):
        f.get("https://example.com/api/campaigns")
    assert f.get("https://example.com/flaky") == "ok"
    assert seen.count("/robots.txt") == 1 and seen.count("/flaky") == 2
    assert sleeps and max(sleeps) >= 3


CR_ROBOTS = """User-Agent: *
Allow: /
Disallow: /api/
Disallow: /home$
Disallow: /home/
Disallow: /share/*/private

User-Agent: GPTBot
User-Agent: ClaudeBot
Allow: /
Disallow: /api/
Disallow: /c/
"""


@pytest.mark.parametrize(
    ("agent", "url", "ok"),
    [
        ("ClipForgeScout/0.1 (x)", "https://contentrewards.com/c/discover/clipping?page=2", True),
        (
            "ClipForgeScout/0.1 (x)",
            "https://contentrewards.com/api/campaigns",
            False,
        ),  # longest match beats Allow: /
        ("ClipForgeScout/0.1 (x)", "https://contentrewards.com/home", False),
        ("ClipForgeScout/0.1 (x)", "https://contentrewards.com/homepage", True),  # $ anchors the end
        ("ClipForgeScout/0.1 (x)", "https://contentrewards.com/share/abc/private", False),  # * wildcard
        ("ClaudeBot/1.0", "https://contentrewards.com/c/discover", False),  # a named group replaces *
    ],
)
def test_robots_longest_match(agent, url, ok):
    from clipforge.scout.http import Robots

    assert Robots(CR_ROBOTS, agent).allowed(url) is ok


def test_polite_fetcher_does_not_retry_404():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(404) if req.url.path != "/robots.txt" else httpx.Response(404)

    f = PoliteFetcher(
        "TestBot/1.0",
        delay_s=0,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=lambda s: None,
    )
    with pytest.raises(FetchError, match="HTTP 404"):
        f.get("https://example.com/gone")
    assert f.requests == 1


def test_schedule_plist_and_time_parsing(settings: Settings):
    assert schedule.parse_time("07:05") == (7, 5)
    for bad in ("7", "25:00", "aa:bb"):
        with pytest.raises(Exception, match="HH:MM"):
            schedule.parse_time(bad)
    d = schedule.plist_dict(settings, 8, 30)
    assert d["Label"] == schedule.LABEL and d["StartCalendarInterval"] == {"Hour": 8, "Minute": 30}
    assert d["ProgramArguments"][-3:] == ["scout", "--notify", "--quiet"]
    plistlib.dumps(d)  # serialisable


def test_scout_settings_accept_comma_separated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CLIPFORGE_SCOUT_PLATFORMS", "TikTok, youtube")
    monkeypatch.setenv("CLIPFORGE_SCOUT_LANGUAGES", "en,es")
    s = Settings(_env_file=None, data_dir=tmp_path)
    assert s.scout_platforms == ["tiktok", "youtube"] and s.scout_languages == ["en", "es"]


# --------------------------------------------------------------------------- dashboard API


def test_scout_api_serves_latest_report_and_guards_runs(settings: Settings, monkeypatch):
    from fastapi.testclient import TestClient

    from clipforge.api import create_app
    from clipforge.scout import run as scout_run

    class NoQueue:
        name = "test"

        def start(self): ...
        def stop(self): ...
        def enqueue(self, job_id): ...

    with TestClient(create_app(settings, queue=NoQueue())) as client:
        empty = client.get("/api/scout").json()
        assert empty["report"] is None and empty["running"] is False

        save_report(settings, run_scout(settings, _market(settings), now=NOW))
        body = client.get("/api/scout").json()
        top = body["report"]["ranked"][0]
        assert top["id"] == "big" and top["ev"] > 0 and top["url"].startswith("https://contentrewards.com/")
        assert {"p_paid", "p_100k", "runway_days", "source_links", "top_clips"} <= top.keys()

        assert client.post("/api/scout/run").status_code == 403  # writes need the header

        import threading

        gate = threading.Event()
        calls = []

        def fake_run(s):
            calls.append(1)
            gate.wait(5)
            return run_scout(s, _market(s), now=NOW)

        monkeypatch.setattr(scout_run, "run_scout", fake_run)
        h = {"X-ClipForge": "1"}
        assert client.post("/api/scout/run", headers=h).status_code == 202
        assert client.get("/api/scout").json()["running"] is True
        assert client.post("/api/scout/run", headers=h).status_code == 409  # one at a time
        gate.set()
        for _ in range(100):
            if not client.get("/api/scout").json()["running"]:
                break
            threading.Event().wait(0.02)
        assert calls == [1] and client.get("/api/scout").json()["error"] is None


def test_find_campaign_resolves_proof_links(settings: Settings):
    from clipforge.scout.run import find_campaign

    assert find_campaign(settings, "https://contentrewards.com/c/campaigns/big") is None  # no report yet
    save_report(settings, run_scout(settings, _market(settings), now=NOW))
    c = find_campaign(settings, "https://contentrewards.com/c/campaigns/big/?ref=x")
    assert c is not None and c.id == "big" and c.description
    assert find_campaign(settings, "https://vyro.com/campaigns/show-clips-AB12").marketplace == "vyro"
    assert find_campaign(settings, "https://example.com/nope") is None
    assert find_campaign(settings, None) is None
