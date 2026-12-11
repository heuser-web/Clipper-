"""Niches, clip quality gates, punch-in zooms, caption emphasis and the posting coach."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text

from clipforge import coach, niches
from clipforge.api import create_app
from clipforge.captions.ass import build_ass, is_emphasis
from clipforge.captions.grouping import CapWord, Page
from clipforge.captions.presets import PRESETS
from clipforge.db import Post, add_missing_columns
from clipforge.models import Candidate, ScoreBreakdown, Sentence
from clipforge.pipeline.highlights import HighlightOptions, rank_candidates
from clipforge.pipeline.render import build_filtergraph, plan_zooms
from clipforge.pipeline.scoring import llm_component, rubric_quality

# --------------------------------------------------------------------------- niches


def test_detect_niche_from_title_and_transcript():
    text = "my girlfriend said women want a man who earns more. dating is hard, relationship advice " * 20
    nid, scores = niches.detect_niche("Women react to dating stats", text)
    assert nid == "relationships" and scores["relationships"] > scores["gaming"]
    assert niches.detect_niche("Episode 12", "we talked about stuff and things " * 50)[0] == "podcast"


def test_every_niche_is_usable():
    for n in niches.NICHES.values():
        assert n.preset in PRESETS, n.id
        assert n.ideal_s[0] < n.ideal_s[1]
        assert n.hashtags and all(t.startswith("#") for t in n.hashtags)
        assert n.label in niches.prompt_text(n)


# --------------------------------------------------------------------------- quality


def _cand(i: int, start: float, **scores) -> Candidate:
    b = {
        k: 7
        for k in (
            "hook_strength",
            "standalone_clarity",
            "emotional_intensity",
            "controversy_or_surprise",
            "payoff",
            "shareability",
            "rewatch_value",
        )
    }
    b.update(scores)
    return Candidate(
        id=f"c{i}", start=start, end=start + 30, start_sentence=0, end_sentence=0, hook_line="h", title="t",
        score_breakdown=ScoreBreakdown(**b), overall_score=scores.pop("overall", 0) if "overall" in scores else 0,
    )  # fmt: skip


def test_missing_overall_score_falls_back_to_the_rubric():
    b = ScoreBreakdown(hook_strength=9, payoff=8, standalone_clarity=8, shareability=9)
    q = rubric_quality(b)
    assert 8 < q < 9
    assert llm_component(0.0, q) == q  # the bug: a model that skipped overall_score ranked at 0
    assert llm_component(6.0, 8.0) == 7.0


def test_quality_gate_and_floor():
    sents = [Sentence(idx=0, start=0, end=5, text="Here is the thing nobody tells you.", w0=0, w1=7)]
    good = [_cand(i, i * 100.0) for i in range(4)]
    no_payoff = _cand(9, 900.0, payoff=2)
    opts = HighlightOptions(count=10, min_score=99, keep_min=3)
    kept, rejected = rank_candidates([*good, no_payoff], None, opts, sents)
    reasons = {r["id"]: r["reason"] for r in rejected}
    assert "quality gate" in reasons["c9"] and "payoff 2/10" in reasons["c9"]
    assert len(kept) == 3  # the floor drops the rest once keep_min is reached
    assert sum("quality floor" in r for r in reasons.values()) == 1
    assert all(c.quality > 0 for c in kept)


# --------------------------------------------------------------------------- edit


def _words(n: int, every: int = 6, gap: float = 0.0) -> list[CapWord]:
    out, t = [], 0.0
    for i in range(n):
        end_of_sentence = (i + 1) % every == 0
        out.append(CapWord(text="word." if end_of_sentence else "word", start=t, end=t + 0.4))
        t += 0.45 + (gap if end_of_sentence else 0)
    return out


def test_plan_zooms_alternates_and_punches_the_payoff():
    words = _words(60, every=8)  # ~27 s, a sentence every ~3.6 s
    dur = words[-1].end + 0.3
    spans = plan_zooms(words, dur, 1.12)
    assert spans, "expected punch-ins"
    assert spans[0][0] > 2.0  # the hook stays wide
    assert spans[-1][1] == round(dur, 3)  # punch in on the payoff
    for (a, b), (c, _d) in zip(spans, spans[1:], strict=False):
        assert b - a >= 1.2 and c > b  # held long enough, never overlapping
    assert plan_zooms(words, dur, 1.0) == []


def test_zoom_filtergraph_overlays_a_tighter_frame():
    g = build_filtergraph("c.ass", "/fonts", layout="center", zooms=[(3.0, 6.5), (10.0, 14.0)], zoom=1.12)
    assert "overlay=x=0:y=0:enable=between(t\\,3.000\\,6.500)+between(t\\,10.000\\,14.000)" in g
    assert "scale=w=1210:h=2150" in g
    plain = build_filtergraph("c.ass", "/fonts", layout="letterbox", zooms=[(3.0, 6.5)], zoom=1.12)
    assert "zm_" not in plain  # no zooms on the whole-frame layout


def test_emphasis_words_get_their_own_colour():
    assert (
        is_emphasis("$500,000") and is_emphasis("33%") and is_emphasis("Never") and not is_emphasis("table")
    )
    page = Page(words=[CapWord("You", 0.0, 0.3), CapWord("never", 0.3, 0.6), CapWord("win", 0.6, 0.9)])
    ass = build_ass([page], PRESETS["bold-pop"], duration=1.0)
    assert "\\fscx108" in ass  # "never" is emphasised while another word is active
    assert "\\fscx108" not in build_ass([page], PRESETS["minimal"], duration=1.0)


# --------------------------------------------------------------------------- coach


def test_prior_matrix_is_normalised_and_prefers_evenings_to_4am():
    for plat in coach.PLATFORMS:
        m = coach.prior_matrix(plat)
        assert len(m) == 7 and all(len(r) == 24 for r in m)
        assert math.isclose(sum(map(sum, m)) / 168, 1.0, rel_tol=1e-3)
        assert m[2][19] > 2 * m[2][4]
    gaming = coach.prior_matrix("tiktok", "gaming")
    business = coach.prior_matrix("tiktok", "business")
    assert gaming[5][21] / gaming[1][8] > business[5][21] / business[1][8]  # gamers: weekend nights


def _obs(platform: str, when: datetime, resid: float) -> coach.Obs:
    p = SimpleNamespace(variant="", caption_variant="", posted_at=when)
    return coach.Obs(post=p, platform=platform, views=1000, resid=resid, local=when, clip=None,  # type: ignore[arg-type]
                     kit_caption="Why? ", hashtags=["#a"], niche=None)  # fmt: skip


def test_personal_matrix_moves_toward_your_results_with_shrinkage():
    tz = coach.ZoneInfo("America/New_York")
    mon9 = datetime(2026, 12, 7, 9, 30, tzinfo=tz)  # a Monday morning
    prior = coach.prior_matrix("tiktok")
    one, _ = coach.personal_matrix("tiktok", None, [_obs("tiktok", mon9, 2.0)])
    many, n = coach.personal_matrix("tiktok", None, [_obs("tiktok", mon9, 2.0)] * 12)
    r = lambda m: m[0][9] / (sum(map(sum, m)) / 168)  # noqa: E731
    assert r(prior) < r(one) < r(many) and n == 12


def test_upcoming_slots_respect_daily_cap_and_gap():
    tz = coach.ZoneInfo("America/New_York")
    now = datetime(2026, 12, 7, 6, 0, tzinfo=tz)
    slots = coach.upcoming_slots(coach.prior_matrix("tiktok"), tz, now=now, days=3, per_day=2, min_gap_h=3)
    assert 6 <= len(slots) <= 8  # 3 days from Monday 7 am touch 4 calendar dates
    times = sorted(datetime.fromisoformat(s["at"]) for s in slots)
    assert all((b - a) >= timedelta(hours=3) for a, b in zip(times, times[1:], strict=False))
    assert all(sum(1 for t in times if t.date() == d) <= 2 for d in {t.date() for t in times})


def test_insights_need_a_real_gap_and_say_how_sure():
    tz = coach.ZoneInfo("America/New_York")
    evening = [_obs("tiktok", datetime(2026, 11, d, 19, tzinfo=tz), 1.0) for d in range(1, 9)]
    morning = [_obs("tiktok", datetime(2026, 11, d, 8, tzinfo=tz), -1.0) for d in range(1, 9)]
    found = coach.insights(evening + morning)
    eve = next(i for i in found if i["level"].startswith("evening"))
    assert eve["lift"] > 1.5 and eve["confidence"] in ("strong", "medium")
    assert coach.insights(evening[:2]) == []


def test_learn_weights_writes_file_and_activates_after_enough_posts(settings):
    rows = []
    for i in range(10):
        clip = SimpleNamespace(
            candidate=SimpleNamespace(
                final_score=50 + 3 * i, score_breakdown=ScoreBreakdown(hook_strength=i, payoff=5)
            )
        )
        o = _obs("tiktok", datetime(2026, 11, 1, 12, tzinfo=UTC), 0.2 * i)
        o.clip = clip  # type: ignore[assignment]
        rows.append(o)
    out = coach.learn_weights(settings, rows)
    saved = json.loads((settings.data_dir / "coach" / "weights.json").read_text())
    assert out["active"] and saved["active"]
    assert out["weights"]["hook_strength"] > coach.RESEARCH_WEIGHTS["hook_strength"]  # tracks views here
    assert out["score_beta"] > 0
    assert not coach.learn_weights(settings, rows[:3])["active"]


def test_expected_payout_uses_the_campaign_terms():
    camp = SimpleNamespace(cpm_usd=2.0, threshold_views=1000, max_payout_usd=100.0)
    hi = coach.expected_payout(camp, 20000)
    lo = coach.expected_payout(camp, 300)
    assert hi["usd"] > lo["usd"] > 0 and hi["p_paid"] > lo["p_paid"]
    assert coach.expected_payout(None, 5000) is None


# --------------------------------------------------------------------------- db + api


def test_add_missing_columns_upgrades_an_old_posts_table(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with eng.begin() as c:
        c.execute(
            text(
                "CREATE TABLE posts (id VARCHAR(32) PRIMARY KEY, source_id VARCHAR(64), clip_id VARCHAR(64))"
            )
        )
    added = add_missing_columns(eng)
    assert "posts.completion_pct" in added and "posts.hashtags" in added
    assert add_missing_columns(eng) == []
    assert Post.__table__.c.caption_variant is not None


class _Q:
    name = "test"

    def start(self): ...
    def stop(self): ...
    def enqueue(self, job_id): ...


def test_coach_and_niche_endpoints_work_with_no_posts(settings):
    with TestClient(create_app(settings, queue=_Q())) as client:
        c = client.get("/api/coach").json()
        assert c["plan"] == [] and set(c["heatmaps"]) == {"tiktok", "instagram", "youtube"}
        assert c["learning"]["active"] is False and c["timezone"] == "America/New_York"
        assert len(client.get("/api/niches").json()) == len(niches.NICHES)
        cfg = client.get("/api/config").json()
        assert cfg["picker_default"] == "heuristic"  # bad test key + no Ollama
        assert any(n["id"] == "relationships" for n in cfg["niches"])
        bad = client.post(
            "/api/sources", headers={"X-ClipForge": "1"},
            json={"urls": ["https://youtu.be/x"], "rights": "owned", "scorer": "heuristic", "niche": "nope"},
        )  # fmt: skip
        assert bad.status_code == 422 and "niche" in bad.json()["detail"]
