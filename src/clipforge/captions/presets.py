"""Caption style presets. Add a preset = add an entry here (fonts live in assets/fonts).

Safe zone (1080x1920): TikTok / Reels / Shorts put UI over roughly the bottom 25%, the
top ~10% and a ~150 px strip on the right. Captions sit at ~62-69% of the height with a
wider right margin; the hook overlay sits under the top UI band.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class CaptionPreset:
    name: str
    font: str
    size: int
    primary: str  # "#RRGGBB" base text colour
    highlight: str  # active-word colour (or karaoke "sung" colour)
    outline_color: str = "#000000"
    outline: float = 6.0
    shadow: float = 2.0
    shadow_color: str = "#000000"
    shadow_alpha: int = 0x60  # 0 = opaque, 255 = invisible
    uppercase: bool = False
    strip_punct: bool = False  # drop trailing , . ; : (keep ? and !)
    mode: Literal["highlight", "karaoke", "plain"] = "highlight"
    pop: bool = False  # scale-in when a new caption page appears
    max_words: int = 4
    max_chars: int = 20
    margin_v: int = 600  # px from bottom (bottom-centre alignment)
    margin_l: int = 90
    margin_r: int = 170  # keep clear of the right-hand action buttons
    spacing: float = 0.0
    emphasis: str | None = None  # colour for numbers and power words (None = no emphasis)


@dataclass(frozen=True)
class HookStyle:
    font: str = "Montserrat ExtraBold"
    size: int = 62
    text_color: str = "#000000"
    box_color: str = "#FFFFFF"
    box_alpha: int = 0x00
    padding: float = 16.0  # BorderStyle=3 box padding
    margin_v: int = 250  # px from top
    margin_l: int = 110
    margin_r: int = 190


PRESETS: dict[str, CaptionPreset] = {
    "bold-pop": CaptionPreset(
        name="bold-pop",
        font="Montserrat Black",
        size=88,
        primary="#FFFFFF",
        highlight="#FFE500",
        outline=7.0,
        shadow=3.0,
        uppercase=True,
        strip_punct=True,
        mode="highlight",
        pop=True,
        max_words=3,
        max_chars=18,
        margin_v=620,
        emphasis="#3CF0A0",
    ),
    # Mixed case, cyan active word, yellow numbers and power words: reads as a produced
    # podcast clip rather than a meme, which suits business, money and education niches.
    "podcast-pro": CaptionPreset(
        name="podcast-pro",
        font="Montserrat ExtraBold",
        size=76,
        primary="#FFFFFF",
        highlight="#22D3EE",
        outline=6.0,
        shadow=3.0,
        shadow_alpha=0x40,
        uppercase=False,
        strip_punct=True,
        mode="highlight",
        pop=True,
        max_words=3,
        max_chars=20,
        margin_v=600,
        emphasis="#FFE500",
    ),
    "minimal": CaptionPreset(
        name="minimal",
        font="Montserrat SemiBold",
        size=62,
        primary="#FFFFFF",
        highlight="#FFFFFF",
        outline=0.0,
        shadow=3.0,
        shadow_alpha=0x40,
        mode="plain",
        max_words=4,
        max_chars=26,
        margin_v=560,
    ),
    "karaoke": CaptionPreset(
        name="karaoke",
        font="Montserrat ExtraBold",
        size=80,
        primary="#FFFFFF",
        highlight="#3CF0A0",
        outline=6.0,
        shadow=2.0,
        uppercase=True,
        strip_punct=True,
        mode="karaoke",
        max_words=4,
        max_chars=20,
        margin_v=600,
    ),
}

HOOK = HookStyle()


def get_preset(name: str) -> CaptionPreset:
    try:
        return PRESETS[name]
    except KeyError:
        raise ValueError(f"unknown caption preset {name!r}; choose from {', '.join(PRESETS)}") from None
