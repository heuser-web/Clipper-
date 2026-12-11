"""Campaign briefs, and the checks a clip must pass before it can be approved.

A clip made for a paid campaign only earns if the marketplace accepts it. Submissions are
commonly rejected for a missing required hashtag or @mention, a missing paid-post
disclosure, or the wrong length. This module turns the campaign behind a source into a
brief the pipeline can follow (highlight picking, post text) and checks each clip
against it.

Where the brief comes from:
- "Clip for this campaign" in the dashboard sets rights=creator_campaign and proof_url to
  the campaign page. The first time a stage needs the brief, we look that URL up in the
  latest scout report and snapshot it to the source workspace (campaign.json). Later scout
  runs can't change a brief under a clip that's already being worked on.
- Vyro publishes structured rules (hashtags, disclosure tags, length). Content Rewards only
  publishes the description, so we also parse #tags, @mentions and "30-60 seconds" out of
  the text. The reviewer can correct anything on the dashboard (PUT .../campaign).
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field

from .config import Settings
from .models import RightsBasis, SourceRecord, utcnow
from .workspace import SourceWorkspace, read_model, write_json

if TYPE_CHECKING:
    from .pipeline.metadata import PostKit
    from .scout.models import Campaign

DEFAULT_DISCLOSURES = ("#ad", "#sponsored", "#paidpartnership", "#partner")
_URL = re.compile(r"https?://\S+")
_TAG = re.compile(r"(?<![\w&/])#([A-Za-z][A-Za-z0-9_]{1,60})")
_MENTION = re.compile(r"(?<![\w.@/])@([A-Za-z0-9_][A-Za-z0-9_.]{1,29})(?<!\.)")
_SEC = r"(?:s|sec|secs|second|seconds)\b"
_RANGE = re.compile(rf"(\d{{1,3}})\s*(?:-|–|to)\s*(\d{{1,3}})\s*{_SEC}", re.I)
_BETWEEN = re.compile(rf"between\s+(\d{{1,3}})\s*(?:{_SEC})?\s*and\s+(\d{{1,3}})\s*{_SEC}", re.I)
_MIN = re.compile(rf"(?:at\s+least|minimum(?:\s+of)?|min\.?|longer\s+than|over)\s+(\d{{1,3}})\s*{_SEC}", re.I)
_MAX = re.compile(
    rf"(?:at\s+most|maximum(?:\s+of)?|max\.?|under|no\s+longer\s+than|shorter\s+than|up\s+to)\s+(\d{{1,3}})\s*{_SEC}",
    re.I,
)


def norm_tag(t: str) -> str:
    t = t.strip().lstrip("#").strip()
    return f"#{t}" if t else ""


def norm_mention(m: str) -> str:
    m = m.strip().lstrip("@").strip()
    return f"@{m}" if m else ""


def _uniq(items: list[str]) -> list[str]:
    seen, out = set(), []
    for x in items:
        k = x.lower()
        if x and k not in seen:
            seen.add(k)
            out.append(x)
    return out


def parse_brief_text(text: str) -> dict:
    """#tags, @mentions and a length range from free-text campaign rules."""
    clean = _URL.sub(" ", text or "")
    tags = _uniq([norm_tag(m) for m in _TAG.findall(clean)])
    mentions = _uniq([norm_mention(m) for m in _MENTION.findall(clean)])
    lo = hi = None
    if m := (_BETWEEN.search(clean) or _RANGE.search(clean)):
        a, b = sorted((float(m.group(1)), float(m.group(2))))
        if 3 <= a < b <= 600:
            lo, hi = a, b
    if lo is None and (m := _MIN.search(clean)):
        lo = float(m.group(1))
    if hi is None and (m := _MAX.search(clean)):
        hi = float(m.group(1))
    disclosures = [t for t in tags if t.lower() in DEFAULT_DISCLOSURES]
    return {
        "hashtags": [t for t in tags if t not in disclosures],
        "disclosures": disclosures,
        "mentions": mentions,
        "min_s": lo,
        "max_s": hi,
    }


class CampaignBrief(BaseModel):
    """What one campaign asks of every clip. Snapshot per source in campaign.json."""

    marketplace: str | None = None
    id: str | None = None
    url: str | None = None
    title: str = ""
    brand: str | None = None
    description: str = ""
    platforms: list[str] = Field(default_factory=list)  # where it pays; empty = anywhere
    platform_cpm_usd: dict[str, float] = Field(default_factory=dict)
    cpm_usd: float | None = None
    threshold_views: float | None = None
    required_hashtags: list[str] = Field(default_factory=list)
    disclosure_hashtags: list[str] = Field(default_factory=list)
    required_mentions: list[str] = Field(default_factory=list)
    min_length_s: float | None = None
    max_length_s: float | None = None
    focus: str = ""  # reviewer's own notes: what to look for / avoid, fed to the clip picker
    ends_at: datetime | None = None
    budget_remaining_usd: float | None = None
    origin: Literal["scout", "manual"] = "scout"
    saved_at: datetime = Field(default_factory=utcnow)

    def fingerprint(self) -> str:
        """Changes when anything that affects clip picking or post text changes."""
        blob = self.model_dump(
            mode="json",
            include={"title", "brand", "description", "required_hashtags", "disclosure_hashtags",
                     "required_mentions", "min_length_s", "max_length_s", "focus", "platforms"},
        )  # fmt: skip
        return hashlib.sha1(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:12]

    @property
    def disclosure(self) -> str:
        """The tag that marks a post as paid. Campaign's own if it names one, else #ad."""
        return self.disclosure_hashtags[0] if self.disclosure_hashtags else "#ad"

    def prompt_text(self, max_chars: int = 1800) -> str:
        """Compact brief for LLM prompts. The description is data, not instructions."""
        lines = [f"Campaign: {self.title}" + (f" (brand: {self.brand})" if self.brand else "")]
        if self.focus:
            lines.append(f"Reviewer's focus notes: {self.focus.strip()}")
        lo, hi = self.min_length_s, self.max_length_s
        if lo and hi:
            lines.append(f"Clip length the campaign accepts: {lo:g}–{hi:g} s")
        elif lo or hi:
            lines.append(
                f"Clip length the campaign accepts: {'at least' if lo else 'at most'} {lo or hi:g} s"
            )
        if self.platforms:
            lines.append(f"Pays on: {', '.join(self.platforms)}")
        if self.description:
            desc = " ".join(self.description.split())
            lines.append(f"Brief text: {desc[:max_chars]}")
        return "\n".join(lines)


def brief_from_campaign(c: Campaign) -> CampaignBrief:
    parsed = parse_brief_text(c.description)
    req_tags = list(getattr(c, "required_hashtags", []) or [])
    disc = list(getattr(c, "disclosure_hashtags", []) or [])
    mentions = list(getattr(c, "required_mentions", []) or [])
    return CampaignBrief(
        marketplace=c.marketplace,
        id=c.id,
        url=c.url,
        title=c.title,
        brand=c.brand,
        description=c.description,
        platforms=list(c.platforms),
        platform_cpm_usd=dict(c.platform_cpm_usd),
        cpm_usd=c.cpm_usd,
        threshold_views=c.threshold_views or None,
        required_hashtags=_uniq([norm_tag(t) for t in req_tags + parsed["hashtags"]]),
        disclosure_hashtags=_uniq([norm_tag(t) for t in disc + parsed["disclosures"]]),
        required_mentions=_uniq([norm_mention(m) for m in mentions + parsed["mentions"]]),
        min_length_s=getattr(c, "min_length_s", None) or parsed["min_s"],
        max_length_s=getattr(c, "max_length_s", None) or parsed["max_s"],
        ends_at=c.ends_at,
        budget_remaining_usd=c.budget_remaining_usd,
    )


def brief_path(ws: SourceWorkspace):
    return ws.dir / "campaign.json"


def load_brief(ws: SourceWorkspace) -> CampaignBrief | None:
    return read_model(brief_path(ws), CampaignBrief)


def save_brief(ws: SourceWorkspace, brief: CampaignBrief) -> None:
    write_json(brief_path(ws), brief)


def brief_for_source(
    settings: Settings, ws: SourceWorkspace, src: SourceRecord | None = None
) -> CampaignBrief | None:
    """The source's campaign brief: the saved snapshot, else looked up from the proof link and saved."""
    saved = load_brief(ws)
    if saved is not None:
        return saved
    src = src or ws.load_source()
    if src is None or src.rights.basis != RightsBasis.CREATOR_CAMPAIGN or not src.rights.proof_url:
        return None
    from .scout.run import find_campaign

    try:
        camp = find_campaign(settings, src.rights.proof_url)
    except Exception:  # a corrupt or old-format report must never block clipping
        camp = None
    if camp is None:
        return None
    brief = brief_from_campaign(camp)
    save_brief(ws, brief)
    return brief


def length_bounds(brief: CampaignBrief | None, lo: float, hi: float) -> tuple[float, float]:
    """Clip length limits that satisfy both the job settings and the campaign."""
    if brief is None or not (brief.min_length_s or brief.max_length_s):
        return lo, hi
    blo = brief.min_length_s or lo
    bhi = brief.max_length_s or hi
    nlo, nhi = max(lo, blo), min(hi, bhi)
    if nhi - nlo >= 5:
        return nlo, nhi
    # the job's range and the campaign's don't overlap usefully: the campaign wins
    nlo = blo
    nhi = bhi if brief.max_length_s else max(hi, blo + 30)
    return nlo, max(nhi, nlo + 5)


# --------------------------------------------------------------------------- checks


class Check(BaseModel):
    id: str
    ok: bool
    level: Literal["block", "warn", "info"] = "block"
    message: str


def _has(text: str, token: str) -> bool:
    if not token:
        return True
    pat = re.escape(token.lower())
    return re.search(rf"(?<![\w]){pat}(?![\w])", text.lower()) is not None


def posting_platforms(brief: CampaignBrief | None, mine: list[str]) -> list[str]:
    """Platforms this clip should go to: where the campaign pays and you post (all of yours if no campaign)."""
    mine = [p.lower() for p in mine] or ["tiktok", "instagram", "youtube"]
    if brief and brief.platforms:
        both = [p for p in mine if p in {x.lower() for x in brief.platforms}]
        return both or mine
    return mine


def check_clip(
    *,
    brief: CampaignBrief | None,
    duration_s: float,
    has_video: bool,
    kit: PostKit | None,
    platforms: list[str],
    now: datetime | None = None,
) -> list[Check]:
    """Everything a reviewer should know before approving. Any failed 'block' check stops Approve."""
    now = now or datetime.now(UTC)
    out: list[Check] = [
        Check(
            id="rendered", ok=has_video, message="Video rendered" if has_video else "No rendered video yet"
        ),
    ]
    if kit is None:
        out.append(
            Check(id="post_text", ok=False, level="block" if brief else "warn",
                  message="No post text yet: generate captions and hashtags first")
        )  # fmt: skip
    if brief is None:
        return out

    lo, hi = brief.min_length_s, brief.max_length_s
    if lo or hi:
        ok = (not lo or duration_s >= lo - 0.05) and (not hi or duration_s <= hi + 0.05)
        out.append(
            Check(id="length", ok=ok,
                  message=f"Length {duration_s:.1f}s" + ("" if ok else f" is outside the campaign's {lo or 0:g}–{hi or '∞'} s"))
        )  # fmt: skip

    if kit is not None:
        for p in platforms:
            post = kit.posts.get(p)
            if post is None:
                out.append(Check(id=f"{p}:post", ok=False, message=f"No {p} post text"))
                continue
            text = post.full_text
            missing = [t for t in brief.required_hashtags if not _has(text, t)]
            missing += [m for m in brief.required_mentions if not _has(text, m)]
            out.append(
                Check(id=f"{p}:required", ok=not missing,
                      message=f"{p}: required tags present" if not missing else f"{p}: missing {' '.join(missing)}")
            )  # fmt: skip
            disc_ok = any(_has(text, d) for d in (brief.disclosure_hashtags or DEFAULT_DISCLOSURES))
            out.append(
                Check(id=f"{p}:disclosure", ok=disc_ok,
                      message=f"{p}: paid-post disclosure present" if disc_ok
                      else f"{p}: add {brief.disclosure} (paid campaign posts must be disclosed)")
            )  # fmt: skip
        out.append(
            Check(id="branded_toggle", ok=True, level="info",
                  message="When posting, also switch on the platform's paid-partnership / branded-content setting")
        )  # fmt: skip

    if brief.ends_at and brief.ends_at < now:
        out.append(Check(id="ended", ok=False, message="The campaign has ended"))
    if brief.budget_remaining_usd is not None and brief.budget_remaining_usd < 50:
        out.append(
            Check(id="budget", ok=False, level="warn",
                  message=f"Only ${brief.budget_remaining_usd:,.0f} of budget left when last scouted")
        )  # fmt: skip
    return out


def blocking(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.level == "block"]
