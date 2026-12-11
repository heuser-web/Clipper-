"""Silence and filler removal, planned from word timestamps.

Long pauses and "um"/"uh" are the main reason a clip feels slow, and viewers swipe away
from slow clips. We already know where every word starts and ends, so the plan is pure
arithmetic: keep each spoken word (plus a little padding), drop pauses longer than
`max_pause_s`, and drop filler words entirely.

The result is a TimeMap: the kept spans in clip-relative time. Render cuts the video
with it, and captions are re-timed through it, so captions stay in sync.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..models import Word

FILLERS = frozenset({"um", "umm", "uh", "uhh", "uhm", "erm", "er", "ah", "hmm", "mm", "mhm"})
_NORM = re.compile(r"[^a-z]")
MAX_SEGMENTS = 80  # beyond this the concat graph gets slow; we loosen the pause limit instead
MIN_SAVING_S = 0.3  # don't bother cutting if the whole plan saves less than this


def is_filler(text: str) -> bool:
    return _NORM.sub("", text.lower()) in FILLERS


@dataclass(frozen=True)
class TimeMap:
    """Kept spans of a clip, clip-relative seconds, sorted and non-overlapping."""

    segments: tuple[tuple[float, float], ...]
    source_duration: float
    _offsets: tuple[float, ...] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        offs, acc = [], 0.0
        for a, b in self.segments:
            offs.append(acc)
            acc += b - a
        object.__setattr__(self, "_offsets", tuple(offs))

    @classmethod
    def identity(cls, duration: float) -> TimeMap:
        return cls(((0.0, round(duration, 3)),), duration)

    @property
    def duration(self) -> float:
        return round(sum(b - a for a, b in self.segments), 3)

    @property
    def is_identity(self) -> bool:
        return (
            len(self.segments) == 1
            and self.segments[0][0] <= 0.001
            and (self.segments[0][1] >= self.source_duration - 0.001)
        )

    @property
    def removed_s(self) -> float:
        return round(self.source_duration - self.duration, 3)

    def to_out(self, t: float) -> float | None:
        """Clip-relative source time -> output time. None if t falls in a removed gap."""
        for (a, b), off in zip(self.segments, self._offsets, strict=True):
            if a - 1e-6 <= t <= b + 1e-6:
                return off + min(max(t - a, 0.0), b - a)
        return None

    def to_src(self, u: float) -> float:
        """Output time -> clip-relative source time (clamped to the clip)."""
        for (a, b), off in zip(self.segments, self._offsets, strict=True):
            if u <= off + (b - a) + 1e-9:
                return a + max(0.0, u - off)
        a, b = self.segments[-1]
        return b

    def nearest_out(self, t: float) -> float:
        """Like to_out, but a time inside a removed gap snaps to the next kept moment."""
        got = self.to_out(t)
        if got is not None:
            return got
        for (a, _b), off in zip(self.segments, self._offsets, strict=True):
            if a > t:
                return off
        return self.duration

    def source_mapper(self, clip_start: float) -> Callable[[float], float | None]:
        """Absolute source timestamp -> output time, for captions.clip_words(time_map=...)."""
        return lambda t: self.to_out(t - clip_start)


def plan_cuts(
    words: list[Word],
    start: float,
    end: float,
    *,
    max_pause_s: float = 0.4,
    keep_pause_s: float = 0.12,
    remove_fillers: bool = True,
    lead_in_s: float = 0.12,
    tail_s: float = 0.35,
) -> TimeMap:
    """Spans of [start, end] to keep. Returns an identity map when cutting wouldn't help."""
    dur = round(end - start, 3)
    spoken = [
        (max(0.0, w.start - start), min(dur, w.end - start))
        for w in words
        if w.end > start and w.start < end and not (remove_fillers and is_filler(w.text))
    ]
    if not spoken or dur <= 0:
        return TimeMap.identity(dur)

    limit = max_pause_s
    while True:
        segs = _merge(spoken, dur, limit=limit, pad=keep_pause_s / 2, lead_in=lead_in_s, tail=tail_s)
        if len(segs) <= MAX_SEGMENTS:
            break
        limit *= 1.5
    tm = TimeMap(tuple((round(a, 3), round(b, 3)) for a, b in segs), dur)
    if tm.removed_s < MIN_SAVING_S:
        return TimeMap.identity(dur)
    return tm


def _merge(
    spoken: list[tuple[float, float]], dur: float, *, limit: float, pad: float, lead_in: float, tail: float
) -> list[tuple[float, float]]:
    first_a = spoken[0][0]
    a0 = 0.0 if first_a <= limit else max(0.0, first_a - lead_in)
    segs: list[list[float]] = [[a0, spoken[0][1] + pad]]
    for a, b in spoken[1:]:
        if a - segs[-1][1] + pad <= limit:  # gap between words, measured edge to edge
            segs[-1][1] = max(segs[-1][1], b + pad)
        else:
            segs.append([max(segs[-1][1], a - pad), b + pad])
    last_b = spoken[-1][1]
    segs[-1][1] = dur if dur - last_b <= limit else min(dur, last_b + tail)
    return [(a, min(b, dur)) for a, b in segs if min(b, dur) - a > 0.05]
