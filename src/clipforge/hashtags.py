"""Hashtag lists you keep per niche (data/hashtags.json, editable on the dashboard).

On TikTok, Reels and Shorts, reach depends mostly on watch time and how many viewers finish
the video. Hashtags mainly tell the platform what a clip is about. So the post-text step
uses: the campaign's required tags, 1-3 topic tags (preferably from these lists), and one
broad tag. Don't stack 20 tags.

The lists start with evergreen tags. Update them from what you see trending in your niche:
TikTok's Creative Center (Trends) in a browser, or the search bar on each platform. ClipForge
doesn't scrape the platforms for trends; their terms restrict that.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime

from pydantic import BaseModel, Field

from .config import Settings
from .models import utcnow
from .workspace import read_model, write_json

MAX_NICHES = 40
MAX_PER_NICHE = 30
_TAG_OK = re.compile(r"^#[A-Za-z0-9_]{2,60}$")

STARTER_POOLS: dict[str, list[str]] = {
    "general": ["#podcast", "#podcastclips", "#interview", "#viral"],
    "business": ["#entrepreneur", "#business", "#startup", "#smallbusiness", "#sales", "#marketing"],
    "money": ["#money", "#investing", "#personalfinance", "#financialfreedom", "#realestate", "#stocks"],
    "self-improvement": ["#mindset", "#motivation", "#selfimprovement", "#discipline", "#success", "#habits"],
    "health": ["#fitness", "#health", "#gym", "#nutrition", "#workout", "#mentalhealth"],
    "relationships": ["#relationships", "#dating", "#relationshipadvice", "#love", "#marriage"],
    "comedy": ["#comedy", "#funny", "#standup", "#jokes", "#lol"],
    "tech": ["#tech", "#ai", "#artificialintelligence", "#technology", "#coding", "#startups"],
    "sports": ["#sports", "#nba", "#nfl", "#soccer", "#football", "#athlete"],
    "gaming": ["#gaming", "#gamer", "#videogames", "#twitch", "#streamer"],
    "news & culture": ["#news", "#politics", "#history", "#culture", "#storytime"],
}


class HashtagPools(BaseModel):
    pools: dict[str, list[str]] = Field(
        default_factory=lambda: {k: list(v) for k, v in STARTER_POOLS.items()}
    )
    updated_at: datetime | None = None  # None = still the starter lists
    note: str = ""

    def fingerprint(self) -> str:
        return hashlib.sha1(json.dumps(self.pools, sort_keys=True).encode()).hexdigest()[:12]

    def prompt_text(self) -> str:
        return "\n".join(f"- {name}: {' '.join(tags)}" for name, tags in self.pools.items() if tags)

    def all_tags(self) -> list[str]:
        seen, out = set(), []
        for tags in self.pools.values():
            for t in tags:
                if t.lower() not in seen:
                    seen.add(t.lower())
                    out.append(t)
        return out


def clean_tag(t: str) -> str | None:
    t = "#" + re.sub(r"\s+", "", t.strip().lstrip("#"))
    return t if _TAG_OK.match(t) else None


def clean_pools(raw: dict[str, list[str]]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for name, tags in list(raw.items())[:MAX_NICHES]:
        name = " ".join(str(name).split())[:40]
        if not name:
            continue
        seen, keep = set(), []
        for t in tags or []:
            c = clean_tag(str(t))
            if c and c.lower() not in seen:
                seen.add(c.lower())
                keep.append(c)
        out[name] = keep[:MAX_PER_NICHE]
    return out


def pools_path(settings: Settings):
    return settings.data_dir / "hashtags.json"


def load_pools(settings: Settings) -> HashtagPools:
    return read_model(pools_path(settings), HashtagPools) or HashtagPools()


def save_pools(settings: Settings, pools: dict[str, list[str]], note: str = "") -> HashtagPools:
    hp = HashtagPools(pools=clean_pools(pools), updated_at=utcnow(), note=note[:500])
    write_json(pools_path(settings), hp)
    return hp


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 2}


def _tag_words(tag: str) -> set[str]:
    body = tag.lstrip("#")
    parts = re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", body) or [body]
    return {p.lower() for p in parts if len(p) > 2} | {body.lower()}


def pick_offline(pools: HashtagPools, text: str, k: int = 3) -> tuple[list[str], str | None]:
    """(topic tags, broad tag) by word overlap with the clip text. Used when no LLM is available."""
    words = _words(text)
    scored = []
    for name, tags in pools.pools.items():
        if name == "general":
            continue
        niche_hit = len(_words(name) & words)
        for i, t in enumerate(tags):
            hit = len(_tag_words(t) & words)
            if hit or niche_hit:
                scored.append((hit * 2 + niche_hit, -i, t))
    scored.sort(reverse=True)
    topic, seen = [], set()
    for _s, _i, t in scored:
        if t.lower() not in seen:
            seen.add(t.lower())
            topic.append(t)
        if len(topic) >= k:
            break
    general = pools.pools.get("general") or []
    return topic, (general[0] if general else None)
