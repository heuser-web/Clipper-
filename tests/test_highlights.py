import httpx
import pytest

from clipforge.llm import LLMClient
from clipforge.models import Candidate, ScoreBreakdown, Signals, Transcript
from clipforge.pipeline.highlights import (
    HighlightOptions,
    detect_highlights,
    materialize,
    rank_candidates,
    snap_bounds,
)
from clipforge.pipeline.scoring import fuse, overlap_fraction, span_signal_score, starts_with_connector
from clipforge.pipeline.sentences import build_sentences

from .fakes import fake_llm_handler, make_words, podcast_text

OPTS = HighlightOptions(min_s=20, max_s=60, count=5, window_s=180, overlap_s=40)


@pytest.fixture
def words():
    return make_words(podcast_text(8))


@pytest.fixture
def sents(words):
    return build_sentences(words)


def _mat(raw, sents, words, opts=OPTS):
    return materialize(
        raw,
        sentences=sents,
        words=words,
        window=(0, len(sents)),
        window_idx=0,
        opts=opts,
        duration=words[-1].end + 1,
        scorer="llm",
    )


def test_materialize_snaps_to_sentence_edges(sents, words):
    c, why = _mat(
        {"start_sentence": 1, "end_sentence": 9, "overall_score": 8, "hook_line": "h", "title": "t"},
        sents,
        words,
    )
    assert why is None
    assert (
        c.start <= sents[1].start and c.start >= words[sents[1].w0 - 1].end
    )  # never clips the previous word
    assert c.end >= sents[9].end and c.end <= words[sents[9].w1].start  # never bleeds into the next word
    assert OPTS.min_s <= sents[9].end - sents[1].start <= OPTS.max_s


def test_materialize_repairs_length(sents, words):
    c, _ = _mat({"start_sentence": 0, "end_sentence": 40}, sents, words)  # far too long -> trimmed
    assert c is not None and "trimmed_end" in c.adjustments and c.duration <= OPTS.max_s + 0.5
    c, _ = _mat({"start_sentence": 0, "end_sentence": 1}, sents, words)  # too short -> extended
    assert c is not None and "extended_end" in c.adjustments and c.duration >= OPTS.min_s


def test_materialize_rejects_bad_ids(sents, words):
    assert _mat({"start_sentence": 5, "end_sentence": 2}, sents, words)[0] is None
    c, why = materialize(
        {"start_sentence": 0, "end_sentence": 8},
        sentences=sents,
        words=words,
        window=(10, 30),
        window_idx=0,
        opts=OPTS,
        duration=999,
        scorer="llm",
    )
    assert c is None and "outside window" in why
    assert _mat({"title": "no ids"}, sents, words)[0] is None


def test_materialize_falls_back_to_times(sents, words):
    c, why = _mat(
        {"start": sents[2].start + 0.3, "end": sents[10].end - 0.2, "overall_score": 6}, sents, words
    )
    assert why is None and c.start_sentence == 2 and c.end_sentence == 10


def test_scores_are_clamped(sents, words):
    c, _ = _mat(
        {
            "start_sentence": 1,
            "end_sentence": 9,
            "overall_score": 42,
            "score_breakdown": {"hook_strength": -3, "payoff": "nine"},
        },
        sents,
        words,
    )
    assert c.overall_score == 10 and c.score_breakdown.hook_strength == 0 and c.score_breakdown.payoff == 0


def _cand(cid, start, end, score, s_idx=0):
    return Candidate(
        id=cid,
        start=start,
        end=end,
        start_sentence=s_idx,
        end_sentence=s_idx,
        hook_line="h",
        title="t",
        score_breakdown=ScoreBreakdown(),
        overall_score=score,
    )


def test_dedupe_keeps_best_and_top_n(sents):
    cands = [_cand("a", 0, 40, 9), _cand("b", 5, 45, 8), _cand("c", 100, 130, 7), _cand("d", 200, 230, 6)]
    kept, rejected = rank_candidates(cands, None, HighlightOptions(count=2, window_s=180), sents)
    assert [c.id for c in kept] == ["a", "c"]
    reasons = {r["id"]: r["reason"] for r in rejected}
    assert reasons["b"].startswith("overlaps") and reasons["d"] == "below top-N"


def test_connector_start_is_penalised(sents):
    i = next(s.idx for s in sents if s.text.startswith("So "))
    j = next(s.idx for s in sents if s.text.startswith("Nobody"))
    kept, _ = rank_candidates(
        [_cand("x", 0, 30, 8, i), _cand("y", 100, 130, 8, j)], None, HighlightOptions(window_s=180), sents
    )
    by = {c.id: c for c in kept}
    assert by["x"].final_score < by["y"].final_score and "starts_with_connector" in by["x"].adjustments


def test_signal_score_prefers_energy_and_pace():
    n = 100
    quiet = Signals(duration_s=n, rms_db=[-40] * n, energy_z=[-1.0] * n, speech_rate=[0.2] * n)
    lively = Signals(duration_s=n, rms_db=[-20] * n, energy_z=[2.5, 0.5] * (n // 2), speech_rate=[3.2] * n)
    assert span_signal_score(lively, 10, 40)[0] > span_signal_score(quiet, 10, 40)[0]
    assert span_signal_score(None, 0, 10)[0] == 0.5


def test_fuse_and_overlap():
    assert fuse(10, 1.0, 0.8) == 100
    assert fuse(0, 0.0, 0.8) == 0
    assert fuse(5, 0.5, 0.8, penalty=4) == 46
    assert overlap_fraction((0, 10), (5, 15)) == 0.5
    assert overlap_fraction((0, 10), (2, 4)) == 1.0
    assert starts_with_connector("And then we left") and not starts_with_connector("Nobody tells you")


def _transcript(words):
    return Transcript(
        language="en", backend="fake", model="fake", cache_key="k", duration_s=words[-1].end + 1, words=words
    )


def test_detect_highlights_with_fake_llm(settings, make_source, words):
    ws = make_source()
    handler, state = fake_llm_handler()
    llm = LLMClient(
        settings, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    res, cached = detect_highlights(ws, settings, _transcript(words), None, opts=OPTS, llm=llm)
    assert not cached and res.selected
    assert len(res.selected) <= OPTS.count
    for c in res.selected:
        assert OPTS.min_s <= c.duration <= OPTS.max_s + 1
    starts = sorted((c.start, c.end) for c in res.selected)
    for (a0, a1), (b0, b1) in zip(starts, starts[1:], strict=False):
        assert overlap_fraction((a0, a1), (b0, b1)) <= OPTS.dedupe_overlap
    # the prompt carries the rubric + constraints and the transcript lines
    sys_msg = state["requests"][0]["messages"][0]["content"]
    assert "hook_strength" in sys_msg and "20–60 seconds" in sys_msg
    calls = state["n"]
    # second run: highlights.json cache hit, zero LLM calls
    res2, cached2 = detect_highlights(ws, settings, _transcript(words), None, opts=OPTS, llm=llm)
    assert cached2 and state["n"] == calls
    # forced re-run: per-window LLM cache hits, still zero new calls
    detect_highlights(ws, settings, _transcript(words), None, opts=OPTS, llm=llm, force=True)
    assert state["n"] == calls and llm.ledger.totals().cache_hits >= 1


def test_heuristic_scorer_needs_no_llm(settings, make_source, words):
    ws = make_source()
    opts = HighlightOptions(min_s=20, max_s=60, count=4, window_s=180, overlap_s=40, scorer="heuristic")
    res, _ = detect_highlights(ws, settings, _transcript(words), None, opts=opts)
    assert res.scorer == "heuristic" and 1 <= len(res.selected) <= 4
    assert all(20 <= c.duration <= 61 for c in res.selected)


def test_snap_bounds_at_edges(sents, words):
    s, e = snap_bounds(sents, words, 0, len(sents) - 1, duration=words[-1].end + 0.1)
    assert s == 0.0 and e <= words[-1].end + 0.1


def test_editing_prompts_invalidates_highlight_cache(settings, make_source, words, tmp_path):
    import shutil

    prompts = tmp_path / "prompts"
    shutil.copytree(settings.prompts_dir, prompts)
    s = settings.model_copy(update={"prompts_dir": prompts})
    ws = make_source()
    handler, state = fake_llm_handler()
    llm = LLMClient(
        s, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda x: None
    )
    detect_highlights(ws, s, _transcript(words), None, opts=OPTS, llm=llm)
    first = state["n"]
    _, cached = detect_highlights(ws, s, _transcript(words), None, opts=OPTS, llm=llm)
    assert cached
    (prompts / "highlight_detection.system.md").write_text(
        (prompts / "highlight_detection.system.md").read_text() + "\nPrefer funny moments.\n"
    )
    _, cached = detect_highlights(ws, s, _transcript(words), None, opts=OPTS, llm=llm)
    assert not cached and state["n"] == 2 * first  # new prompt text -> fresh LLM calls
