"""Sidecar .srt (platform-uploadable closed captions), phrase-level rather than 2-4 word pages."""

from __future__ import annotations

import re

from .grouping import CapWord

_BREAK = re.compile(r"[.!?…,;:][\"'”’)\]]*$")


def srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(
    words: list[CapWord], *, max_chars: int = 42, max_dur: float = 3.5, max_gap: float = 0.6
) -> str:
    cues: list[list[CapWord]] = []
    cur: list[CapWord] = []
    for w in words:
        if cur:
            text_len = sum(len(x.text) + 1 for x in cur) + len(w.text)
            if text_len > max_chars or w.end - cur[0].start > max_dur or w.start - cur[-1].end > max_gap:
                cues.append(cur)
                cur = []
        cur.append(w)
        if _BREAK.search(w.text) and sum(len(x.text) + 1 for x in cur) > max_chars * 0.6:
            cues.append(cur)
            cur = []
    if cur:
        cues.append(cur)

    lines: list[str] = []
    for i, cue in enumerate(cues, 1):
        end = cue[-1].end
        if i < len(cues):
            end = min(end + 0.2, cues[i][0].start)
        lines += [str(i), f"{srt_time(cue[0].start)} --> {srt_time(end)}", " ".join(w.text for w in cue), ""]
    return "\n".join(lines)
