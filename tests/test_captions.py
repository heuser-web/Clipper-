import re

import pytest

from clipforge.captions import PRESETS, build_ass, build_srt, clip_words, get_preset, group_pages
from clipforge.captions.ass import ass_color, ass_time, clean_text, page_windows

from .fakes import make_words, podcast_text

EVENT = re.compile(r"^Dialogue: (\d+),(\d+:\d\d:\d\d\.\d\d),(\d+:\d\d:\d\d\.\d\d),(\w+),", re.M)


def _t(s: str) -> float:
    h, m, rest = s.split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


@pytest.fixture
def cwords():
    words = make_words(podcast_text(2))
    return clip_words(words, 10.0, 40.0)


def test_clip_words_are_relative_and_bounded(cwords):
    assert cwords[0].start >= 0 and cwords[-1].end <= 30.0
    assert all(b.start >= a.start for a, b in zip(cwords, cwords[1:], strict=False))


def test_clip_words_time_map_drops_removed_words():
    words = make_words("one two three four")
    out = clip_words(words, 0, 10, time_map=lambda t: None if 0.3 < t < 0.7 else t)
    assert "two" not in [w.text for w in out]


@pytest.mark.parametrize("name", list(PRESETS))
def test_pages_respect_preset_limits(cwords, name):
    p = get_preset(name)
    pages = group_pages(cwords, max_words=p.max_words, max_chars=p.max_chars)
    assert sum(len(pg.words) for pg in pages) == len(cwords)  # nothing dropped
    assert all(1 <= len(pg.words) <= p.max_words for pg in pages)
    singles = sum(1 for pg in pages if len(pg.words) == 1)
    assert singles <= len(pages) // 4  # mostly 2-4 word lines


@pytest.mark.parametrize("name", list(PRESETS))
def test_ass_events_never_overlap(cwords, name):
    p = get_preset(name)
    pages = group_pages(cwords, max_words=p.max_words, max_chars=p.max_chars)
    ass = build_ass(pages, p, duration=30.0, hook_text="Nobody tells you this")
    caps = [(_t(a), _t(b)) for layer, a, b, style in EVENT.findall(ass) if style == "Caption"]
    assert caps
    for (a0, a1), (b0, _b1) in zip(caps, caps[1:], strict=False):
        assert a1 > a0 and b0 >= a1 - 1e-9
    assert caps[-1][1] <= 30.0
    hooks = [(layer, _t(a), _t(b)) for layer, a, b, style in EVENT.findall(ass) if style == "Hook"]
    assert hooks == [("1", 0.0, 3.0)]
    assert "PlayResX: 1080" in ass and "PlayResY: 1920" in ass


def test_highlight_mode_colours_exactly_one_word_per_event(cwords):
    p = get_preset("bold-pop")
    ass = build_ass(group_pages(cwords, max_words=p.max_words, max_chars=p.max_chars), p, duration=30.0)
    hl = ass_color(p.highlight)
    lines = [ln for ln in ass.splitlines() if ln.startswith("Dialogue") and ",Caption," in ln]
    assert all(ln.count(f"\\1c{hl}") == 1 for ln in lines)
    assert all(
        ln.split(",,", 1)[1].split("}")[-1] == ln.split(",,", 1)[1].split("}")[-1].upper() for ln in lines
    )


def test_karaoke_durations_cover_the_page(cwords):
    p = get_preset("karaoke")
    pages = group_pages(cwords, max_words=p.max_words, max_chars=p.max_chars)
    ass = build_ass(pages, p, duration=30.0)
    lines = [ln for ln in ass.splitlines() if ln.startswith("Dialogue") and ",Caption," in ln]
    assert len(lines) == len(pages)
    for ln in lines:
        ks = [int(k) for k in re.findall(r"\\kf(\d+)", ln)]
        assert ks and all(k >= 1 for k in ks)


def test_page_windows_hold_through_short_pauses(cwords):
    pages = group_pages(cwords, max_words=3, max_chars=18)
    wins = page_windows(pages, 30.0)
    for (_a0, a1), (b0, _b1), pg, nxt in zip(wins, wins[1:], pages, pages[1:], strict=False):
        if nxt.start - pg.end <= 0.7:
            assert a1 == b0


def test_ass_helpers():
    assert ass_color("#FFE500") == "&H0000E5FF"
    assert ass_color("#000000", 0x80) == "&H80000000"
    assert ass_time(0) == "0:00:00.00" and ass_time(366_123) == "1:01:01.23"
    assert clean_text("{\\b1}hi,", uppercase=True, strip_punct=True) == "(/B1)HI"
    assert clean_text("why?", strip_punct=True) == "why?"


def test_srt_is_well_formed(cwords):
    srt = build_srt(cwords)
    blocks = [b for b in srt.strip().split("\n\n") if b]
    assert blocks
    prev_end = -1.0
    for i, b in enumerate(blocks, 1):
        n, times, text = b.split("\n", 2)
        assert int(n) == i and text.strip()
        a, z = times.split(" --> ")
        to_s = lambda s: _t(s.replace(",", "."))  # noqa: E731
        assert to_s(a) >= prev_end - 1e-6 and to_s(z) > to_s(a)
        assert len(text) <= 42 + 20
        prev_end = to_s(z)


def test_unknown_preset():
    with pytest.raises(ValueError):
        get_preset("comic-sans")
