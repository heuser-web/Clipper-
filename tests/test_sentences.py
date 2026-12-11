from clipforge.models import Word
from clipforge.pipeline.sentences import build_sentences, build_windows, fmt_ts

from .fakes import SENTENCES, make_words, podcast_text


def test_sentences_split_on_punctuation():
    words = make_words(" ".join(SENTENCES))
    sents = build_sentences(words)
    assert [s.text for s in sents] == SENTENCES
    # contiguous word coverage
    assert sents[0].w0 == 0 and sents[-1].w1 == len(words)
    for a, b in zip(sents, sents[1:], strict=False):
        assert a.w1 == b.w0
        assert a.end <= b.start


def test_abbreviations_do_not_end_sentences():
    words = make_words("I met Dr. Smith at noon. Great guy.")
    assert [s.text for s in build_sentences(words)] == ["I met Dr. Smith at noon.", "Great guy."]


def test_long_pause_ends_sentence_without_punctuation():
    words = [
        Word(text="so", start=0, end=0.3),
        Word(text="yeah", start=0.4, end=0.7),
        Word(text="anyway", start=3.0, end=3.4),
    ]
    assert len(build_sentences(words)) == 2


def test_run_on_sentences_are_split():
    words = make_words(" ".join(["word"] * 120), wps=3)  # 40 s, no punctuation
    sents = build_sentences(words, max_words=45, max_dur=25)
    assert len(sents) >= 3
    assert all(s.w1 - s.w0 <= 45 for s in sents)


def test_windows_overlap_and_cover_everything():
    sents = build_sentences(make_words(podcast_text(10)))
    wins = build_windows(sents, window_s=60, overlap_s=15)
    assert wins[0][0] == 0 and wins[-1][1] == len(sents)
    for (a0, a1), (b0, _b1) in zip(wins, wins[1:], strict=False):
        assert b0 > a0  # progress
        assert b0 < a1  # overlap
        assert sents[a1 - 1].end - sents[a0].start <= 60 or a1 - a0 == 1


def test_fmt_ts():
    assert fmt_ts(65.25) == "1:05.2"
    assert fmt_ts(3725) == "1:02:05.0"
