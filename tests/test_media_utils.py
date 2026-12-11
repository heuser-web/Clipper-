import pytest

from clipforge.media.ffmpeg import _scale_rate, filter_value, parse_probe
from clipforge.models import Candidate, ScoreBreakdown, Signals
from clipforge.pipeline.render import build_filtergraph, center_crop_filter, cover_time

from .conftest import requires_ffmpeg


@pytest.mark.parametrize(
    ("raw", "escaped"),
    [
        ("captions.ass", "captions.ass"),
        ("/Users/me/AI clipper/assets/fonts", "/Users/me/AI clipper/assets/fonts"),
        ("C:/x", "C\\\\:/x"),
        ("it's", "it\\\\\\'s"),
        ("a,b[c];d", "a\\,b\\[c\\]\\;d"),
    ],
)
def test_filter_value_escaping(raw, escaped):
    assert filter_value(raw) == escaped


def test_filtergraph_shape():
    g = build_filtergraph("captions.ass", "/tmp/fonts dir")
    assert g.startswith("[0:v:0]setpts=PTS-STARTPTS,scale=w=1080:h=1920:force_original_aspect_ratio=increase")
    assert (
        "crop=1080:1920" in g
        and "fps=30" in g
        and "ass=filename=captions.ass:fontsdir=/tmp/fonts dir[v]" in g
    )
    assert g.endswith("[a]")
    assert center_crop_filter(720, 1280).endswith("crop=720:1280,setsar=1")


def test_parse_probe_rotation_and_rates():
    data = {
        "format": {"duration": "12.5"},
        "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "avg_frame_rate": "30000/1001",
             "side_data_list": [{"rotation": -90}]},
            {"codec_type": "audio", "codec_name": "aac"},
            {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
        ],
    }  # fmt: skip
    mi = parse_probe(data)
    assert (mi.width, mi.height) == (1080, 1920) and mi.fps == pytest.approx(29.97, abs=0.01)
    assert mi.has_audio and mi.duration_s == 12.5 and mi.video_codec == "h264"
    assert not parse_probe({"streams": [{"codec_type": "audio"}], "format": {}}).has_video


def test_scale_rate():
    assert _scale_rate("8M", 1.5) == "12000000" and _scale_rate("500k", 2) == "1000000"


def test_cover_time_picks_loud_moment():
    c = Candidate(
        id="c",
        start=10,
        end=40,
        start_sentence=0,
        end_sentence=1,
        hook_line="h",
        title="t",
        score_breakdown=ScoreBreakdown(),
        overall_score=5,
    )
    ez = [0.0] * 60
    ez[20] = 3.5
    sig = Signals(duration_s=60, rms_db=[0] * 60, energy_z=ez, speech_rate=[2] * 60)
    assert cover_time(sig, c) == pytest.approx(10.5)
    assert cover_time(None, c) == 1.0


@requires_ffmpeg
def test_filter_value_survives_real_ffmpeg(tmp_path):
    """A path with a space, colon and apostrophe must reach libass intact."""
    from clipforge.media.ffmpeg import run_ffmpeg

    d = tmp_path / "it's a: dir"
    d.mkdir()
    (d / "x.ass").write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 64\nPlayResY: 64\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,20,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,1,0,2,0,0,0,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\nDialogue: 0,0:00:00.00,0:00:01.00,Default,,0,0,0,,hi\n"
    )
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.2", "-vf",
                f"ass=filename={filter_value(str(d / 'x.ass'))}:fontsdir={filter_value(str(d))}", "-f", "null", "-"])  # fmt: skip
