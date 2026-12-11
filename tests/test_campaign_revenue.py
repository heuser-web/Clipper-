"""Campaign briefs and checks, post text, hashtag lists, earnings and the dashboard endpoints for them."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from clipforge.api import create_app
from clipforge.campaigns import (
    CampaignBrief,
    blocking,
    brief_for_source,
    check_clip,
    length_bounds,
    parse_brief_text,
    save_brief,
)
from clipforge.db import Post, make_sessions
from clipforge.hashtags import HashtagPools, clean_pools, load_pools, pick_offline, save_pools
from clipforge.jobs import sync_clips
from clipforge.ledger import campaign_median_views, measured_view_factor, platform_of, summary
from clipforge.llm import LLMClient
from clipforge.models import (
    Candidate,
    ClipFiles,
    ClipRecord,
    Credit,
    Rights,
    RightsBasis,
    ScoreBreakdown,
    Transcript,
)
from clipforge.pipeline.highlights import HighlightOptions, detect_highlights, materialize
from clipforge.pipeline.metadata import apply_brief, assemble, edit_kit, generate_post_kit, load_kit
from clipforge.pipeline.sentences import build_sentences
from clipforge.scout.models import Campaign, Score, ScoredCampaign, ScoutReport, TopClip
from clipforge.scout.run import save_report
from clipforge.workspace import write_json

from .fakes import fake_llm_handler, make_words, podcast_text

H = {"X-ClipForge": "1"}
CAMPAIGN_URL = "https://vyro.com/campaigns/beast-games"


def _campaign(**kw) -> Campaign:
    base = dict(
        marketplace="vyro", id="beast-games", url=CAMPAIGN_URL, title="Beast Games S3", brand="Prime Video",
        platforms=["tiktok", "youtube"], cpm_usd=1.5, description="Clip the best moments. 20-60 seconds. Tag @primevideo.",
        required_hashtags=["#BeastGamesSeason3"], disclosure_hashtags=["#mrbeastpartner"], min_length_s=20,
        approved_clips=400, total_views=8_000_000, top_clips=[TopClip(url="https://t.co/x", views=2_000_000)],
    )  # fmt: skip
    return Campaign(**{**base, **kw})


def _score() -> Score:
    return Score(
        score=1, ev_per_clip_usd=1, median_views=5000, sigma=1.8, p_paid=0.5, p_100k=0.01,
        runway_days=10, momentum=1, views_per_clip_recent=None, evidence="measured",
    )  # fmt: skip


def _publish(settings, *campaigns):
    save_report(settings, ScoutReport(ranked=[ScoredCampaign(campaign=c, score=_score()) for c in campaigns]))


def _campaign_source(settings, make_source):
    ws = make_source(duration=300)
    src = ws.load_source()
    src.rights = Rights(basis=RightsBasis.CREATOR_CAMPAIGN, proof_url=CAMPAIGN_URL + "/")
    ws.save_source(src)
    return ws


def _clip(ws, cid="c100_400", start=10.0, end=40.0, duration_s=None):
    src = ws.load_source()
    c = Candidate(
        id=cid, start=start, end=end, start_sentence=0, end_sentence=1, hook_line="Nobody tells you this",
        hook_variants=["Why founders keep adding things", "Deleting half the product doubled revenue"],
        title="Delete half your product", score_breakdown=ScoreBreakdown(hook_strength=8), overall_score=7, final_score=71,
    )  # fmt: skip
    rec = ClipRecord(
        id=cid, source_id=ws.id, rank=1, candidate=c,
        files=ClipFiles(video="clip.mp4", srt="clip.srt", cover="cover.jpg", ass="captions.ass"),
        credit=Credit(creator_name=src.creator_name, original_url=src.original_url, rights_basis=src.rights.basis),
        render={"fingerprint": {"v": 2, "opts": {"preset": "bold-pop"}}, "preset": "bold-pop", "layout": "face",
                "duration_s": duration_s if duration_s is not None else end - start},
    )  # fmt: skip
    write_json(ws.clip_dir(cid) / "clip.json", rec)
    return rec


def _transcript():
    words = make_words(podcast_text(3))
    return Transcript(language="en", backend="f", model="f", cache_key="k", duration_s=300, words=words)


def meta_llm(settings, ws, reply: dict | str):
    state = {"requests": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        state["requests"].append(json.loads(request.content))
        content = reply if isinstance(reply, str) else json.dumps(reply)
        return httpx.Response(
            200,
            json={
                "model": "test/model",
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100, "cost": 0.001},
            },
        )

    llm = LLMClient(
        settings, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    return llm, state


LLM_REPLY = {
    "topic_tags": ["#startup", "#product", "#ad"],
    "broad_tag": "#business",
    "tiktok": {"caption": "They deleted half the product #fyp and revenue doubled. Would you dare?"},
    "instagram": {"caption": "Less product, more revenue. What would you cut first?"},
    "youtube": {
        "title": "Deleting Half The Product Doubled Revenue",
        "description": "A founder on cutting features.",
    },
}


# --------------------------------------------------------------------------- briefs


def test_parse_brief_text_finds_tags_mentions_and_lengths():
    p = parse_brief_text(
        "Use #BeastGames and #ad, tag @PrimeVideo. Clips between 15 and 90 seconds. "
        "Email me@x.com, see https://x.com/#frag"
    )
    assert p == {
        "hashtags": ["#BeastGames"], "disclosures": ["#ad"], "mentions": ["@PrimeVideo"], "min_s": 15.0, "max_s": 90.0,
    }  # fmt: skip
    assert parse_brief_text("at least 30 seconds, under 75 sec")["min_s"] == 30.0
    assert parse_brief_text("at least 30 seconds, under 75 sec")["max_s"] == 75.0


def test_length_bounds_prefers_overlap_then_campaign():
    b = CampaignBrief(min_length_s=30, max_length_s=90)
    assert length_bounds(b, 20, 60) == (30, 60)
    assert length_bounds(CampaignBrief(min_length_s=70), 20, 60) == (70, 100)  # no overlap: campaign wins
    assert length_bounds(None, 20, 60) == (20, 60)


def test_brief_is_found_from_the_proof_link_and_snapshotted(settings, make_source):
    _publish(settings, _campaign())
    ws = _campaign_source(settings, make_source)
    b = brief_for_source(settings, ws)
    assert b is not None and b.required_hashtags == ["#BeastGamesSeason3"]
    assert b.required_mentions == ["@primevideo"] and b.disclosure == "#mrbeastpartner"
    assert (b.min_length_s, b.max_length_s) == (20, 60.0)
    # later scout runs don't change a brief already in use
    _publish(settings, _campaign(required_hashtags=["#Other"]))
    assert brief_for_source(settings, ws).required_hashtags == ["#BeastGamesSeason3"]


def test_owned_sources_have_no_brief(settings, make_source):
    assert brief_for_source(settings, make_source()) is None


# --------------------------------------------------------------------------- post text + checks


def test_post_text_with_llm_follows_campaign_rules(settings, make_source):
    _publish(settings, _campaign())
    ws = _campaign_source(settings, make_source)
    rec = _clip(ws)
    llm, state = meta_llm(settings, ws, LLM_REPLY)
    kit, cached = generate_post_kit(ws, settings, rec, _transcript(), llm=llm)
    assert not cached and kit.generated_by == "llm"
    assert set(kit.posts) == {"tiktok", "youtube"}  # where the campaign pays and you post
    tt = kit.posts["tiktok"]
    assert tt.text.startswith("#mrbeastpartner They deleted half the product")
    assert "#fyp" not in tt.caption and "@primevideo" in tt.text and "Credit: Test Creator" in tt.text
    assert tt.hashtags[0] == "#BeastGamesSeason3" and "#ad" not in tt.hashtags and len(tt.hashtags) <= 5
    yt = kit.posts["youtube"]
    assert yt.title == "Deleting Half The Product Doubled Revenue" and len(yt.hashtags) <= 3
    # the prompt carried the brief, the transcript and the hashtag lists
    user = state["requests"][0]["messages"][-1]["content"]
    assert "Beast Games S3" in user and "Nobody tells you this" in user and "#entrepreneur" in user
    # cached on re-run, no new call
    _, cached2 = generate_post_kit(ws, settings, rec, _transcript(), llm=llm)
    assert cached2 and len(state["requests"]) == 1

    checks = check_clip(
        brief=brief_for_source(settings, ws),
        duration_s=30,
        has_video=True,
        kit=kit,
        platforms=list(kit.posts),
    )
    assert not blocking(checks)


def test_checks_block_missing_tags_wrong_length_and_no_disclosure(settings, make_source):
    brief = CampaignBrief(
        required_hashtags=["#Need"], required_mentions=["@brand"], min_length_s=30, max_length_s=60
    )
    post = assemble("tiktok", caption="hi", title="", topic_tags=[], broad_tag=None, brief=None, credit=None)

    class Kit:  # what check_clip reads from a PostKit
        posts = {"tiktok": post}

    stops = {
        c.id
        for c in blocking(
            check_clip(brief=brief, duration_s=20, has_video=False, kit=Kit, platforms=["tiktok"])
        )
    }
    assert stops == {"rendered", "length", "tiktok:required", "tiktok:disclosure"}
    ended = CampaignBrief(ends_at=datetime.now(UTC) - timedelta(days=1))
    assert "ended" in {
        c.id
        for c in blocking(
            check_clip(brief=ended, duration_s=20, has_video=True, kit=Kit, platforms=["tiktok"])
        )
    }


def test_template_post_text_without_llm_and_reviewer_edits(settings, make_source):
    ws = make_source()
    rec = _clip(ws)
    kit, _ = generate_post_kit(ws, settings.model_copy(update={"llm_api_key": None}), rec, _transcript())
    assert kit.generated_by == "template" and set(kit.posts) == {"tiktok", "instagram", "youtube"}
    assert kit.posts["tiktok"].disclosure is None  # not a paid campaign
    assert kit.broad_tag == "#podcast"  # offline pick from the starter lists
    edited = edit_kit(
        ws, rec.id, {"tiktok": {"caption": "My words", "hashtags": ["mine", "#also", "bad tag!"]}}
    )
    assert edited.generated_by == "edited" and edited.posts["tiktok"].hashtags == ["#mine", "#also"]
    again, cached = generate_post_kit(
        ws, settings.model_copy(update={"llm_api_key": None}), rec, _transcript()
    )
    assert cached and again.posts["tiktok"].caption == "My words"  # edits survive until a forced regenerate


def test_apply_brief_swaps_required_tags_keeps_captions(settings, make_source):
    _publish(settings, _campaign())
    ws = _campaign_source(settings, make_source)
    rec = _clip(ws)
    llm, _ = meta_llm(settings, ws, LLM_REPLY)
    generate_post_kit(ws, settings, rec, _transcript(), llm=llm)
    b = brief_for_source(settings, ws).model_copy(
        update={"required_hashtags": ["#NewTag"], "required_mentions": []}
    )
    save_brief(ws, b)
    kit = apply_brief(ws, rec.id, b)
    tt = kit.posts["tiktok"]
    assert tt.hashtags[0] == "#NewTag" and "#BeastGamesSeason3" not in tt.hashtags
    assert tt.caption.startswith("They deleted half") and not tt.mentions
    assert load_kit(ws, rec.id).required_tags == ["#NewTag"]


def test_hashtag_pools_clean_save_and_offline_pick(settings):
    assert load_pools(settings).updated_at is None  # starter lists
    assert clean_pools({"x": ["a b", "#ok", "#ok", "#!bad", "fine_1"]}) == {"x": ["#ab", "#ok", "#fine_1"]}
    hp = save_pools(
        settings, {"general": ["#podcast"], "money": ["#investing", "#stocks"], "fitness": ["#gym"]}
    )
    assert hp.updated_at is not None and load_pools(settings).pools["money"] == ["#investing", "#stocks"]
    topic, broad = pick_offline(hp, "I started investing in stocks at twenty and lost money")
    assert topic[:2] == ["#investing", "#stocks"] and broad == "#podcast"
    assert pick_offline(HashtagPools(pools={}), "anything") == ([], None)


# --------------------------------------------------------------------------- highlights


def test_highlights_get_the_campaign_brief_and_length_rules(settings, make_source):
    _publish(settings, _campaign(min_length_s=25, max_length_s=50))
    ws = _campaign_source(settings, make_source)
    words = make_words(podcast_text(8))
    tr = Transcript(
        language="en", backend="f", model="f", cache_key="k", duration_s=words[-1].end + 1, words=words
    )
    handler, state = fake_llm_handler(min_s=25, max_s=50)
    llm = LLMClient(
        settings, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    opts = HighlightOptions(min_s=20, max_s=60, count=5, window_s=180, overlap_s=40)
    res, _ = detect_highlights(ws, settings, tr, None, opts=opts, llm=llm)
    user = state["requests"][0]["messages"][-1]["content"]
    assert "Campaign: Beast Games S3 (brand: Prime Video)" in user and "Tag @primevideo" in user
    assert res.options["min_s"] == 25 and res.options["max_s"] == 50 and res.options["campaign"]
    assert all(25 <= c.duration <= 51 for c in res.selected)


def test_materialize_keeps_distinct_hook_variants():
    words = make_words(podcast_text(2))
    sents = build_sentences(words)
    raw = {
        "start_sentence": 0, "end_sentence": 5, "hook_line": "Main hook", "overall_score": 7,
        "hook_variants": ["main hook", "Second angle", "Second angle", 7, "Third angle", "Fourth", "Fifth"],
    }  # fmt: skip
    c, why = materialize(
        raw, sentences=sents, words=words, window=(0, len(sents)), window_idx=0,
        opts=HighlightOptions(min_s=5, max_s=60), duration=words[-1].end, scorer="llm",
    )  # fmt: skip
    assert why is None and c.hook_variants == ["Second angle", "Third angle", "Fourth"]


# --------------------------------------------------------------------------- earnings


def _post(**kw) -> Post:
    base = dict(id="p", source_id="s", clip_id="c", platform="tiktok", url="https://tiktok.com/@me/video/1",
                campaign_url=CAMPAIGN_URL, posted_at=datetime.now(UTC) - timedelta(days=5), views=None, payout_usd=None)  # fmt: skip
    return Post(**{**base, **kw})


def test_summary_and_platform_detection():
    rows = [
        _post(id="a", views=10_000, payout_usd=15.0),
        _post(id="b", platform="youtube", views=2_000),
        _post(id="c"),
    ]
    out = summary(rows)
    assert (
        out["total"]["posts"] == 3 and out["total"]["views"] == 12_000 and out["total"]["payout_usd"] == 15.0
    )
    assert out["total"]["usd_per_1k_views"] == 1.25 and out["total"]["views_per_post"] == 6000
    assert (
        platform_of("https://youtu.be/x") == "youtube"
        and platform_of("https://www.instagram.com/reel/x") == "instagram"
    )


def test_measured_view_factor(settings):
    camp = _campaign()
    _publish(settings, camp)
    med = campaign_median_views(camp)
    assert 0 < med < 20_000  # mean is 20k; with a 2M top clip the typical clip is far lower
    young = _post(id="y", views=1, posted_at=datetime.now(UTC))
    assert measured_view_factor(settings, [young])["factor"] is None
    rows = [_post(id=str(i), views=int(med * 0.5)) for i in range(15)]
    m = measured_view_factor(settings, rows)
    assert m["posts"] == 15 and m["raw"] == pytest.approx(0.5, rel=0.01)
    assert 0.5 < m["factor"] < 0.7  # shrunk toward 1.0 a little


# --------------------------------------------------------------------------- API


class Recorder:
    name = "test"

    def __init__(self):
        self.ids = []

    def start(self): ...
    def stop(self): ...
    def enqueue(self, job_id):
        self.ids.append(job_id)


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings.model_copy(update={"llm_api_key": None}), queue=Recorder())) as c:
        yield c


def test_approve_is_gated_by_campaign_checks(client, settings, make_source):
    _publish(settings, _campaign())
    ws = _campaign_source(settings, make_source)
    rec = _clip(ws)
    write_json(ws.transcript_json, _transcript())
    (ws.clip_dir(rec.id) / "clip.mp4").write_bytes(b"x")
    sync_clips(make_sessions(settings), ws)
    url = f"/api/clips/{ws.id}/{rec.id}"

    [clip] = client.get("/api/clips").json()
    assert clip["campaign"]["title"] == "Beast Games S3" and clip["blocking"] and clip["hook_variants"]
    r = client.post(f"{url}/review", json={"status": "approved"}, headers=H)
    assert r.status_code == 409 and "post text" in r.json()["detail"]

    r = client.post(f"{url}/post/regenerate", headers=H)  # template (no key in this app)
    assert r.status_code == 200 and r.json()["kit"]["posts"]["tiktok"]["text"].startswith("#mrbeastpartner")
    assert client.post(f"{url}/review", json={"status": "approved"}, headers=H).status_code == 200

    # the reviewer adds a rule; the post text picks it up at once; approval now needs it
    client.post(f"{url}/review", json={"status": "pending_review"}, headers=H)
    r = client.put(
        f"/api/sources/{ws.id}/campaign",
        json={"required_hashtags": ["BeastGamesSeason3", "#Extra"], "min_length_s": 20, "max_length_s": 25},
        headers=H,
    )
    assert r.status_code == 200 and r.json()["campaign"]["required_hashtags"] == [
        "#BeastGamesSeason3",
        "#Extra",
    ]
    r = client.post(f"{url}/review", json={"status": "approved"}, headers=H)
    assert r.status_code == 409 and "outside the campaign" in r.json()["detail"]
    assert (
        client.post(f"{url}/review", json={"status": "approved", "force": True}, headers=H).status_code == 200
    )
    post = client.get(f"{url}/post").json()
    assert "#Extra" in post["kit"]["posts"]["tiktok"]["hashtags"]


def test_post_text_edit_hashtags_and_variants_endpoints(client, settings, make_source):
    ws = make_source()
    rec = _clip(ws)
    write_json(ws.transcript_json, _transcript())
    sync_clips(make_sessions(settings), ws)
    url = f"/api/clips/{ws.id}/{rec.id}"
    assert client.put(f"{url}/post", json={"posts": {}}, headers=H).status_code == 409  # nothing yet
    client.post(f"{url}/post/regenerate", headers=H)
    r = client.put(f"{url}/post", json={"posts": {"youtube": {"title": "  New   title "}}}, headers=H)
    assert (
        r.json()["kit"]["posts"]["youtube"]["title"] == "New title"
        and r.json()["kit"]["generated_by"] == "edited"
    )

    assert client.get("/api/hashtags").json()["starter"] is True
    r = client.put("/api/hashtags", json={"pools": {"money": ["#investing", "bad tag"]}}, headers=H)
    assert r.json()["pools"] == {"money": ["#investing", "#badtag"]} and r.json()["starter"] is False

    r = client.post(f"{url}/variants", headers=H)
    assert r.status_code == 202 and r.json()["kind"] == "variants"
    assert client.get(f"{url}/variants/1").status_code == 404  # not rendered yet


def test_posts_and_earnings_endpoints(client, settings, make_source, monkeypatch):
    _publish(settings, _campaign())
    ws = _campaign_source(settings, make_source)
    rec = _clip(ws)
    sync_clips(make_sessions(settings), ws)
    url = f"/api/clips/{ws.id}/{rec.id}"
    assert client.post(f"{url}/posts", json={"url": "ftp://x"}, headers=H).status_code == 422
    p = client.post(
        f"{url}/posts", json={"url": "https://www.tiktok.com/@me/video/123", "views": 900}, headers=H
    ).json()
    assert p["platform"] == "tiktok" and p["campaign_url"] == CAMPAIGN_URL

    monkeypatch.setattr("clipforge.api.fetch_views", lambda u: 12_345)
    assert client.post(f"/api/posts/{p['id']}/refresh", headers=H).json()["views"] == 12_345
    r = client.patch(f"/api/posts/{p['id']}", json={"payout_usd": 18.5}, headers=H)
    assert r.json()["payout_usd"] == 18.5 and r.json()["views"] == 12_345

    e = client.get("/api/earnings").json()
    assert e["total"]["payout_usd"] == 18.5 and e["posts"][0]["clip_title"] == "Delete half your product"
    assert e["by_campaign"][0]["title"] == "Beast Games S3"
    assert e["view_factor"]["measured"]["factor"] is None  # one fresh post isn't enough
    assert client.get("/api/clips").json()[0]["posts"] == {"count": 1, "views": 12_345, "payout_usd": 18.5}
    assert client.delete(f"/api/posts/{p['id']}", headers=H).status_code == 200


def test_stacked_layout_needs_gameplay(client):
    body = {"urls": ["https://youtu.be/abc"], "rights": "owned", "scorer": "heuristic", "layout": "stacked"}
    r = client.post("/api/sources", json=body, headers=H)
    assert r.status_code == 422 and "gameplay" in r.json()["detail"]
    assert client.post("/api/sources", json={**body, "layout": "diagonal"}, headers=H).status_code == 422
    cfg = client.get("/api/config").json()
    assert "stacked" in cfg["layouts"] and cfg["gameplay"] == []
