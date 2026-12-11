"""M1 end-to-end on the Creative Commons fixture: ingest -> transcribe (real Whisper tiny) ->
signals (incl. scene detection) -> highlights (mocked LLM) -> render -> verify every output.

    make fixture && make test-e2e
"""

from __future__ import annotations

import json

import httpx
import pytest

from clipforge.errors import RightsGateError
from clipforge.llm import LLMClient
from clipforge.media import ffmpeg
from clipforge.models import ClipRecord, RightsBasis
from clipforge.pipeline.highlights import HighlightOptions
from clipforge.pipeline.ingest import ingest_file
from clipforge.pipeline.render import RenderOptions
from clipforge.pipeline.runner import process_source
from clipforge.rights import parse_rights

from .conftest import CC_FIXTURE, requires_ffmpeg
from .fakes import fake_llm_handler

pytestmark = [
    pytest.mark.e2e,
    requires_ffmpeg,
    pytest.mark.skipif(not CC_FIXTURE.exists(), reason="run `make fixture` first"),
]

COMMONS = "https://commons.wikimedia.org/wiki/File:Internet_Hall_of_Fame_2014_Michael_Kende_interview.webm"


def test_rights_gate_blocks_fixture_without_rights(settings):
    with pytest.raises(RightsGateError):
        ingest_file(CC_FIXTURE, None, settings)  # type: ignore[arg-type]


@pytest.mark.parametrize("preset", ["bold-pop", "karaoke"])
def test_full_pipeline_on_cc_fixture(settings, preset):
    s = settings.model_copy(update={"whisper_model": "tiny", "scene_detection": True})
    rights = parse_rights(
        "licensed", "https://creativecommons.org/licenses/by/3.0", "CC BY 3.0 via Wikimedia Commons"
    )
    ws = ingest_file(CC_FIXTURE, rights, s, creator_name="ImaginingtheInternet", original_url=COMMONS)
    src = ws.load_source()
    assert src.rights.basis is RightsBasis.LICENSED and 85 <= src.duration_s <= 95 and src.height == 720

    handler, state = fake_llm_handler(min_s=15, max_s=40)
    llm = LLMClient(
        s, cache_dir=ws.llm_cache_dir, transport=httpx.MockTransport(handler), sleep=lambda x: None
    )
    hopts = HighlightOptions(min_s=15, max_s=40, count=3, window_s=90, overlap_s=20)
    ropts = RenderOptions(preset=preset)

    res = process_source(ws, s, hopts=hopts, ropts=ropts, llm=llm)
    assert res.transcript.words and res.transcript.language == "en"
    assert res.clips, f"no clips rendered: {res.render_failures}"
    assert not res.render_failures

    for rec in res.clips:
        d = ws.clip_dir(rec.id)
        info = ffmpeg.probe(d / "clip.mp4", s)
        assert (info.width, info.height) == (1080, 1920)
        assert info.fps == pytest.approx(30, abs=0.01)
        assert info.video_codec == "h264" and info.audio_codec == "aac"
        # pauses/fillers may be cut, so compare with the planned output length
        assert abs(info.duration_s - rec.render["planned_duration_s"]) < 0.5
        assert rec.render["planned_duration_s"] <= rec.candidate.duration + 0.01
        assert 8 <= info.duration_s <= 41
        assert (d / "clip.srt").read_text().startswith("1\n")
        assert (d / "cover.jpg").stat().st_size > 5_000
        assert "Dialogue:" in (d / "captions.ass").read_text()
        clip = ClipRecord.model_validate(json.loads((d / "clip.json").read_text()))
        assert clip.status == "pending_review"
        assert clip.credit.creator_name == "ImaginingtheInternet" and clip.credit.original_url == COMMONS
        assert clip.render["encoder"] in ("h264_videotoolbox", "libx264")

    econ = res.state.economics()
    assert econ["clips"] == len(res.clips) and econ["llm_calls"] == state["n"]
    assert res.state.stages["render"].status == "done"

    # re-run is free: every stage cached, no new LLM calls, no re-encode
    calls = state["n"]
    res2 = process_source(ws, s, hopts=hopts, ropts=ropts, llm=llm)
    assert state["n"] == calls
    assert all(
        res2.state.stages[x].cached for x in ("transcribe", "signals", "highlights", "render", "metadata")
    )
