"""Silence/filler cuts, face-tracked reframing and the filtergraphs they produce (no ffmpeg needed)."""

import pytest

from clipforge.edit.cuts import TimeMap, is_filler, plan_cuts
from clipforge.edit.reframe import (
    Keyframe,
    crop_keyframes,
    crop_x_expr,
    pick_targets,
    plan_face_path,
    smooth,
)
from clipforge.models import Word
from clipforge.pipeline.render import RenderOptions, build_filtergraph, cut_chains


def w(text, a, b):
    return Word(text=text, start=a, end=b)


# --------------------------------------------------------------------------- cuts


def test_plan_cuts_drops_long_pauses_and_fillers():
    words = [
        w("So", 10.0, 10.3),
        w("here's", 10.35, 10.7),
        w("um,", 11.0, 11.4),  # filler
        w("the", 13.0, 13.2),  # after a 1.6 s pause (around the filler)
        w("thing.", 13.25, 13.6),
    ]
    tm = plan_cuts(words, 10.0, 14.0, max_pause_s=0.4, keep_pause_s=0.12)
    assert not tm.is_identity and len(tm.segments) == 2
    assert tm.removed_s > 1.5
    assert tm.to_out(11.2 - 10.0) is None  # the "um" is gone
    assert tm.to_out(0.0) == 0.0  # starts at the clip start (first word is right there)
    # words map monotonically and land inside the shortened clip
    outs = [tm.to_out(x.start - 10.0) for x in words if not is_filler(x.text)]
    assert all(o is not None for o in outs) and outs == sorted(outs) and outs[-1] < tm.duration
    # round trip for kept moments
    for u in (0.1, 0.5, tm.duration - 0.1):
        assert tm.to_out(tm.to_src(u)) == pytest.approx(u, abs=1e-6)


def test_plan_cuts_identity_when_speech_is_tight():
    words = [w(f"w{i}", 5 + i * 0.3, 5 + i * 0.3 + 0.25) for i in range(30)]
    tm = plan_cuts(words, 5.0, 14.5)
    assert tm.is_identity and tm.duration == pytest.approx(9.5)


def test_plan_cuts_keeps_fillers_when_asked():
    words = [w("I", 0.0, 0.2), w("um", 1.0, 1.3), w("think", 1.4, 1.7)]
    kept = plan_cuts(words, 0.0, 2.0, remove_fillers=False)
    assert kept.to_out(1.1) is not None
    cut = plan_cuts(words, 0.0, 2.0)
    assert cut.to_out(1.1) is None


def test_timemap_nearest_out_and_mapper():
    tm = TimeMap(((0.0, 2.0), (3.0, 5.0)), 5.0)
    assert tm.duration == 4.0 and tm.nearest_out(2.5) == 2.0 and tm.nearest_out(4.0) == 3.0
    f = tm.source_mapper(100.0)
    assert f(101.0) == 1.0 and f(102.5) is None and f(104.0) == 3.0


# --------------------------------------------------------------------------- reframe


def samples_for(xs, *, step=0.2, size=0.1):
    return [
        (round(i * step, 3), [] if x is None else [(x, 0.4, size, size * 1.6, 0.9)]) for i, x in enumerate(xs)
    ]


def test_pick_targets_sticks_with_current_face():
    big, small = (0.3, 0.5, 0.12, 0.2, 0.9), (0.7, 0.5, 0.10, 0.17, 0.9)
    s = [(0.0, [big, small]), (0.2, [(0.31, 0.5, 0.11, 0.19, 0.9), (0.7, 0.5, 0.13, 0.2, 0.9)])]
    # second sample: the other face is a bit bigger now, but not 1.5x: stay on the first
    assert pick_targets(s) == [0.3, 0.31]


def test_smooth_ignores_jitter_inside_dead_zone():
    times = [i * 0.2 for i in range(30)]
    jitter = [0.5 + (0.01 if i % 2 else -0.01) for i in range(30)]
    out = smooth(times, jitter, dead_zone=0.05)
    assert max(out) - min(out) < 0.02


def test_smooth_follows_a_real_move_without_overshoot():
    times = [i * 0.2 for i in range(40)]
    targets = [0.3] * 10 + [0.7] * 30
    out = smooth(times, targets, dead_zone=0.03)
    assert out[0] == pytest.approx(0.3)
    assert out[-1] == pytest.approx(0.7 - 0.03, abs=0.02)  # settles at the dead-zone edge
    assert max(out) <= 0.7 + 1e-6  # critically damped: no overshoot


def test_plan_face_path_needs_enough_faces():
    assert plan_face_path(samples_for([None] * 8 + [0.5] * 2), crop_frac=0.32) is None
    p = plan_face_path(samples_for([0.5] * 10 + [None] * 2 + [0.52] * 10), crop_frac=0.32)
    assert p is not None and p.coverage > 0.8 and len(p.cx) == 22
    assert all(0.16 <= c <= 0.84 for c in p.cx)  # crop stays inside the frame


def test_crop_keyframes_and_expression():
    p = plan_face_path(samples_for([0.2] * 15 + [0.8] * 15), crop_frac=0.32)
    keys = crop_keyframes(p, TimeMap.identity(6.0), scaled_w=3414, out_w=1080)
    assert 2 <= len(keys) <= 48
    assert all(0 <= k.x <= 3414 - 1080 for k in keys)
    expr = crop_x_expr(keys)
    assert expr.startswith("if(lt(t,") and "*(t-" in expr
    assert crop_x_expr([Keyframe(0, 100.2), Keyframe(5, 100.4)]) == "100"


def test_face_graph_escapes_the_expression():
    expr = crop_x_expr([Keyframe(0, 0), Keyframe(2, 300), Keyframe(4, 300)])
    g = build_filtergraph("captions.ass", "/f", layout="face", face=(3414, expr))
    # one level of escaping: the graph parser eats the backslash, crop's option parser sees plain commas
    assert "scale=w=3414:h=1920" in g and "crop=w=1080:h=1920:x=if(lt(t\\,2)\\,0+150*(t-0)" in g


# --------------------------------------------------------------------------- filtergraphs


def test_cut_graph_concats_segments():
    g = build_filtergraph("c.ass", "/f", segments=[(0, 2.5), (3.1, 9.0)], loudness_lufs=-14)
    assert g.startswith("[0:v:0]setpts=PTS-STARTPTS,split=2[sv0][sv1]")
    assert "[v0][a0][v1][a1]concat=n=2:v=1:a=1[vc][ac]" in g
    assert "[vc]scale=w=1080:h=1920" in g
    assert "[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]" in g
    assert "afade=t=out:st=5.888" in cut_chains([(0, 2.5), (3.1, 9.0)])


def test_letterbox_and_stacked_graphs():
    lb = build_filtergraph("c.ass", "/f", layout="letterbox")
    assert "gblur" in lb and "overlay=x=(W-w)/2:y=(H-h)/2" in lb and lb.count("[v]") == 1
    st = build_filtergraph("c.ass", "/f", layout="stacked")
    assert "[1:v:0]" in st and "vstack=inputs=2:shortest=1" in st and "crop=1080:960" in st


def test_render_options_from_dict_ignores_unknown_keys():
    base = RenderOptions(preset="minimal")
    o = RenderOptions.from_dict({"layout": "letterbox", "tighten": False, "bogus": 1}, base)
    assert (o.preset, o.layout, o.tighten) == ("minimal", "letterbox", False)


# --------------------------------------------------------------------------- render planning (no ffmpeg)


def _plan_fixture(settings, make_source, *, width=1920, height=1080):
    from clipforge.edits import ClipEdits
    from clipforge.models import Candidate, ScoreBreakdown, Transcript

    ws = make_source(duration=120)
    src = ws.load_source()
    src.width, src.height = width, height
    ws.save_source(src)
    words = []
    t = 10.0
    for i in range(40):  # speech with a 1.2 s pause every 8 words
        words.append(w(f"word{i}" + ("." if i % 8 == 7 else ""), t, t + 0.25))
        t += 0.3 + (1.2 if i % 8 == 7 else 0)
    tr = Transcript(language="en", backend="f", model="f", cache_key="k", duration_s=120, words=words)
    c = Candidate(
        id="c100_300", start=10.0, end=round(t, 2), start_sentence=0, end_sentence=4, hook_line="Hook",
        title="T", score_breakdown=ScoreBreakdown(), overall_score=7,
    )  # fmt: skip
    return ws, src, tr, c, ClipEdits()


def test_plan_render_cuts_and_falls_back_without_ffmpeg(settings, make_source):
    from clipforge.pipeline.render import RenderOptions, plan_render

    ws, src, tr, c, edits = _plan_fixture(settings, make_source)
    s = settings.model_copy(update={"ffmpeg_bin": "definitely-not-ffmpeg"})
    plan = plan_render(ws, s, src, tr, c, RenderOptions(layout="auto"), edits)
    assert not plan.tm.is_identity and plan.tm.removed_s > 3
    assert plan.layout == "center" and any("face tracking" in n for n in plan.notes)
    assert plan.words and plan.words[-1].end <= plan.tm.duration + 0.05
    assert plan.pages and plan.fingerprint("libx264", edits)["segments"]


def test_plan_render_uses_cached_faces_for_a_face_crop(settings, make_source):
    from clipforge.pipeline.render import RenderOptions, plan_render
    from clipforge.workspace import write_json

    ws, src, tr, c, edits = _plan_fixture(settings, make_source)
    key = {
        "start": c.start,
        "end": c.end,
        "model": settings.face_model_path.name,
        "fps": settings.face_sample_fps,
    }
    samples = [[round(i * 0.2, 2), [[0.3, 0.4, 0.1, 0.18, 0.9]]] for i in range(int(c.duration / 0.2))]
    write_json(ws.clip_dir(c.id) / "faces.json", {"key": key, "samples": samples})
    plan = plan_render(ws, settings, src, tr, c, RenderOptions(layout="auto", tighten=False), edits)
    assert plan.layout == "face" and plan.face is not None and plan.face[0] == 3414
    assert plan.tm.is_identity


def test_plan_render_respects_campaign_minimum(settings, make_source):
    from clipforge.campaigns import CampaignBrief, save_brief
    from clipforge.pipeline.render import RenderOptions, plan_render

    ws, src, tr, c, edits = _plan_fixture(settings, make_source)
    save_brief(ws, CampaignBrief(title="x", min_length_s=c.duration - 1))
    plan = plan_render(ws, settings, src, tr, c, RenderOptions(layout="center"), edits)
    assert plan.tm.duration >= c.duration - 1 and any("kept pauses" in n for n in plan.notes)


def test_plan_render_stacked_needs_gameplay(settings, make_source):
    from clipforge.errors import ClipForgeError
    from clipforge.pipeline.render import RenderOptions, plan_render

    ws, src, tr, c, edits = _plan_fixture(settings, make_source)
    with pytest.raises(ClipForgeError, match="gameplay"):
        plan_render(ws, settings, src, tr, c, RenderOptions(layout="stacked", tighten=False), edits)
