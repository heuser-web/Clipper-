"""HIGHLIGHT DETECTION.

1. Segment the word transcript into sentences.
2. Slide overlapping windows over the sentences; ask the LLM (rubric in /prompts) for
   candidate clips as sentence ranges, in parallel, with responses cached on disk.
3. Validate each candidate: ids inside the window, length within bounds (with gentle
   repair by trimming/extending whole sentences), boundaries snapped to word edges.
4. Fuse the LLM score with per-second signals, de-duplicate overlaps, keep the top N.

`--scorer heuristic` runs the same pipeline with a signals-only scorer (no API key needed).
"""

from __future__ import annotations

import hashlib
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from typing import Literal

from pydantic import ValidationError

from .. import niches
from ..campaigns import brief_for_source, length_bounds
from ..config import Settings
from ..errors import LLMError
from ..llm import LLMClient
from ..llm.prompts import load_prompt
from ..models import Candidate, HighlightResult, ScoreBreakdown, Sentence, Signals, Transcript, Word
from ..rights import require_rights
from ..workspace import SourceWorkspace, read_json, read_model, write_json
from .scoring import (
    CONNECTOR_PENALTY,
    failed_gates,
    fuse,
    llm_component,
    overlap_fraction,
    rubric_quality,
    span_signal_score,
    starts_with_connector,
)
from .sentences import build_sentences, build_windows, fmt_ts

log = logging.getLogger(__name__)

LEAD_IN_S = 0.12  # start this much before the first word (never before the previous word ends)
TAIL_S = 0.35  # let the last word ring out a little
MAX_HOOK_VARIANTS = 3
NO_CAMPAIGN = "None. Pick the moments with the widest appeal."


@dataclass(frozen=True)
class HighlightOptions:
    min_s: float = 20.0
    max_s: float = 60.0
    count: int = 10
    window_s: float = 300.0
    overlap_s: float = 60.0
    per_window: int = 4
    llm_weight: float = 0.8
    dedupe_overlap: float = 0.5
    scorer: Literal["llm", "local", "heuristic"] = "llm"  # local = LLM on this Mac via Ollama
    niche: str = "auto"  # a niches.NICHES id, or "auto" to detect it from the title and transcript
    min_score: float = 0.0  # soft quality floor (0-100): weaker clips are dropped...
    keep_min: int = 3  # ...but never below this many, so a quiet source still yields something

    @property
    def uses_llm(self) -> bool:
        return self.scorer != "heuristic"

    @classmethod
    def from_settings(cls, s: Settings, **overrides) -> HighlightOptions:
        base = cls(
            min_s=s.clip_min_s,
            max_s=s.clip_max_s,
            count=s.clip_count,
            window_s=s.window_s,
            overlap_s=s.window_overlap_s,
            per_window=s.candidates_per_window,
            llm_weight=s.llm_weight,
            dedupe_overlap=s.dedupe_overlap,
            min_score=s.clip_min_score,
        )
        clean = {k: v for k, v in overrides.items() if v is not None}
        return cls(**{**asdict(base), **clean})

    def validate(self) -> None:
        if not (0 < self.min_s < self.max_s):
            raise ValueError(f"clip length bounds invalid: min={self.min_s} max={self.max_s}")
        if self.window_s < self.max_s * 1.5:
            raise ValueError(
                "window_s should be at least 1.5x max clip length so whole clips fit in a window"
            )
        if not (0 <= self.overlap_s < self.window_s):
            raise ValueError("overlap_s must be in [0, window_s)")


# --------------------------------------------------------------------------- prompt


def prompt_fingerprint(settings: Settings, name: str) -> str:
    h = hashlib.sha256()
    for part in ("system", "user"):
        h.update((settings.prompts_dir / f"{name}.{part}.md").read_bytes())
    return h.hexdigest()[:16]


def render_window(sentences: list[Sentence], a: int, b: int) -> str:
    return "\n".join(
        f"[{s.idx}] {fmt_ts(s.start)}–{fmt_ts(s.end)} ({s.end - s.start:.1f}s) {s.text}"
        for s in sentences[a:b]
    )


# --------------------------------------------------------------------------- validation


def _as_int(v: object) -> int | None:
    try:
        return int(v)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        try:
            return int(float(v))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None


def _ids_from_times(raw: dict, sentences: list[Sentence], a: int, b: int) -> tuple[int | None, int | None]:
    """Fallback when a model returns times but no sentence ids: snap to enclosing sentence edges."""
    try:
        st, en = float(raw["start"]), float(raw["end"])
    except (KeyError, TypeError, ValueError):
        return None, None
    s_id = next((s.idx for s in sentences[a:b] if s.end > st + 0.05), None)
    e_id = next((s.idx for s in reversed(sentences[a:b]) if s.start < en - 0.05), None)
    return s_id, e_id


def snap_bounds(
    sentences: list[Sentence], words: list[Word], s: int, e: int, duration: float
) -> tuple[float, float]:
    first, last = sentences[s], sentences[e]
    prev_end = words[first.w0 - 1].end if first.w0 > 0 else 0.0
    next_start = words[last.w1].start if last.w1 < len(words) else duration
    start = max(prev_end + 0.02, first.start - LEAD_IN_S, 0.0)
    start = min(start, first.start)
    end = min(next_start - 0.02, last.end + TAIL_S, duration if duration > 0 else last.end + TAIL_S)
    end = max(end, last.end)
    return round(start, 3), round(end, 3)


def materialize(
    raw: dict,
    *,
    sentences: list[Sentence],
    words: list[Word],
    window: tuple[int, int],
    window_idx: int | None,
    opts: HighlightOptions,
    duration: float,
    scorer: Literal["llm", "heuristic"],
) -> tuple[Candidate | None, str | None]:
    """Turn one raw model candidate into a validated Candidate, or (None, reason)."""
    a, b = window
    s_id, e_id = _as_int(raw.get("start_sentence")), _as_int(raw.get("end_sentence"))
    if s_id is None or e_id is None:
        s_id, e_id = _ids_from_times(raw, sentences, a, b)
        if s_id is None or e_id is None:
            return None, "missing sentence ids and usable times"
    if not (a <= s_id < b and a <= e_id < b):
        return None, f"sentence ids {s_id}..{e_id} outside window {a}..{b - 1}"
    if e_id < s_id:
        return None, "end_sentence before start_sentence"

    adjustments: list[str] = []

    def dur(x: int, y: int) -> float:
        return sentences[y].end - sentences[x].start

    while dur(s_id, e_id) > opts.max_s and e_id > s_id:
        e_id -= 1
        if "trimmed_end" not in adjustments:
            adjustments.append("trimmed_end")
    while dur(s_id, e_id) < opts.min_s and e_id + 1 < len(sentences) and dur(s_id, e_id + 1) <= opts.max_s:
        e_id += 1
        if "extended_end" not in adjustments:
            adjustments.append("extended_end")
    d = dur(s_id, e_id)
    if d > opts.max_s:
        return None, f"too long ({d:.1f}s) even as a single sentence"
    if d < opts.min_s:
        return None, f"too short ({d:.1f}s) and can't extend within {opts.max_s:.0f}s"

    start, end = snap_bounds(sentences, words, s_id, e_id, duration)
    try:
        breakdown = ScoreBreakdown.model_validate(raw.get("score_breakdown") or {})
    except ValidationError:
        breakdown = ScoreBreakdown()
    try:
        overall = max(0.0, min(10.0, float(raw.get("overall_score", 0))))
    except (TypeError, ValueError):
        overall = 0.0
    first_text = sentences[s_id].text
    hook = str(raw.get("hook_line") or "").strip() or first_text
    title = str(raw.get("title") or "").strip() or hook
    variants = _hook_variants(raw.get("hook_variants"), hook)
    keywords = [
        " ".join(str(k).split())[:60] for k in (raw.get("keywords") or []) if isinstance(k, str) and k.strip()
    ][:5]
    return (
        Candidate(
            id=f"c{int(start * 10)}_{int(end * 10)}",
            start=start,
            end=end,
            start_sentence=s_id,
            end_sentence=e_id,
            hook_line=hook[:120],
            hook_variants=variants,
            keywords=keywords,
            title=title[:100],
            score_breakdown=breakdown,
            overall_score=round(overall, 2),
            reason=str(raw.get("reason") or "")[:500],
            scorer=scorer,
            window=window_idx,
            adjustments=adjustments,
        ),
        None,
    )


def _hook_variants(raw: object, hook: str) -> list[str]:
    """Clean alternative hooks: strings, trimmed, distinct from the main hook and each other."""
    if not isinstance(raw, list):
        return []
    seen = {hook.strip().lower()}
    out: list[str] = []
    for v in raw:
        if not isinstance(v, str):
            continue
        t = " ".join(v.split())[:120]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:MAX_HOOK_VARIANTS]


# --------------------------------------------------------------------------- ranking


def rank_candidates(
    cands: list[Candidate],
    signals: Signals | None,
    opts: HighlightOptions,
    sentences: list[Sentence],
    weights: dict[str, float] | None = None,
) -> tuple[list[Candidate], list[dict]]:
    """Score, gate, de-duplicate and keep the best `opts.count`.

    Quality comes first: a clip that fails a hard gate (no payoff, needs context, no hook) is
    dropped however loud it is, and clips under `opts.min_score` are dropped once at least
    `opts.keep_min` better ones are kept. Fewer, better clips is the point."""
    rejected: list[dict] = []
    gated: list[Candidate] = []
    for c in cands:
        sscore, _detail = span_signal_score(signals, c.start, c.end)
        penalty = 0.0
        if starts_with_connector(sentences[c.start_sentence].text):
            penalty = CONNECTOR_PENALTY
            if "starts_with_connector" not in c.adjustments:
                c.adjustments.append("starts_with_connector")
        c.signal_score = sscore
        c.quality = rubric_quality(c.score_breakdown, weights)
        c.final_score = fuse(
            llm_component(c.overall_score, c.quality), sscore, opts.llm_weight, penalty=penalty
        )
        fails = failed_gates(c.score_breakdown) if c.scorer == "llm" else []
        if fails:
            rejected.append(
                {
                    "id": c.id, "start": c.start, "end": c.end, "final_score": c.final_score,
                    "reason": "quality gate: " + ", ".join(
                        f"{k.replace('_', ' ')} {getattr(c.score_breakdown, k):g}/10" for k in fails
                    ),
                }
            )  # fmt: skip
            continue
        gated.append(c)

    ordered = sorted(gated, key=lambda c: (-c.final_score, c.start))
    kept: list[Candidate] = []
    for c in ordered:
        dup = next(
            (k for k in kept if overlap_fraction((c.start, c.end), (k.start, k.end)) > opts.dedupe_overlap),
            None,
        )
        reason = None
        if dup:
            reason = f"overlaps {dup.id}"
        elif len(kept) >= opts.count:
            reason = "below top-N"
        elif opts.min_score and c.final_score < opts.min_score and len(kept) >= opts.keep_min:
            reason = f"below the quality floor ({c.final_score:.0f} < {opts.min_score:.0f})"
        if reason:
            rejected.append(
                {"id": c.id, "start": c.start, "end": c.end, "reason": reason, "final_score": c.final_score}
            )
            continue
        kept.append(c)
    return kept, rejected


def learned_weights(settings: Settings) -> dict[str, float] | None:
    """Rubric weights the coach learned from your posts' views (data/coach/weights.json), if any."""
    data = read_json(settings.data_dir / "coach" / "weights.json")
    if isinstance(data, dict) and isinstance(data.get("weights"), dict) and data.get("active"):
        w = {k: float(v) for k, v in data["weights"].items() if isinstance(v, int | float) and v >= 0}
        return w or None
    return None


def resolve_niche(ws: SourceWorkspace, opts: HighlightOptions, title: str, transcript: Transcript) -> str:
    """The source's niche: the one chosen for the job, else detected; saved to niche.json."""
    path = ws.niche_json
    prev = read_json(path)
    if opts.niche and opts.niche != "auto" and opts.niche in niches.NICHES:
        chosen, scores, how = opts.niche, {}, "chosen"
    elif isinstance(prev, dict) and prev.get("niche") in niches.NICHES:
        return prev["niche"]
    else:
        chosen, scores = niches.detect_niche(title, transcript.text)
        how = "detected"
    if not (isinstance(prev, dict) and prev.get("niche") == chosen and prev.get("how") == how):
        write_json(path, {"niche": chosen, "how": how, "scores": scores})
    return chosen


# --------------------------------------------------------------------------- scorers


def _llm_candidates(
    *,
    llm: LLMClient,
    settings: Settings,
    sentences: list[Sentence],
    windows: list[tuple[int, int]],
    opts: HighlightOptions,
    title: str,
    creator: str,
    campaign_brief: str = NO_CAMPAIGN,
    niche_playbook: str = "",
) -> tuple[list[tuple[int, dict]], list[dict]]:
    def run(i: int) -> tuple[int, list[dict], str | None]:
        a, b = windows[i]
        system, user = load_prompt(
            settings.prompts_dir,
            "highlight_detection",
            min_s=int(opts.min_s),
            max_s=int(opts.max_s),
            max_candidates=opts.per_window,
            title=title or "Untitled",
            creator=creator or "unknown creator",
            window_number=i + 1,
            window_count=len(windows),
            window_start=fmt_ts(sentences[a].start),
            window_end=fmt_ts(sentences[b - 1].end),
            campaign_brief=campaign_brief,
            niche_playbook=niche_playbook or niches.prompt_text(niches.get_niche(None)),
            transcript=render_window(sentences, a, b),
        )
        try:
            resp = llm.complete_json(system, user)
        except LLMError as e:
            return i, [], str(e)
        items = resp.data.get("candidates", [])
        if not isinstance(items, list):
            return i, [], "reply has no candidates list"
        return i, [x for x in items if isinstance(x, dict)], None

    raw: list[tuple[int, dict]] = []
    errors: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, settings.llm_concurrency)) as pool:
        for i, items, err in pool.map(run, range(len(windows))):
            if err:
                log.warning("window %d failed: %s", i + 1, err)
                errors.append({"window": i, "reason": f"llm error: {err}"})
            raw.extend((i, x) for x in items)
    if windows and len(errors) == len(windows):
        raise LLMError(f"every window failed; first error: {errors[0]['reason']}")
    return raw, errors


def _heuristic_candidates(
    sentences: list[Sentence], signals: Signals | None, opts: HighlightOptions
) -> list[tuple[int, dict]]:
    """Offline fallback: every sentence start becomes a ~target-length candidate scored on signals + hook cues."""
    target = opts.min_s + (opts.max_s - opts.min_s) * 0.4
    out: list[tuple[int, dict]] = []
    n = len(sentences)
    for s in range(n):
        first = sentences[s]
        if starts_with_connector(first.text):
            continue
        e = s
        while e + 1 < n and sentences[e + 1].end - first.start <= target:
            e += 1
        while (
            sentences[e].end - first.start < opts.min_s
            and e + 1 < n
            and sentences[e + 1].end - first.start <= opts.max_s
        ):
            e += 1
        sscore, _ = span_signal_score(signals, first.start, sentences[e].end)
        hook = 0.3
        txt = first.text
        if txt.rstrip().endswith("?"):
            hook += 0.25
        if len(txt.split()) <= 14:
            hook += 0.15
        if any(ch.isdigit() for ch in txt):
            hook += 0.1
        if " you" in f" {txt.lower()}":
            hook += 0.1
        if sentences[e].text.rstrip().endswith(("!", "?")):
            hook += 0.05
        hook = min(1.0, hook)
        overall = round(10 * (0.5 * hook + 0.5 * sscore), 2)
        questions = [x.text for x in sentences[s : e + 1] if x.text.rstrip().endswith("?") and x.text != txt]
        alt = [" ".join(q.split()[:10]) for q in questions[:1]]
        out.append(
            (
                0,
                {
                    "start_sentence": s,
                    "end_sentence": e,
                    "hook_line": " ".join(txt.split()[:8]),
                    "hook_variants": alt,
                    "title": txt[:60],
                    "score_breakdown": {
                        "hook_strength": round(10 * hook, 1),
                        "standalone_clarity": 5,
                        "emotional_intensity": round(10 * sscore, 1),
                        "controversy_or_surprise": 5,
                        "payoff": 5,
                        "shareability": round(10 * (hook + sscore) / 2, 1),
                        "rewatch_value": 5,
                    },
                    "overall_score": overall,
                    "reason": "heuristic: hook cues + audio energy/pace (no LLM)",
                },
            )
        )
    return out


# --------------------------------------------------------------------------- stage


def detect_highlights(
    ws: SourceWorkspace,
    settings: Settings,
    transcript: Transcript,
    signals: Signals | None,
    *,
    opts: HighlightOptions,
    llm: LLMClient | None = None,
    force: bool = False,
) -> tuple[HighlightResult, bool]:
    src = ws.load_source()
    require_rights(src)
    brief = brief_for_source(settings, ws, src)
    lo, hi = length_bounds(brief, opts.min_s, opts.max_s)
    if (lo, hi) != (opts.min_s, opts.max_s):
        log.info(
            "campaign length rules: clips %.0f-%.0fs (job asked %.0f-%.0fs)", lo, hi, opts.min_s, opts.max_s
        )
        opts = replace(opts, min_s=lo, max_s=hi, window_s=max(opts.window_s, hi * 1.6))
    opts.validate()
    niche_id = resolve_niche(ws, opts, src.title if src else "", transcript)
    weights = learned_weights(settings)
    llm_settings = settings.llm_settings_for(opts.scorer)
    model = llm_settings.llm_model if opts.uses_llm else None
    options_blob = {
        **asdict(opts),
        "niche": niche_id,
        "weights": weights,
        "model": model,
        "campaign": brief.fingerprint() if brief else None,
        "transcript": transcript.cache_key,
        # editing /prompts must invalidate the cached ranking (per-window LLM cache keys on full text)
        "prompt": prompt_fingerprint(settings, "highlight_detection") if opts.uses_llm else None,
    }

    if not force:
        prev = read_model(ws.highlights_json, HighlightResult)
        if prev is not None and prev.options == options_blob:
            log.info("highlights cache hit")
            return prev, True

    sentences = build_sentences(transcript.words)
    if not sentences:
        raise LLMError("transcript has no sentences to score")
    windows = build_windows(sentences, opts.window_s, opts.overlap_s)
    log.info("%d sentences in %d windows (scorer=%s)", len(sentences), len(windows), opts.scorer)

    errors: list[dict] = []
    if opts.uses_llm:
        if llm is None:
            llm = LLMClient(llm_settings, cache_dir=ws.llm_cache_dir)
        raw, errors = _llm_candidates(
            llm=llm,
            settings=llm_settings,
            sentences=sentences,
            windows=windows,
            opts=opts,
            title=src.title if src else "",
            creator=src.creator_name if src else "",
            campaign_brief=brief.prompt_text() if brief else NO_CAMPAIGN,
            niche_playbook=niches.prompt_text(niches.get_niche(niche_id)),
        )
    else:
        raw = _heuristic_candidates(sentences, signals, opts)
        windows = [(0, len(sentences))]

    cands: list[Candidate] = []
    rejected: list[dict] = list(errors)
    for widx, r in raw:
        c, why = materialize(
            r,
            sentences=sentences,
            words=transcript.words,
            window=windows[widx] if widx < len(windows) else (0, len(sentences)),
            window_idx=widx,
            opts=opts,
            duration=transcript.duration_s,
            scorer="heuristic" if opts.scorer == "heuristic" else "llm",
        )
        if c is None:
            rejected.append(
                {
                    "window": widx,
                    "raw": {k: r.get(k) for k in ("start_sentence", "end_sentence", "title")},
                    "reason": why,
                }
            )
            continue
        cands.append(c)

    # identical spans proposed by two overlapping windows: keep the better-scored one
    by_id: dict[str, Candidate] = {}
    for c in cands:
        if c.id not in by_id or c.overall_score > by_id[c.id].overall_score:
            by_id[c.id] = c
    selected, rank_rejects = rank_candidates(list(by_id.values()), signals, opts, sentences, weights)
    rejected.extend(rank_rejects)

    result = HighlightResult(
        source_id=ws.id,
        scorer="heuristic" if opts.scorer == "heuristic" else "llm",
        model=model,
        options=options_blob,
        selected=selected,
        rejected=rejected,
        all_candidates=len(cands),
    )
    write_json(ws.highlights_json, result)
    log.info("selected %d of %d valid candidates (%d rejected)", len(selected), len(cands), len(rejected))
    return result, False
