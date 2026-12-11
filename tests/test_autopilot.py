"""Autopilot planning and the scout's offline-run protection."""

from __future__ import annotations

from clipforge import autopilot as ap
from clipforge.scout.models import Campaign, Score, ScoredCampaign, ScoutReport
from clipforge.scout.run import load_latest, save_report


def _sc(i: int, ev: float, *, links=(), app=False, evidence="measured", runway=30.0, p=0.8) -> ScoredCampaign:
    c = Campaign(
        marketplace="contentrewards", id=str(i), url=f"https://contentrewards.com/c/{i}", title=f"Campaign {i}",
        cpm_usd=2.0, platforms=["tiktok"], source_links=list(links), requires_application=app,
    )  # fmt: skip
    s = Score(score=ev, ev_per_clip_usd=ev, median_views=1000, sigma=1.5, p_paid=p, p_100k=0.01,
              runway_days=runway, momentum=1.0, views_per_clip_recent=None, evidence=evidence)  # fmt: skip
    return ScoredCampaign(campaign=c, score=s, rank=i)


def _lister(link):
    return [
        {"url": f"{link}/v-short", "title": "short", "duration": 120},  # too short for 3+ moments
        {"url": f"{link}/v1", "title": "ep 1", "duration": 3000},
        {"url": f"{link}/v2", "title": "ep 2", "duration": 2400},
    ]


def test_likelihood_discounts_thin_data_short_runway_and_stalls():
    base = ap.likelihood(_sc(1, 50))
    assert ap.likelihood(_sc(1, 50, evidence="thin")) < base
    assert ap.likelihood(_sc(1, 50, runway=2)) < base
    stalled = _sc(1, 50)
    stalled.score.flags.append("stalled: no new approvals in 7 days")
    assert ap.likelihood(stalled) < base


def test_plan_picks_best_campaigns_with_sources_and_skips_used(settings):
    yt = "https://www.youtube.com/@show"
    report = ScoutReport(
        marketplaces={"contentrewards": 4},
        ranked=[
            _sc(1, 90),  # best, but no source link
            _sc(2, 60, links=[yt]),
            _sc(3, 80, links=["https://www.youtube.com/@apply"], app=True),  # needs the brand's approval
            _sc(4, 20, links=["https://www.youtube.com/@other"]),
        ],
    )
    st = ap.load_state(settings)
    plan = ap.make_plan(settings, report, st, max_videos=2, lister=_lister)
    assert [p.campaign.campaign.id for p in plan.picks] == ["2", "4"]
    assert plan.picks[0].videos[0]["url"] == f"{yt}/v1"  # newest long-form, not the short
    assert [s.campaign.id for s in plan.needs_source] == ["1"]

    ap.record_run(settings, plan, [{"url": f"{yt}/v1", "campaign_url": "x", "job_id": "j"}])
    again = ap.make_plan(settings, report, ap.load_state(settings), max_videos=1, lister=_lister)
    assert again.picks[0].videos[0]["url"] == f"{yt}/v2"  # never clips the same video twice

    ap.add_source(settings, report.ranked[0].campaign.url, "https://www.youtube.com/@sartain")
    ap.set_joined(settings, report.ranked[2].campaign.url, True)
    st = ap.load_state(settings)
    plan = ap.make_plan(settings, report, st, max_videos=3, lister=_lister)
    assert [p.campaign.campaign.id for p in plan.picks][:2] == ["1", "3"]  # saved source + joined
    assert ap.is_joined(st, report.ranked[2].campaign.url)


def test_job_params_use_the_campaign_page_as_proof(settings):
    s = _sc(7, 30, links=["https://youtu.be/abc"])
    p = ap.job_params(settings, s, scorer="local", clips_per_video=4)
    assert p["rights"] == "creator_campaign" and p["proof"] == s.campaign.url and p["niche"] == "auto"


def test_offline_scout_run_keeps_the_last_good_list(settings):
    good = ScoutReport(marketplaces={"contentrewards": 3}, ranked=[_sc(1, 10)])
    save_report(settings, good)
    empty = ScoutReport(marketplaces={"contentrewards": 0, "vyro": 0}, errors=["DNS down"])
    out = save_report(settings, empty)
    assert out.get("kept_latest") == "1"
    assert len(load_latest(settings).ranked) == 1


def test_autopilot_buttons_send_json_bodies(settings):
    """Every autopilot button posts a JSON body; a regression once made FastAPI read it as a query param."""
    from fastapi.testclient import TestClient

    from clipforge.api import create_app

    class _Q:
        def start(self): ...
        def stop(self): ...
        def enqueue(self, job_id): ...

    h = {"X-ClipForge": "1"}
    url = "https://contentrewards.com/c/1"
    with TestClient(create_app(settings, queue=_Q())) as client:
        for path in ("/api/autopilot/joined", "/api/autopilot/skip"):
            r = client.post(path, headers=h, json={"campaign_url": url})
            assert r.status_code == 200, r.text
        r = client.post("/api/autopilot/source", headers=h,
                        json={"campaign_url": url, "link": "https://www.youtube.com/@someone"})  # fmt: skip
        assert r.status_code == 200, r.text
        state = ap.load_state(settings)
        assert ap.key(url) in state["joined"] and ap.key(url) in state["skip"]
        bad = client.post("/api/autopilot/run", headers=h, json={"videos": 99})
        assert bad.status_code == 422 and "videos" in str(bad.json()["detail"])
