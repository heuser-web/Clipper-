"""EDIT / RENDER: 1080x1920 @ 30 fps, H.264/AAC MP4 + .srt + cover.jpg + clip.json (pending_review).

One ffmpeg pass per clip does all of it:
- silence/filler cuts (edit.cuts), as trim+concat segments; captions are re-timed to match
- layout: `face` (crop follows the speaker), `center`, `letterbox` (whole frame over a
  blurred copy, for screen shares and wide shots) or `stacked` (clip on top, looping
  gameplay underneath). `auto` picks face when faces are found, letterbox for landscape
  video without faces, centre otherwise.
- loudness normalisation to the platforms' ~-14 LUFS
- burned-in word-by-word captions + hook overlay (libass)

Hook variants: the same edit with a different hook line, written to clips/{id}/variants/,
for posting different versions on different platforms or accounts.
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field, fields, replace
from typing import Literal

import numpy as np

from ..captions import build_ass, build_srt, clip_words, get_preset, group_pages
from ..captions.grouping import CapWord, Page
from ..captions.presets import CaptionPreset
from ..config import Settings
from ..edit.cuts import TimeMap, plan_cuts
from ..edit.reframe import FaceModelMissing, crop_keyframes, crop_x_expr, detect_faces, plan_face_path
from ..edits import ClipEdits, apply_to_candidate, apply_to_words, load_edits
from ..errors import ClipForgeError, FFmpegError
from ..media import ffmpeg
from ..models import (
    Candidate,
    ClipFiles,
    ClipRecord,
    Credit,
    HighlightResult,
    Signals,
    SourceRecord,
    Transcript,
)
from ..rights import require_rights
from ..workspace import SourceWorkspace, read_json, write_json

log = logging.getLogger(__name__)

OUT_W, OUT_H, OUT_FPS = 1080, 1920, 30
HALF_H = OUT_H // 2
Layout = Literal["auto", "center", "face", "letterbox", "stacked"]
LAYOUTS: tuple[str, ...] = ("auto", "center", "face", "letterbox", "stacked")
RENDER_VERSION = 3


@dataclass(frozen=True)
class RenderOptions:
    preset: str = "bold-pop"
    layout: Layout = "auto"
    hook_overlay: bool = True
    hook_s: float = 3.0
    tighten: bool = True  # cut long pauses and filler words
    loudness: bool = True  # normalise to settings.loudness_lufs
    gameplay_id: str | None = None  # stacked layout: a specific gameplay item (None = stable pick)
    zoom: float | None = None  # punch-in strength (1.0 = off, None = the source's niche default)

    @classmethod
    def from_settings(cls, s: Settings, **overrides) -> RenderOptions:
        base = cls(
            preset=s.caption_preset,
            layout=s.render_layout,
            hook_overlay=s.hook_overlay,
            hook_s=s.hook_overlay_s,
            tighten=s.tighten_cuts,
            loudness=s.loudness_normalize,
            zoom=None if s.punch_zooms else 1.0,
        )
        clean = {k: v for k, v in overrides.items() if v is not None}
        return cls(**{**asdict(base), **clean})

    @classmethod
    def from_dict(cls, d: dict | None, fallback: RenderOptions) -> RenderOptions:
        """Options a clip was last rendered with (clip.json fingerprint), on top of a fallback."""
        names = {f.name for f in fields(cls)}
        known = {k: v for k, v in (d or {}).items() if k in names}
        return replace(fallback, **known)


# --------------------------------------------------------------------------- filtergraph


def center_crop_filter(out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    """Scale so the frame covers out_w x out_h, then crop the centre."""
    return (
        f"scale=w={out_w}:h={out_h}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={out_w}:{out_h},setsar=1"
    )


def face_crop_filter(scaled_w: int, x_expr: str, out_w: int = OUT_W, out_h: int = OUT_H) -> str:
    """Scale to the output height, then crop a window whose x follows the face (per-frame expression)."""
    return (
        f"scale=w={scaled_w}:h={out_h}:flags=lanczos,"
        f"crop=w={out_w}:h={out_h}:x={ffmpeg.filter_value(x_expr)}:y=0,setsar=1"
    )


def letterbox_filter(src: str, out: str) -> str:
    """Whole frame, centred, over a blurred and darkened fill of itself."""
    return (
        f"{src}split=2[lb_bg0][lb_fg0];"
        f"[lb_bg0]scale=w={OUT_W}:h={OUT_H}:force_original_aspect_ratio=increase,crop={OUT_W}:{OUT_H},"
        f"gblur=sigma=40,lutyuv=y=val*0.8[lb_bg1];"
        f"[lb_fg0]scale=w={OUT_W}:h=-2:flags=lanczos[lb_fg1];"
        f"[lb_bg1][lb_fg1]overlay=x=(W-w)/2:y=(H-h)/2,setsar=1{out}"
    )


def cut_chains(segments: list[tuple[float, float]]) -> str:
    """Split the input, trim each kept span, concat. Outputs [vc][ac]. Tiny audio fades avoid clicks."""
    n = len(segments)
    vs = "".join(f"[sv{i}]" for i in range(n))
    as_ = "".join(f"[sa{i}]" for i in range(n))
    parts = [
        f"[0:v:0]setpts=PTS-STARTPTS,split={n}{vs}",
        f"[0:a:0]asetpts=PTS-STARTPTS,asplit={n}{as_}",
    ]
    for i, (a, b) in enumerate(segments):
        d = b - a
        fade = min(0.012, d / 4)
        parts.append(f"[sv{i}]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(
            f"[sa{i}]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={max(0.0, d - fade):.3f}:d={fade:.3f}[a{i}]"
        )
    parts.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[vc][ac]")
    return ";".join(parts)


def build_filtergraph(
    ass_name: str,
    fonts_dir: str,
    *,
    crop: str | None = None,
    layout: str = "center",
    segments: list[tuple[float, float]] | None = None,
    face: tuple[int, str] | None = None,  # (scaled width, crop x expression) for the main picture
    loudness_lufs: float | None = None,
    zooms: list[tuple[float, float]] | None = None,  # punch-in spans (face/center layouts)
    zoom: float = 1.0,
) -> str:
    """The whole edit as one -filter_complex. Input 0 = source clip span, input 1 = gameplay (stacked)."""
    subs = f"ass=filename={ffmpeg.filter_value(ass_name)}:fontsdir={ffmpeg.filter_value(fonts_dir)}"
    finish = f"fps={OUT_FPS},format=yuv420p,{subs}[v]"
    pre: list[str] = []
    if segments:
        pre.append(cut_chains(segments))
        vin, ain, vset, aset = "[vc]", "[ac]", "", ""
    else:
        vin, ain, vset, aset = "[0:v:0]", "[0:a:0]", "setpts=PTS-STARTPTS,", "asetpts=PTS-STARTPTS,"

    punch = bool(zooms) and zoom > 1.001 and layout in ("face", "center")
    if punch:
        main = f"{vin}{vset}{face_crop_filter(face[0], face[1]) if layout == 'face' and face else center_crop_filter()}"
        video = zoom_chain(f"{main}[zm_in];[zm_in]", "[zm_out]", zooms or [], zoom) + f";[zm_out]{finish}"
    elif layout == "face" and face:
        video = f"{vin}{vset}{face_crop_filter(face[0], face[1])},{finish}"
    elif layout == "letterbox":
        video = letterbox_filter(f"{vin}{vset}", "[lb]") + f";[lb]{finish}"
    elif layout == "stacked":
        top = face_crop_filter(face[0], face[1], OUT_W, HALF_H) if face else center_crop_filter(OUT_W, HALF_H)
        video = (
            f"{vin}{vset}{top},fps={OUT_FPS},format=yuv420p[top];"
            f"[1:v:0]setpts=PTS-STARTPTS,{center_crop_filter(OUT_W, HALF_H)},fps={OUT_FPS},format=yuv420p[gp];"
            f"[top][gp]vstack=inputs=2:shortest=1,{finish}"
        )
    else:
        video = f"{vin}{vset}{crop or center_crop_filter()},{finish}"

    norm = f"loudnorm=I={loudness_lufs:g}:TP=-1.5:LRA=11," if loudness_lufs is not None else ""
    audio = f"{ain}{aset}{norm}aresample=48000[a]"
    return ";".join([*pre, video, audio])


ZOOM_MIN_RUN_S = 2.5  # hold each framing at least this long (faster reads as jittery)
ZOOM_MAX_RUN_S = 7.0  # change framing at least this often: a static shot loses viewers
ZOOM_MIN_SPAN_S = 1.2


def plan_zooms(words: list[CapWord], duration: float, strength: float) -> list[tuple[float, float]]:
    """Output-time spans to show the tighter frame: alternate at sentence breaks, punch in on the payoff.

    The first sentence (the hook) stays wide so the hook overlay and the face both read. Framing
    changes only between words, never mid-word. Returns [] when zooms are off or the clip is tiny."""
    if strength <= 1.001 or duration < 6 or not words:
        return []
    # breaks: after sentence-ending words, and at pauses of 0.5 s or more
    breaks: list[float] = []
    for a, b in zip(words, words[1:], strict=False):
        if a.text.rstrip().endswith((".", "!", "?", "…")) or b.start - a.end >= 0.5:
            breaks.append(round((a.end + b.start) / 2, 3))
    # long stretches without a break: split at the widest gap between words
    edges = [0.0, *breaks, duration]
    extra: list[float] = []
    for lo, hi in zip(edges, edges[1:], strict=False):
        if hi - lo > ZOOM_MAX_RUN_S:
            inner = [(b.start - a.end, (a.end + b.start) / 2) for a, b in zip(words, words[1:], strict=False)
                     if lo + ZOOM_MIN_RUN_S < (a.end + b.start) / 2 < hi - ZOOM_MIN_RUN_S]  # fmt: skip
            if inner:
                extra.append(round(max(inner)[1], 3))
    cuts = sorted({*breaks, *extra})

    spans: list[tuple[float, float]] = []
    zoomed, since = False, 0.0
    for t in cuts:
        if t - since < ZOOM_MIN_RUN_S:
            continue
        if zoomed:
            spans.append((since, t))
        zoomed, since = not zoomed, t
    if zoomed:
        spans.append((since, duration))
    # punch in on the payoff: the last sentence, if it's not already tight
    last = max((t for t in cuts if t < duration - ZOOM_MIN_SPAN_S), default=None)
    if (
        last is not None
        and duration - last <= 10
        and not any(a <= last + 0.05 and b >= duration - 0.05 for a, b in spans)
    ):
        spans = [(a, b) for a, b in spans if b <= last] + [(last, duration)]
    merged: list[tuple[float, float]] = []
    for a, b in spans:
        if merged and a - merged[-1][1] < 0.05:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    return [(round(a, 3), round(b, 3)) for a, b in merged if b - a >= ZOOM_MIN_SPAN_S]


def zoom_chain(src: str, out: str, spans: list[tuple[float, float]], strength: float) -> str:
    """Overlay a tighter crop of the frame during `spans` (output time). Aimed a little above
    centre, where faces sit in a vertical crop."""
    zw, zh = _even(OUT_W * strength), _even(OUT_H * strength)
    when = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in spans)
    return (
        f"{src}split=2[zm_a][zm_b];"
        f"[zm_b]scale=w={zw}:h={zh}:flags=lanczos,crop={OUT_W}:{OUT_H}:{(zw - OUT_W) // 2}:{int((zh - OUT_H) * 0.35)}[zm_z];"
        f"[zm_a][zm_z]overlay=x=0:y=0:enable={ffmpeg.filter_value(when)}{out}"
    )


def cover_time(signals: Signals | None, c: Candidate) -> float:
    """Clip-relative time for the cover frame: loudest second in the first 60% (a reaction, a punchline)."""
    if signals and signals.energy_z:
        i0 = int(c.start)
        i1 = max(i0 + 1, int(c.start + 0.6 * c.duration))
        seg = np.asarray(signals.energy_z[i0:i1], dtype=float)
        if seg.size:
            t = i0 + int(np.argmax(seg)) + 0.5 - c.start
            return float(min(max(0.5, t), max(0.5, c.duration - 0.5)))
    return min(1.0, c.duration / 2)


# --------------------------------------------------------------------------- planning


@dataclass
class RenderPlan:
    c: Candidate
    opts: RenderOptions
    tm: TimeMap
    layout: str  # resolved: center | face | letterbox | stacked
    face: tuple[int, str] | None  # (scaled width, crop x expression)
    gameplay: object | None  # gameplay.GameplayItem
    gameplay_offset: float
    words: list[CapWord]
    pages: list[Page]
    preset: CaptionPreset
    notes: list[str] = field(default_factory=list)
    zoom: float = 1.0
    zooms: list[tuple[float, float]] = field(default_factory=list)

    def fingerprint(self, encoder: str, edits: ClipEdits) -> dict:
        return {
            "start": self.c.start,
            "end": self.c.end,
            "hook": self.c.hook_line if self.opts.hook_overlay else None,
            "opts": asdict(self.opts),
            "encoder": encoder,
            "words": {str(k): v for k, v in sorted(edits.words.items())},
            "layout": self.layout,
            "segments": [list(s) for s in self.tm.segments],
            "face": self.face[1] if self.face else None,
            "gameplay": getattr(self.gameplay, "id", None),
            "zooms": [list(z) for z in self.zooms],
            "v": RENDER_VERSION,
        }


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def _face_samples(ws: SourceWorkspace, settings: Settings, c: Candidate, notes: list[str]) -> list | None:
    """Faces along the clip, cached in faces.json (raw detections, so smoothing can change freely).

    None means tracking isn't available (no model, detection error); [] or sparse = no faces."""
    from .signals import ensure_proxy

    cache = ws.clip_dir(c.id) / "faces.json"
    key = {
        "start": c.start,
        "end": c.end,
        "model": settings.face_model_path.name,
        "fps": settings.face_sample_fps,
    }
    data = read_json(cache)
    if isinstance(data, dict) and data.get("key") == key:
        samples = [(t, [tuple(b) for b in boxes]) for t, boxes in data["samples"]]
    else:
        try:
            proxy = ensure_proxy(ws, settings)
            samples = detect_faces(
                proxy, c.start, c.end, settings.face_model_path, sample_fps=settings.face_sample_fps
            )
        except FaceModelMissing:
            notes.append("face tracking off: model not installed (run `make face-model`)")
            return None
        except Exception as e:  # tracking is an improvement, never a reason to fail the clip
            log.warning("face detection failed for %s: %s", c.id, e)
            notes.append(f"face tracking failed: {e}")
            return None
        write_json(cache, {"key": key, "samples": samples})
    return samples


def plan_render(
    ws: SourceWorkspace,
    settings: Settings,
    src: SourceRecord,
    transcript: Transcript,
    c: Candidate,
    opts: RenderOptions,
    edits: ClipEdits,
) -> RenderPlan:
    notes: list[str] = []
    tm = TimeMap.identity(round(c.duration, 3))
    if opts.tighten:
        from ..campaigns import brief_for_source

        brief = brief_for_source(settings, ws, src)
        floor = (brief.min_length_s or 0.0) if brief else 0.0
        # never cut a clip below the campaign's minimum length: loosen the cuts, then give up on them
        for pause, fillers in (
            (settings.max_pause_s, settings.remove_fillers),
            (settings.max_pause_s * 2, False),
        ):
            plan = plan_cuts(
                transcript.words, c.start, c.end,
                max_pause_s=pause, keep_pause_s=settings.keep_pause_s, remove_fillers=fillers,
            )  # fmt: skip
            if plan.duration >= floor + 0.3:
                tm = plan
                break
        else:
            notes.append(f"kept pauses: cutting them would drop below the campaign's {floor:g}s minimum")
    if not tm.is_identity:
        notes.append(f"tightened: removed {tm.removed_s:.1f}s of pauses/fillers")

    landscape = src.width > 0 and src.height > 0 and src.width / src.height > OUT_W / OUT_H + 0.02
    want = opts.layout
    layout = "center"
    face: tuple[int, str] | None = None
    gameplay, gp_offset = None, 0.0

    if want in ("auto", "face", "stacked") and landscape:
        area_h = HALF_H if want == "stacked" else OUT_H
        scaled_w = _even(src.width * area_h / src.height)
        crop_frac = OUT_W / scaled_w
        samples = _face_samples(ws, settings, c, notes)
        path = plan_face_path(samples, crop_frac=crop_frac) if samples is not None else None
        if path is not None:
            keys = crop_keyframes(path, tm, scaled_w=scaled_w, out_w=OUT_W)
            face = (scaled_w, crop_x_expr(keys))
            notes.append(f"face tracked ({path.coverage:.0%} of frames, up to {path.faces_max} faces)")
        elif samples is not None:
            notes.append("no steady face found")
        if want == "auto":
            layout = "face" if face else ("letterbox" if samples is not None else "center")
        elif want == "face":
            layout = "face" if face else "center"
    elif want in ("letterbox", "center"):
        layout = want
    if want == "stacked":
        from ..gameplay import loop_offset, pick_gameplay

        layout = "stacked"
        gameplay = pick_gameplay(settings, c.id, opts.gameplay_id)
        gp_offset = loop_offset(gameplay, tm.duration, c.id)

    preset = get_preset(opts.preset)
    if layout == "stacked":  # captions sit on the seam between clip and gameplay
        preset = replace(preset, margin_v=HALF_H - preset.size // 2)
    mapper = None if tm.is_identity else tm.source_mapper(c.start)
    words = clip_words(apply_to_words(transcript.words, edits), c.start, c.end, time_map=mapper)
    pages = group_pages(words, max_words=preset.max_words, max_chars=preset.max_chars)

    zoom = opts.zoom
    if zoom is None:
        from ..niches import get_niche

        zoom = get_niche(ws.niche()).zoom
    zooms = plan_zooms(words, tm.duration, zoom) if layout in ("face", "center") else []
    if zooms:
        notes.append(f"{len(zooms)} punch-in zoom{'s' if len(zooms) > 1 else ''} ({zoom:.2f}x)")
    return RenderPlan(
        c, opts, tm, layout, face, gameplay, gp_offset, words, pages, preset, notes, zoom=zoom, zooms=zooms
    )


# --------------------------------------------------------------------------- encode


def _encode(
    plan: RenderPlan,
    ws: SourceWorkspace,
    settings: Settings,
    out_dir,
    *,
    encoder: str,
    hook_text: str | None,
    stem: str,
) -> None:
    """Write {stem}.ass and encode {stem}.mp4 in out_dir."""
    from ..gameplay import item_path

    ass, mp4, tmp = (out_dir / f"{stem}{ext}" for ext in (".ass", ".mp4", ".tmp.mp4"))
    dur = plan.tm.duration
    ass.write_text(
        build_ass(plan.pages, plan.preset, duration=dur, hook_text=hook_text, hook_s=plan.opts.hook_s),
        encoding="utf-8",
    )
    graph = build_filtergraph(
        ass.name,
        str(settings.fonts_dir),
        layout=plan.layout,
        segments=None if plan.tm.is_identity else list(plan.tm.segments),
        face=plan.face,
        loudness_lufs=settings.loudness_lufs if plan.opts.loudness else None,
        zooms=plan.zooms,
        zoom=plan.zoom,
    )
    inputs = ["-ss", f"{plan.c.start:.3f}", "-t", f"{plan.c.duration:.3f}", "-i", str(ws.media_path())]
    if plan.layout == "stacked":
        inputs += [
            "-stream_loop",
            "-1",
            "-ss",
            f"{plan.gameplay_offset:.3f}",
            "-i",
            str(item_path(settings, plan.gameplay)),
        ]
    args = [
        *inputs,
        "-filter_complex", graph,
        "-map", "[v]", "-map", "[a]",
        *ffmpeg.video_encoder_args(encoder, settings),
        "-r", str(OUT_FPS), "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-ac", "2",
        "-t", f"{dur:.3f}",
        "-movflags", "+faststart", "-map_metadata", "-1",
        tmp.name,
    ]  # fmt: skip
    ffmpeg.run_ffmpeg(args, settings=settings, cwd=out_dir, what=f"render {plan.c.id}/{stem}")
    tmp.replace(mp4)


def render_clip(
    ws: SourceWorkspace,
    settings: Settings,
    src: SourceRecord,
    transcript: Transcript,
    signals: Signals | None,
    c: Candidate,
    rank: int,
    opts: RenderOptions,
    *,
    encoder: str,
    force: bool = False,
) -> tuple[ClipRecord, bool]:
    require_rights(src)
    edits = load_edits(ws, c.id)
    c = apply_to_candidate(c, edits)
    if edits.preset:
        opts = replace(opts, preset=edits.preset)
    if edits.layout:
        opts = replace(opts, layout=edits.layout)
    if edits.tighten is not None:
        opts = replace(opts, tighten=edits.tighten)
    cdir = ws.clip_dir(c.id)
    cdir.mkdir(parents=True, exist_ok=True)
    out_mp4, out_srt, out_cover = (cdir / n for n in ("clip.mp4", "clip.srt", "cover.jpg"))

    plan = plan_render(ws, settings, src, transcript, c, opts, edits)
    fingerprint = plan.fingerprint(encoder, edits)
    prev = read_json(cdir / "clip.json")
    if (
        not force
        and isinstance(prev, dict)
        and prev.get("render", {}).get("fingerprint") == fingerprint
        and out_mp4.exists()
    ):
        rec = ClipRecord.model_validate(prev)
        if rec.rank != rank:
            rec.rank = rank
            write_json(cdir / "clip.json", rec)
        return rec, True

    out_srt.write_text(build_srt(plan.words), encoding="utf-8")
    t0 = time.perf_counter()
    _encode(
        plan, ws, settings, cdir, encoder=encoder,
        hook_text=c.hook_line if opts.hook_overlay else None, stem="clip",
    )  # fmt: skip
    (cdir / "clip.ass").replace(cdir / "captions.ass")

    ct = plan.tm.nearest_out(cover_time(signals, c))
    ffmpeg.run_ffmpeg(
        ["-ss", f"{min(ct, max(0.0, plan.tm.duration - 0.1)):.3f}", "-i", out_mp4.name,
         "-frames:v", "1", "-q:v", "2", out_cover.name],
        settings=settings, cwd=cdir, what=f"cover {c.id}",
    )  # fmt: skip

    info = ffmpeg.probe(out_mp4, settings)
    if (info.width, info.height) != (OUT_W, OUT_H):
        raise ClipForgeError(f"rendered {c.id} at {info.width}x{info.height}, expected {OUT_W}x{OUT_H}")

    rec = ClipRecord(
        id=c.id,
        source_id=ws.id,
        rank=rank,
        candidate=c,
        files=ClipFiles(video="clip.mp4", srt="clip.srt", cover="cover.jpg", ass="captions.ass"),
        credit=Credit(
            creator_name=src.creator_name, original_url=src.original_url, rights_basis=src.rights.basis
        ),
        render={
            "fingerprint": fingerprint,
            "encoder": encoder,
            "preset": opts.preset,
            "layout": plan.layout,
            "requested_layout": opts.layout,
            "width": info.width,
            "height": info.height,
            "fps": info.fps,
            "duration_s": round(info.duration_s, 3),
            "planned_duration_s": plan.tm.duration,
            "removed_s": plan.tm.removed_s,
            "cuts": max(0, len(plan.tm.segments) - 1),
            "notes": plan.notes,
            "seconds": round(time.perf_counter() - t0, 2),
            "caption_pages": len(plan.pages),
            "zooms": len(plan.zooms),
        },
    )
    write_json(cdir / "clip.json", rec)
    return rec, False


def render_hook_variants(
    ws: SourceWorkspace,
    settings: Settings,
    src: SourceRecord,
    transcript: Transcript,
    rec: ClipRecord,
    opts: RenderOptions,
    *,
    encoder: str,
) -> list[dict]:
    """Same edit, one MP4 per alternative hook line: clips/{id}/variants/hook{n}.mp4."""
    require_rights(src)
    edits = load_edits(ws, rec.id)
    c = apply_to_candidate(rec.candidate, edits)
    hooks = [h for h in c.hook_variants if h.strip() and h.strip() != c.hook_line.strip()]
    if not hooks:
        raise ClipForgeError("this clip has no alternative hooks to render")
    if edits.preset:
        opts = replace(opts, preset=edits.preset)
    if edits.layout:
        opts = replace(opts, layout=edits.layout)
    if edits.tighten is not None:
        opts = replace(opts, tighten=edits.tighten)
    vdir = ws.clip_dir(rec.id) / "variants"
    vdir.mkdir(parents=True, exist_ok=True)
    for old in vdir.glob("hook*.*"):
        old.unlink()
    plan = plan_render(ws, settings, src, transcript, c, opts, edits)
    made = []
    for n, hook in enumerate(hooks, 1):
        _encode(plan, ws, settings, vdir, encoder=encoder, hook_text=hook, stem=f"hook{n}")
        made.append({"n": n, "hook": hook, "file": f"hook{n}.mp4"})
    write_json(vdir / "variants.json", {"variants": made, "main_hook": c.hook_line, "layout": plan.layout})
    return made


def list_variants(ws: SourceWorkspace, clip_id: str) -> list[dict]:
    data = read_json(ws.clip_dir(clip_id) / "variants" / "variants.json")
    if not isinstance(data, dict):
        return []
    vdir = ws.clip_dir(clip_id) / "variants"
    return [v for v in data.get("variants", []) if (vdir / v.get("file", "")).exists()]


def render_all(
    ws: SourceWorkspace,
    settings: Settings,
    transcript: Transcript,
    signals: Signals | None,
    highlights: HighlightResult,
    opts: RenderOptions,
    *,
    only: list[str] | None = None,
    force: bool = False,
) -> tuple[list[ClipRecord], list[dict], bool]:
    """Render every selected clip. One bad clip doesn't sink the batch. Returns (clips, failures, all_cached)."""
    src = ws.load_source()
    require_rights(src)
    get_preset(opts.preset)  # validate early
    if opts.layout not in LAYOUTS:
        raise ClipForgeError(f"unknown layout {opts.layout!r}; choose one of {', '.join(LAYOUTS)}")
    encoder = ffmpeg.pick_video_encoder(settings)
    if not ffmpeg.has_filter("ass", settings):
        raise ClipForgeError("this ffmpeg build has no libass (`ass` filter); captions can't be burned in.")
    log.info(
        "rendering %d clips with %s, preset=%s layout=%s",
        len(highlights.selected),
        encoder,
        opts.preset,
        opts.layout,
    )

    clips: list[ClipRecord] = []
    failures: list[dict] = []
    all_cached = True
    for rank, c in enumerate(highlights.selected, 1):
        if only and c.id not in only:
            continue
        try:
            rec, cached = render_clip(
                ws, settings, src, transcript, signals, c, rank, opts, encoder=encoder, force=force
            )
            all_cached = all_cached and cached
            clips.append(rec)
            log.info(
                "clip %d/%d %s %.1fs %s %s",
                rank,
                len(highlights.selected),
                c.id,
                rec.render.get("duration_s", c.duration),
                rec.render.get("layout"),
                "(cached)" if cached else "",
            )
        except (FFmpegError, ClipForgeError) as e:
            log.error("clip %s failed: %s", c.id, e)
            failures.append({"id": c.id, "error": str(e)[-2000:]})
            all_cached = False
    if highlights.selected and not clips:
        raise ClipForgeError(
            f"all {len(failures)} clips failed to render; first error: {failures[0]['error']}"
        )
    return clips, failures, all_cached
