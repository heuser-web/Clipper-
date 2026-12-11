import json

import httpx
import pytest

from clipforge.errors import IngestError, TransientError
from clipforge.llm import LLMClient
from clipforge.pipeline.highlights import HighlightOptions
from clipforge.pipeline.render import RenderOptions
from clipforge.pipeline.runner import ingest_source, process_source, run_stage
from clipforge.telemetry import RunTracker

from .fakes import FakeBackend, fake_llm_handler, make_words, podcast_text, write_wav


def test_run_stage_retries_transient_then_succeeds(settings, make_source):
    tr = RunTracker(make_source())
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 2:
            raise TransientError("blip")
        return "ok", False

    assert run_stage(tr, "transcribe", flaky, retries=2, sleep=lambda s: None) == "ok"
    st = tr.state.stages["transcribe"]
    assert st.status == "done" and st.attempts == 2 and st.seconds is not None


def test_run_stage_does_not_retry_permanent_errors(settings, make_source):
    tr = RunTracker(make_source())
    calls = {"n": 0}

    def bad():
        calls["n"] += 1
        raise IngestError("private video")

    with pytest.raises(IngestError):
        run_stage(tr, "ingest", bad, retries=3, sleep=lambda s: None)
    assert calls["n"] == 1 and tr.state.stages["ingest"].status == "failed"
    assert "private video" in json.loads(tr.ws.run_json.read_text())["stages"]["ingest"]["error"]


def test_ingest_source_retries_and_records(settings, make_source):
    ws = make_source()
    calls = {"n": 0}

    def ingest():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransientError("HTTP Error 503")
        return ws

    assert ingest_source(ingest, settings, sleep=lambda s: None) is ws
    st = RunTracker(ws).state.stages["ingest"]
    assert st.status == "done" and st.attempts == 2


def test_process_source_end_to_end_without_ffmpeg(settings, make_source):
    """transcribe -> signals -> highlights through the real runner; render is exercised in the e2e test."""
    words = make_words(podcast_text(10))
    duration = words[-1].end + 2
    ws = make_source(duration=duration)
    write_wav(ws.audio_wav, duration, loud_spans=[(60, 70)])
    handler, state = fake_llm_handler()
    llm = LLMClient(
        settings, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda s: None
    )
    hopts = HighlightOptions(min_s=20, max_s=60, count=5, window_s=180, overlap_s=40)

    res = process_source(
        ws, settings, hopts=hopts, ropts=RenderOptions(), backend=FakeBackend(words), llm=llm, render=False
    )

    assert res.highlights.selected and len(res.highlights.selected) <= 5
    st = res.state
    assert all(st.stages[s].status == "done" for s in ("transcribe", "signals", "highlights"))
    assert st.llm.calls == state["n"] and st.llm.prompt_tokens == 1000 * state["n"]
    assert st.llm.cost_usd == pytest.approx(0.004 * state["n"])
    econ = st.economics()
    assert econ["source_minutes"] > 0 and econ["llm_cost_usd"] > 0
    assert ws.log_file.exists() and "processing test-src" in ws.log_file.read_text()

    # re-run: every stage cached, no new LLM spend
    calls = state["n"]
    res2 = process_source(
        ws, settings, hopts=hopts, ropts=RenderOptions(), backend=FakeBackend(words), llm=llm, render=False
    )
    assert state["n"] == calls
    assert all(res2.state.stages[s].cached for s in ("transcribe", "signals", "highlights"))
    assert res2.state.llm.cost_usd == pytest.approx(0.004 * calls)  # cumulative, unchanged
