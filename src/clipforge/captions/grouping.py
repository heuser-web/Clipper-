"""Group clip words into short caption "pages" (2-4 words) for word-by-word animated captions."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from ..models import Word

_SENT_END = re.compile(r"[.!?…][\"'”’)\]]*$")


@dataclass
class CapWord:
    text: str
    start: float  # seconds, relative to the clip
    end: float


@dataclass
class Page:
    words: list[CapWord] = field(default_factory=list)

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end

    @property
    def chars(self) -> int:
        return sum(len(w.text) for w in self.words) + max(0, len(self.words) - 1)


def clip_words(
    words: list[Word],
    start: float,
    end: float,
    time_map: Callable[[float], float | None] | None = None,
) -> list[CapWord]:
    """Words inside [start, end], re-timed to the clip timeline.

    `time_map` maps a source timestamp to clip time (None = removed). M2's silence /
    filler removal supplies one; M1 is a plain offset.
    """
    out: list[CapWord] = []
    dur = end - start
    for w in words:
        if w.end <= start or w.start >= end:
            continue
        if time_map is None:
            s, e = w.start - start, w.end - start
        else:
            s, e = time_map(w.start), time_map(w.end)
            if s is None or e is None:
                continue
        s, e = max(0.0, s), min(dur, e)
        if e - s < 0.02:
            e = s + 0.02
        out.append(CapWord(w.text, s, e))
    return out


def group_pages(
    words: list[CapWord],
    *,
    max_words: int = 4,
    max_chars: int = 20,
    max_gap: float = 0.45,
    max_dur: float = 2.6,
) -> list[Page]:
    pages: list[Page] = []
    cur = Page()
    for w in words:
        if cur.words:
            prev = cur.words[-1]
            would_chars = cur.chars + 1 + len(w.text)
            if (
                len(cur.words) >= max_words
                or would_chars > max_chars
                or (w.start - prev.end) > max_gap
                or (w.end - cur.start) > max_dur
            ):
                pages.append(cur)
                cur = Page()
        cur.words.append(w)
        if _SENT_END.search(w.text) and len(cur.words) >= 2:
            pages.append(cur)
            cur = Page()
    if cur.words:
        pages.append(cur)
    return _merge_orphans(pages, max_words=max_words, max_chars=max_chars, max_gap=max_gap)


def _merge_orphans(pages: list[Page], *, max_words: int, max_chars: int, max_gap: float) -> list[Page]:
    """Avoid lone one-word pages where a neighbour has room (allow slight char overflow)."""
    out: list[Page] = []
    i = 0
    while i < len(pages):
        p = pages[i]
        if len(p.words) == 1:
            w = p.words[0]
            prev = out[-1] if out else None
            nxt = pages[i + 1] if i + 1 < len(pages) else None
            if (
                prev
                and len(prev.words) < max_words
                and w.start - prev.end <= max_gap
                and prev.chars + 1 + len(w.text) <= max_chars + 6
                and not _SENT_END.search(prev.words[-1].text)
            ):
                prev.words.append(w)
                i += 1
                continue
            if (
                nxt
                and len(nxt.words) < max_words
                and nxt.start - w.end <= max_gap
                and nxt.chars + 1 + len(w.text) <= max_chars + 6
                and not _SENT_END.search(w.text)
            ):
                nxt.words.insert(0, w)
                i += 1
                continue
        out.append(p)
        i += 1
    return out
