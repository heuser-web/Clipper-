"""ASS subtitle generation for burned-in, word-by-word animated captions (rendered by libass in ffmpeg).

Times are handled in integer centiseconds (ASS precision) so consecutive events share exact
boundaries and never overlap; overlapping events on one layer would make libass stack lines.
"""

from __future__ import annotations

import re

from .grouping import Page
from .presets import HOOK, CaptionPreset, HookStyle

_TRAIL_PUNCT = re.compile(r"[,.;:…]+$")
_WORD = re.compile(r"[^a-z0-9$%']+")
# Words that carry the stakes of a sentence. Painted in the preset's emphasis colour so the
# eye catches the claim even with the sound off (most feed viewing starts muted).
_POWER = """never always nobody everyone everybody nothing everything million millions billion billions
    thousand secret secrets crazy insane biggest worst best only first last every zero free money
    rich broke dead die died kill killed love hate war truth lie lied lies wrong mistake mistakes
    stop quit fired banned illegal shocking shocked impossible guaranteed guarantee warning danger
    dangerous huge massive tiny double half percent"""
POWER_WORDS = frozenset(_POWER.split())


def is_emphasis(word: str) -> bool:
    """Numbers, money, percentages and power words."""
    w = _WORD.sub("", word.lower())
    return bool(w) and (any(ch.isdigit() for ch in w) or "$" in w or "%" in w or w in POWER_WORDS)


def ass_color(hex_rgb: str, alpha: int = 0) -> str:
    h = hex_rgb.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


def cs(t: float) -> int:
    return max(0, int(round(t * 100)))


def ass_time(c: int) -> str:
    h, rem = divmod(c, 360000)
    m, rem = divmod(rem, 6000)
    s, cc = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cc:02d}"


def clean_text(text: str, *, uppercase: bool = False, strip_punct: bool = False) -> str:
    t = text.replace("{", "(").replace("}", ")").replace("\\", "/").replace("\n", " ").strip()
    if strip_punct:
        t = _TRAIL_PUNCT.sub("", t) or t
    return t.upper() if uppercase else t


def page_windows(pages: list[Page], duration: float, *, hold_gap: float = 0.7) -> list[tuple[int, int]]:
    """[start_cs, end_cs) per page. Pages stay up through short pauses, never overlapping the next."""
    out: list[tuple[int, int]] = []
    end_cap = cs(duration)
    for i, p in enumerate(pages):
        start = cs(p.start)
        if out:
            start = max(start, out[-1][1])
        if i + 1 < len(pages):
            nxt = cs(pages[i + 1].start)
            gap = pages[i + 1].start - p.end
            end = nxt if gap <= hold_gap else min(nxt, cs(p.end + 0.25))
        else:
            end = min(end_cap, cs(p.end + 0.4)) if end_cap else cs(p.end + 0.4)
        end = max(end, start + 1)
        out.append((start, end))
    return out


def _style_line(name: str, font: str, size: int, primary: str, secondary: str, outline_c: str, back_c: str,
                border_style: int, outline: float, shadow: float, alignment: int,
                ml: int, mr: int, mv: int, spacing: float = 0.0) -> str:  # fmt: skip
    return (
        f"Style: {name},{font},{size},{primary},{secondary},{outline_c},{back_c},"
        f"0,0,0,0,100,100,{spacing:g},0,{border_style},{outline:g},{shadow:g},{alignment},{ml},{mr},{mv},1"
    )


def build_ass(
    pages: list[Page],
    preset: CaptionPreset,
    *,
    duration: float,
    width: int = 1080,
    height: int = 1920,
    hook_text: str | None = None,
    hook_s: float = 3.0,
    hook: HookStyle = HOOK,
) -> str:
    pr = ass_color(preset.primary)
    hl = ass_color(preset.highlight)
    if preset.mode == "karaoke":  # \kf sweeps from Secondary (unsung) to Primary (sung)
        style_primary, style_secondary = hl, pr
    else:
        style_primary, style_secondary = pr, hl
    styles = [
        _style_line(
            "Caption", preset.font, preset.size, style_primary, style_secondary,
            ass_color(preset.outline_color), ass_color(preset.shadow_color, preset.shadow_alpha),
            1, preset.outline, preset.shadow, 2, preset.margin_l, preset.margin_r, preset.margin_v, preset.spacing,
        ),
        _style_line(
            "Hook", hook.font, hook.size, ass_color(hook.text_color), ass_color(hook.text_color),
            ass_color(hook.box_color, hook.box_alpha), ass_color(hook.box_color, hook.box_alpha),
            3, hook.padding, 0, 8, hook.margin_l, hook.margin_r, hook.margin_v,
        ),
    ]  # fmt: skip

    events: list[str] = []

    def dialogue(layer: int, a: int, b: int, style: str, text: str) -> None:
        if b > a:
            events.append(f"Dialogue: {layer},{ass_time(a)},{ass_time(b)},{style},,0,0,0,,{text}")

    for page, (p0, p1) in zip(pages, page_windows(pages, duration), strict=True):
        toks = [
            clean_text(w.text, uppercase=preset.uppercase, strip_punct=preset.strip_punct) for w in page.words
        ]
        pop = r"{\fscx86\fscy86\t(0,110,\fscx100\fscy100)}" if preset.pop else ""

        if preset.mode == "plain":
            dialogue(0, p0, p1, "Caption", pop + " ".join(toks))
            continue

        # boundaries: page start, each later word's start, page end
        bounds = [p0] + [min(max(cs(w.start), p0), p1) for w in page.words[1:]] + [p1]
        for i in range(1, len(bounds)):
            bounds[i] = max(bounds[i], bounds[i - 1])

        if preset.mode == "karaoke":
            parts = []
            for i, tok in enumerate(toks):
                end_i = (
                    bounds[i + 1] if i + 1 < len(toks) else min(p1, max(cs(page.words[i].end), bounds[i] + 1))
                )
                parts.append(f"{{\\kf{max(1, end_i - bounds[i])}}}{tok}")
            dialogue(0, p0, p1, "Caption", pop + " ".join(parts))
            continue

        # highlight: one event per active word; the whole line stays put, only colour moves.
        # Emphasis words keep their own colour (and a touch of size) when they aren't active.
        em = ass_color(preset.emphasis) if preset.emphasis else None
        marked = [bool(em) and is_emphasis(w.text) for w in page.words]

        def fmt(j: int, t: str, active: bool, marked: list[bool] = marked, em: str | None = em) -> str:
            if active:
                return f"{{\\1c{hl}}}{t}{{\\1c{pr}}}"
            if marked[j]:
                return f"{{\\1c{em}\\fscx108\\fscy108}}{t}{{\\1c{pr}\\fscx100\\fscy100}}"
            return t

        for i in range(len(toks)):
            a, b = bounds[i], bounds[i + 1]
            if b <= a:
                continue
            line = " ".join(fmt(j, t, j == i) for j, t in enumerate(toks))
            dialogue(0, a, b, "Caption", (pop if i == 0 else "") + line)

    if hook_text:
        txt = clean_text(hook_text)
        dialogue(1, 0, min(cs(hook_s), cs(duration) or cs(hook_s)), "Hook", r"{\fad(150,250)}" + txt)

    header = "\n".join(
        [
            "[Script Info]",
            "; generated by ClipForge",
            "ScriptType: v4.00+",
            f"PlayResX: {width}",
            f"PlayResY: {height}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "YCbCr Matrix: TV.709",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            *styles,
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )
    return header + "\n" + "\n".join(events) + "\n"
