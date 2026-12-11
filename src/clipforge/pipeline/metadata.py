"""POST TEXT: what to paste when posting each clip, per platform.

For every rendered clip this writes clips/{id}/post.json with, per platform:
- a caption (YouTube: title + description) written by the LLM from the clip transcript, or a
  plain template when there's no API key
- hashtags: the campaign's required tags + 1-3 topic tags + 1 broad tag, capped per platform
- the campaign's required @mentions
- a paid-post disclosure (#ad, or the campaign's own tag) at the start, for campaign clips
- the creator credit line

Reviewer edits are kept (generated_by="edited") until someone asks to regenerate.
Platform limits change. They live in PLATFORM_RULES; check each platform's current help
pages before relying on them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field

from .. import niches
from ..campaigns import DEFAULT_DISCLOSURES, CampaignBrief, brief_for_source, posting_platforms
from ..config import Settings
from ..errors import LLMError
from ..hashtags import HashtagPools, clean_tag, load_pools, pick_offline
from ..llm import LLMClient
from ..llm.prompts import load_prompt
from ..models import ClipRecord, Transcript, utcnow
from ..workspace import SourceWorkspace, read_model, write_json

log = logging.getLogger(__name__)

PROMPT = "post_metadata"
KIT_VERSION = 2
_HASHTAG_IN_TEXT = re.compile(r"(?<![\w&])#[A-Za-z0-9_]+")
_MENTION_IN_TEXT = re.compile(r"(?<![\w.])@[A-Za-z0-9_.]+")


@dataclass(frozen=True)
class PlatformRule:
    caption_max: int
    hashtags_max: int
    title_max: int = 0  # 0 = the platform has no separate title


PLATFORM_RULES: dict[str, PlatformRule] = {
    "tiktok": PlatformRule(caption_max=2200, hashtags_max=5),
    "instagram": PlatformRule(caption_max=2200, hashtags_max=5),
    "youtube": PlatformRule(
        caption_max=5000, hashtags_max=3, title_max=100
    ),  # description; 3 tags show above the title
}


class PlatformPost(BaseModel):
    platform: str
    title: str = ""  # YouTube only
    caption: str = ""  # body text, without tags (YouTube: the description)
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    disclosure: str | None = None
    credit: str | None = None
    alternatives: list[str] = Field(default_factory=list)  # other caption angles to A/B test

    @computed_field  # type: ignore[prop-decorator]
    @property
    def text(self) -> str:
        """Ready to paste into the caption (YouTube: description) box."""
        head = f"{self.disclosure} {self.caption}".strip() if self.disclosure else self.caption
        blocks = [head, " ".join(self.mentions), self.credit or "", " ".join(self.hashtags)]
        return "\n\n".join(b for b in blocks if b.strip())

    @property
    def full_text(self) -> str:
        return f"{self.title}\n{self.text}" if self.title else self.text


class PostKit(BaseModel):
    clip_id: str
    posts: dict[str, PlatformPost]
    topic_tags: list[str] = Field(default_factory=list)
    broad_tag: str | None = None
    required_tags: list[str] = Field(default_factory=list)  # campaign tags at generation time
    generated_by: Literal["llm", "template", "edited"] = "template"
    model: str | None = None
    campaign_url: str | None = None
    fingerprint: str = ""
    created_at: datetime = Field(default_factory=utcnow)


def kit_path(ws: SourceWorkspace, clip_id: str):
    return ws.clip_dir(clip_id) / "post.json"


def load_kit(ws: SourceWorkspace, clip_id: str) -> PostKit | None:
    return read_model(kit_path(ws, clip_id), PostKit)


def clip_text(transcript: Transcript, start: float, end: float, max_chars: int = 3000) -> str:
    return " ".join(w.text for w in transcript.words if w.end > start and w.start < end)[:max_chars]


def _strip_tags(text: str) -> str:
    t = _HASHTAG_IN_TEXT.sub("", text or "")
    t = _MENTION_IN_TEXT.sub("", t)
    return re.sub(r"[ \t]+", " ", t).strip()


def _uniq(tags: list[str]) -> list[str]:
    seen, out = set(), []
    for t in tags:
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def assemble(
    platform: str,
    *,
    caption: str,
    title: str,
    topic_tags: list[str],
    broad_tag: str | None,
    brief: CampaignBrief | None,
    credit: str | None,
    alternatives: list[str] | None = None,
) -> PlatformPost:
    rule = PLATFORM_RULES.get(platform, PLATFORM_RULES["tiktok"])
    disclosure = brief.disclosure if brief else None
    # disclosure tags never count as topic tags: the disclosure goes first, once, on its own
    disclosures = (
        {d.lower() for d in ([disclosure] if disclosure else [])}
        | {d.lower() for d in (brief.disclosure_hashtags if brief else [])}
        | set(DEFAULT_DISCLOSURES)
    )
    required = _uniq(brief.required_hashtags if brief else [])
    extra = [
        t for t in _uniq([*topic_tags, *([broad_tag] if broad_tag else [])]) if t.lower() not in disclosures
    ]
    extra = [t for t in extra if t.lower() not in {r.lower() for r in required}]
    room = max(0, rule.hashtags_max - len(required))
    hashtags = [*required, *extra[:room]]
    post = PlatformPost(
        platform=platform,
        title=_strip_tags(title)[: rule.title_max] if rule.title_max else "",
        caption=_strip_tags(caption),
        hashtags=hashtags,
        mentions=_uniq(brief.required_mentions if brief else []),
        disclosure=disclosure,
        credit=credit,
        alternatives=[a for a in (_strip_tags(x) for x in alternatives or []) if a][:2],
    )
    over = len(post.text) - rule.caption_max
    if over > 0:  # shorten the body, never the required parts
        post.caption = post.caption[: max(0, len(post.caption) - over - 1)].rstrip() + "…"
    return post


def _template(rec: ClipRecord, text: str, pools: HashtagPools, niche: niches.Niche | None = None) -> dict:
    c = rec.candidate
    topic, broad = pick_offline(pools, f"{c.title} {text}")
    if niche:  # the niche's own tags fill the gaps, and its broad tag beats the generic one
        topic = [*topic, *[t for t in niche.hashtags[1:] if t.lower() not in {x.lower() for x in topic}]][:3]
        broad = niche.hashtags[0] if niche.hashtags else broad
    body = c.title if c.title.strip().lower() != c.hook_line.strip().lower() else c.hook_line
    question = next((h for h in c.hook_variants if h.rstrip().endswith("?")), "")
    tiktok = f"{body}\n{question}" if question else body
    return {
        "topic_tags": topic,
        "broad_tag": broad,
        "tiktok": {"caption": tiktok, "alt_caption": c.hook_line if c.hook_line != body else ""},
        "instagram": {"caption": tiktok, "alt_caption": ""},
        "youtube": {"title": c.title, "description": body},
    }


def _from_llm(data: dict, fallback: dict) -> dict:
    """Take what the model returned and fill any gap from the template."""
    out = json.loads(json.dumps(fallback))
    tags = [clean_tag(str(t)) for t in data.get("topic_tags") or [] if isinstance(t, str)]
    tags = [t for t in tags if t][:4]
    if tags:
        out["topic_tags"] = tags
    if isinstance(data.get("broad_tag"), str) and (b := clean_tag(data["broad_tag"])):
        out["broad_tag"] = b
    for p, keys in (
        ("tiktok", ("caption", "alt_caption")),
        ("instagram", ("caption", "alt_caption")),
        ("youtube", ("title", "description")),
    ):
        part = data.get(p)
        if isinstance(part, dict):
            for k in keys:
                v = part.get(k)
                if isinstance(v, str) and v.strip():
                    out[p][k] = " ".join(v.split()) if k == "title" else v.strip()
    return out


def _fingerprint(
    settings: Settings, rec: ClipRecord, brief, pools, platforms, use_llm: bool, niche_id: str | None = None
) -> str:
    c = rec.candidate
    blob = {
        "niche": niche_id,
        "c": [c.title, c.hook_line, c.start, c.end],
        "brief": brief.fingerprint() if brief else None,
        "pools": pools.fingerprint(),
        "platforms": platforms,
        "credit": rec.credit.line,
        "llm": settings.llm_model if use_llm else None,
        "prompt": _prompt_fp(settings) if use_llm else None,
        "v": KIT_VERSION,
    }
    return hashlib.sha1(json.dumps(blob, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _prompt_fp(settings: Settings) -> str:
    h = hashlib.sha256()
    for part in ("system", "user"):
        h.update((settings.prompts_dir / f"{PROMPT}.{part}.md").read_bytes())
    return h.hexdigest()[:12]


def generate_post_kit(
    ws: SourceWorkspace,
    settings: Settings,
    rec: ClipRecord,
    transcript: Transcript,
    *,
    llm: LLMClient | None = None,
    use_llm: bool = True,
    force: bool = False,
) -> tuple[PostKit, bool]:
    """Write clips/{id}/post.json. Returns (kit, cached). Keeps reviewer edits unless force."""
    src = ws.load_source()
    brief = brief_for_source(settings, ws, src)
    pools = load_pools(settings)
    platforms = posting_platforms(brief, settings.post_platforms)
    use_llm = use_llm and (llm is not None or settings.llm_api_key is not None)
    niche_id = ws.niche()
    niche = niches.get_niche(niche_id) if niche_id else None
    fp = _fingerprint(settings, rec, brief, pools, platforms, use_llm, niche_id)
    prev = load_kit(ws, rec.id)
    if prev is not None and not force and (prev.generated_by == "edited" or prev.fingerprint == fp):
        return prev, True

    c = rec.candidate
    text = clip_text(transcript, c.start, c.end)
    fields = _template(rec, text, pools, niche)
    generated_by, model = "template", None
    if use_llm:
        system, user = load_prompt(
            settings.prompts_dir,
            PROMPT,
            title=c.title,
            hook=c.hook_line,
            keywords=", ".join(c.keywords) or "(none given)",
            niche=niche.label if niche else "General",
            caption_voice=niche.caption_voice if niche else "Curious and direct.",
            source_title=(src.title if src else "") or "Untitled",
            creator=(src.creator_name if src else "") or "unknown creator",
            campaign_brief=brief.prompt_text() if brief else "None.",
            hashtag_lists=pools.prompt_text() or "(none)",
            transcript=text or "(no speech)",
        )
        try:
            llm = llm or LLMClient(settings, cache_dir=ws.llm_cache_dir)
            resp = llm.complete_json(system, user, max_tokens=900)
            fields = _from_llm(resp.data, fields)
            generated_by, model = "llm", resp.model or settings.llm_model
        except LLMError as e:
            log.warning("post text for %s fell back to the template: %s", rec.id, e)

    credit = rec.credit.line
    posts = {}
    for p in platforms:
        part = fields.get(p) or fields["tiktok"]
        posts[p] = assemble(
            p,
            caption=part.get("description") if p == "youtube" else part.get("caption", ""),
            title=part.get("title", c.title) if p == "youtube" else "",
            topic_tags=fields["topic_tags"],
            broad_tag=fields["broad_tag"],
            brief=brief,
            credit=credit,
            alternatives=[part.get("alt_caption", "")] if p != "youtube" else [],
        )
    kit = PostKit(
        clip_id=rec.id,
        posts=posts,
        topic_tags=fields["topic_tags"],
        broad_tag=fields["broad_tag"],
        generated_by=generated_by,  # type: ignore[arg-type]
        model=model,
        campaign_url=brief.url if brief else None,
        required_tags=list(brief.required_hashtags) if brief else [],
        fingerprint=fp,
    )
    write_json(kit_path(ws, rec.id), kit)
    return kit, False


def apply_brief(ws: SourceWorkspace, clip_id: str, brief: CampaignBrief | None) -> PostKit | None:
    """Campaign rules changed: update tags, mentions and disclosure in place, keeping the captions.

    Instant and free (no LLM). Tags that were required by the old rules and aren't any more
    are dropped; the reviewer's own tags stay."""
    kit = load_kit(ws, clip_id)
    if kit is None:
        return None
    old_req = {t.lower() for t in kit.required_tags}
    new_req = _uniq(brief.required_hashtags if brief else [])
    disclosures = {d.lower() for d in ([brief.disclosure, *brief.disclosure_hashtags] if brief else [])}
    disclosures |= set(DEFAULT_DISCLOSURES)
    for p, post in kit.posts.items():
        rule = PLATFORM_RULES.get(p, PLATFORM_RULES["tiktok"])
        own = [t for t in post.hashtags if t.lower() not in old_req and t.lower() not in disclosures]
        own = [t for t in own if t.lower() not in {r.lower() for r in new_req}]
        post.hashtags = [*new_req, *own[: max(0, rule.hashtags_max - len(new_req))]]
        post.mentions = _uniq(brief.required_mentions if brief else [])
        post.disclosure = brief.disclosure if brief else None
    kit.required_tags = new_req
    kit.campaign_url = brief.url if brief else None
    write_json(kit_path(ws, clip_id), kit)
    return kit


def edit_kit(ws: SourceWorkspace, clip_id: str, changes: dict[str, dict]) -> PostKit:
    """Apply reviewer edits: {platform: {caption?, title?, hashtags?}}. Marks the kit as edited."""
    kit = load_kit(ws, clip_id)
    if kit is None:
        raise FileNotFoundError("no post text for this clip yet")
    for p, ch in changes.items():
        post = kit.posts.get(p)
        if post is None or not isinstance(ch, dict):
            continue
        if isinstance(ch.get("caption"), str):
            post.caption = ch["caption"].strip()[:5000]
        if isinstance(ch.get("title"), str) and PLATFORM_RULES.get(p, PLATFORM_RULES["tiktok"]).title_max:
            post.title = " ".join(ch["title"].split())[:100]
        if isinstance(ch.get("hashtags"), list):
            post.hashtags = _uniq([t for t in (clean_tag(str(x)) for x in ch["hashtags"]) if t])[:30]
    kit.generated_by = "edited"
    write_json(kit_path(ws, clip_id), kit)
    return kit


def write_post_kits(
    ws: SourceWorkspace,
    settings: Settings,
    clips: list[ClipRecord],
    transcript: Transcript,
    *,
    llm: LLMClient | None,
    use_llm: bool,
) -> tuple[list[PostKit], bool]:
    """Post text for every rendered clip. One failure doesn't stop the others."""
    kits, all_cached = [], True
    for rec in clips:
        try:
            kit, cached = generate_post_kit(ws, settings, rec, transcript, llm=llm, use_llm=use_llm)
        except Exception as e:  # post text is a convenience; a failure must not fail the job
            log.error("post text for %s failed: %s", rec.id, e)
            all_cached = False
            continue
        kits.append(kit)
        all_cached = all_cached and cached
    return kits, all_cached
