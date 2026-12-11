"""Sentence segmentation over word timestamps, and overlapping transcript windows for the LLM.

Clip boundaries are always sentence boundaries: the LLM picks sentence ids, never raw
timestamps, so a clip can't start mid-sentence or cut a word in half.
"""

from __future__ import annotations

import re

from ..models import Sentence, Word

_END = re.compile(r"[.!?…]+[\"'”’)\]]*$")
_SOFT = re.compile(r"[,;:—–-][\"'”’)\]]*$")
_ABBREV = {"mr.", "mrs.", "ms.", "dr.", "st.", "vs.", "e.g.", "i.e.", "jr.", "sr.", "prof.", "no."}


def _is_end(word: str) -> bool:
    return bool(_END.search(word)) and word.lower() not in _ABBREV


def build_sentences(
    words: list[Word],
    *,
    max_gap: float = 1.2,
    max_words: int = 45,
    max_dur: float = 25.0,
) -> list[Sentence]:
    if not words:
        return []
    spans: list[tuple[int, int]] = []
    s = 0
    for i, w in enumerate(words):
        nxt = words[i + 1] if i + 1 < len(words) else None
        gap = (nxt.start - w.end) if nxt else 0.0
        if nxt is None or _is_end(w.text) or gap > max_gap:
            spans.append((s, i + 1))
            s = i + 1

    # split run-ons (Whisper sometimes drops punctuation for a minute at a time)
    out_spans: list[tuple[int, int]] = []
    stack = list(reversed(spans))
    while stack:
        a, b = stack.pop()
        n, dur = b - a, words[b - 1].end - words[a].start
        if (n > max_words or dur > max_dur) and n >= 4:
            cut = _best_split(words, a, b)
            stack.append((cut, b))
            stack.append((a, cut))
        else:
            out_spans.append((a, b))

    return [
        Sentence(
            idx=k,
            start=words[a].start,
            end=words[b - 1].end,
            text=" ".join(w.text for w in words[a:b]),
            w0=a,
            w1=b,
        )
        for k, (a, b) in enumerate(out_spans)
    ]


def _best_split(words: list[Word], a: int, b: int) -> int:
    """Split point (exclusive end of the left part) for words[a:b]; prefers punctuation, then pauses, near the middle."""
    best, best_score = (a + b) // 2, float("-inf")
    for i in range(a + 2, b - 1):  # split after words[i-1]; keep >= 2 words each side
        prev, cur = words[i - 1], words[i]
        gap = cur.start - prev.end
        score = gap * 4 + (2.0 if _SOFT.search(prev.text) else 0.0)
        mid_penalty = abs((i - a) / (b - a) - 0.5)  # 0 at the middle, 0.5 at the ends
        score -= mid_penalty * 2
        if score > best_score:
            best, best_score = i, score
    return best


def build_windows(sentences: list[Sentence], window_s: float, overlap_s: float) -> list[tuple[int, int]]:
    """Overlapping windows as (first_sentence, end_sentence_exclusive), aligned to sentence edges."""
    n = len(sentences)
    if n == 0:
        return []
    out: list[tuple[int, int]] = []
    start = 0
    while start < n:
        j = start
        while j + 1 < n and sentences[j + 1].end - sentences[start].start <= window_s:
            j += 1
        out.append((start, j + 1))
        if j + 1 >= n:
            break
        resume_at = sentences[j].end - overlap_s
        k = start + 1
        while k <= j and sentences[k].start < resume_at:
            k += 1
        start = max(start + 1, k)
    return out


def fmt_ts(t: float) -> str:
    m, s = divmod(max(0.0, t), 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m}:{s:04.1f}"
