import numpy as np
import pytest

from clipforge.errors import TranscriptionError
from clipforge.models import Transcript, Word
from clipforge.pipeline.signals import compute_signals, rms_db_per_second, robust_z, speech_rate_per_second
from clipforge.pipeline.transcribe import (
    Chunk,
    clean_words,
    keep_nominal,
    load_wav,
    plan_chunks,
    transcribe_source,
)

from .fakes import FakeBackend, make_words, podcast_text, write_wav


def test_short_sources_are_one_chunk():
    assert plan_chunks(3600, 7200, 1800, 5) == [Chunk(0, 0.0, float("inf"), 0.0, 3600)]


def test_long_sources_chunk_with_overlap():
    ch = plan_chunks(3 * 3600 + 100, 7200, 1800, 5)
    assert len(ch) == 7
    assert ch[0].audio_start == 0 and ch[0].audio_end == 1805
    assert ch[1].audio_start == 1795 and ch[1].nominal_start == 1800
    assert ch[-1].nominal_end == float("inf") and ch[-1].audio_end == 3 * 3600 + 100
    for a, b in zip(ch, ch[1:], strict=False):
        assert a.nominal_end == b.nominal_start  # no gaps, no double counting


def test_keep_nominal_assigns_each_word_once():
    words = [Word(text=str(i), start=i - 0.2, end=i + 0.2) for i in range(1790, 1810)]
    a, b = plan_chunks(4000 + 7200, 7200, 1800, 5)[:2]
    kept = keep_nominal(words, a) + keep_nominal(words, b)
    assert sorted(w.text for w in kept) == sorted(w.text for w in words)


def test_clean_words():
    raw = [
        Word(text=" hi", start=1.0, end=1.2),
        Word(text=" ", start=1.3, end=1.4),
        Word(text="there", start=0.9, end=0.8),
    ]
    out = clean_words(raw)
    assert [w.text for w in out] == ["hi", "there"]
    assert out[1].start >= out[0].start and out[1].end > out[1].start


def test_load_wav_validates_format(tmp_path):
    p = write_wav(tmp_path / "a.wav", 2.0)
    x = load_wav(p)
    assert x.dtype == np.float32 and len(x) == 32000 and np.abs(x).max() <= 1.0
    import wave

    bad = tmp_path / "b.wav"
    with wave.open(str(bad), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(44100)
        w.writeframes(b"\x00" * 400)
    with pytest.raises(TranscriptionError):
        load_wav(bad)


def test_transcribe_caches_and_chunks(settings, make_source):
    s = settings.model_copy(
        update={
            "transcribe_chunk_threshold_s": 60.0,
            "transcribe_chunk_s": 40.0,
            "transcribe_chunk_overlap_s": 2.0,
        }
    )
    ws = make_source(duration=100)
    write_wav(ws.audio_wav, 100.0)
    words = make_words(podcast_text(4))
    words = [w for w in words if w.end < 100]
    fb = FakeBackend(words, offsets=[0.0, 38.0, 78.0])
    tr, cached = transcribe_source(ws, s, backend=fb)
    assert not cached and tr.chunks == 3 and len(fb.calls) == 3
    assert [w.text for w in tr.words] == [w.text for w in words]  # overlap words not duplicated
    assert len(list(ws.chunks_dir.glob("*.json"))) == 3

    tr2, cached2 = transcribe_source(ws, s, backend=fb)
    assert cached2 and len(fb.calls) == 3  # free re-run

    fb2 = FakeBackend(words, offsets=[0.0, 38.0, 78.0])
    fb2.model = "fake-2"  # different model -> new cache key -> re-transcribe
    _, cached3 = transcribe_source(ws, s, backend=fb2)
    assert not cached3 and len(fb2.calls) == 3


def test_transcribe_with_no_speech_fails_clearly(settings, make_source):
    ws = make_source()
    write_wav(ws.audio_wav, 5.0)
    with pytest.raises(TranscriptionError):
        transcribe_source(ws, settings, backend=FakeBackend([]))


def test_signal_primitives():
    sr = 16000
    x = np.zeros(sr * 4, dtype=np.float32)
    x[sr : 2 * sr] = 0.5
    db = rms_db_per_second(x)
    assert len(db) == 4 and db[1] > -10 and db[0] < -150
    z = robust_z(np.array([-30, -30, -31, -29, -30, -10, -30], dtype=np.float32))
    assert z[5] == pytest.approx(4.0) and abs(z[0]) < 1
    tr = Transcript(
        language="en",
        backend="f",
        model="f",
        cache_key="k",
        duration_s=4,
        words=make_words("a b c d e f", wps=3),
    )
    rate = speech_rate_per_second(tr, 4, smooth=1)
    assert rate.sum() == 6 and rate[0] == 3


def test_compute_signals_and_cache(settings, make_source):
    ws = make_source(duration=60)
    write_wav(ws.audio_wav, 60.0, loud_spans=[(20, 25)])
    tr = Transcript(
        language="en", backend="f", model="f", cache_key="k", duration_s=60, words=make_words(podcast_text(1))
    )
    sig, cached = compute_signals(ws, settings, tr)
    assert not cached and len(sig.energy_z) == 60
    assert max(sig.energy_z[20:25]) > 2 and max(sig.energy_z[:15]) < 1
    assert sum(sig.speech_rate) > 0
    _, cached2 = compute_signals(ws, settings, tr)
    assert cached2
