"""Face-tracked reframing for 16:9 -> 9:16.

A centre crop of a two-person podcast often shows the gap between the speakers. This pass
finds faces on the low-res analysis proxy, picks one to follow (sticking with the current
face unless another is clearly bigger), and smooths the camera with a dead zone plus a
critically damped spring, so the crop glides instead of jittering.

The output is a handful of keyframes turned into a piecewise-linear ffmpeg expression for
crop's `x`, evaluated per frame. No extra files, no per-frame sidecar.

Detection uses OpenCV's YuNet face detector (cv2.FaceDetectorYN). It needs a small ONNX model
file (`make face-model`). Without it, `detect_faces` raises FaceModelMissing and render falls
back to another layout.
"""

from __future__ import annotations

import contextlib
import logging
import math
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel

from .cuts import TimeMap

log = logging.getLogger(__name__)

Box = tuple[float, float, float, float, float]  # cx, cy, w, h, score; all 0..1 of the frame


class FaceModelMissing(RuntimeError):
    pass


class FacePath(BaseModel):
    """Smoothed crop centre over clip-relative source time."""

    times: list[float]
    cx: list[float]  # crop centre, 0..1 of source width
    coverage: float  # share of samples with at least one face
    faces_max: int  # most faces seen in one sample (2+ = a two-shot)


# --------------------------------------------------------------------------- detection


def detect_faces(
    proxy: Path,
    start: float,
    end: float,
    model_path: Path,
    *,
    sample_fps: float = 5.0,
    min_score: float = 0.7,
) -> list[tuple[float, list[Box]]]:
    """Faces in [start, end] of the proxy, sampled at ~sample_fps. Times are clip-relative."""
    import cv2

    if not model_path.exists():
        raise FaceModelMissing(f"face model not found at {model_path} (run `make face-model`)")
    with contextlib.suppress(AttributeError):  # OpenCV 5 warns about DNN targets on every run: noise
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    cap = cv2.VideoCapture(str(proxy))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV could not open {proxy.name}")
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 10.0
        every = max(1, round(fps / sample_fps))
        cap.set(cv2.CAP_PROP_POS_MSEC, max(0.0, start) * 1000)
        det = None
        out: list[tuple[float, list[Box]]] = []
        i = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
            if t > end:
                break
            i += 1
            if (i - 1) % every:
                continue
            h, w = frame.shape[:2]
            if det is None:
                det = cv2.FaceDetectorYN.create(str(model_path), "", (w, h), min_score, 0.3, 20)
            det.setInputSize((w, h))
            _ret, faces = det.detect(frame)
            boxes: list[Box] = []
            for f in faces if faces is not None else []:
                x, y, bw, bh, score = float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[-1])
                if score >= min_score and bw > 0 and bh > 0:
                    boxes.append(((x + bw / 2) / w, (y + bh / 2) / h, bw / w, bh / h, score))
            out.append((round(max(0.0, t - start), 3), boxes))
        return out
    finally:
        cap.release()


# --------------------------------------------------------------------------- planning


def pick_targets(
    samples: list[tuple[float, list[Box]]], *, stick_dist: float = 0.08, switch_ratio: float = 1.5
) -> list[float | None]:
    """One face centre per sample. Stay on the face we're following unless another is clearly bigger."""
    cur: float | None = None
    out: list[float | None] = []
    for _t, boxes in samples:
        if not boxes:
            out.append(None)
            continue
        biggest = max(boxes, key=lambda b: b[2] * b[3])
        if cur is not None:
            near = [b for b in boxes if abs(b[0] - cur) <= stick_dist]
            if near:
                same = max(near, key=lambda b: b[2] * b[3])
                if biggest[2] * biggest[3] < switch_ratio * same[2] * same[3]:
                    biggest = same
        cur = biggest[0]
        out.append(cur)
    return out


def _fill(targets: list[float | None], times: list[float], hold_s: float) -> list[float | None]:
    """Hold the last face through short gaps (a blink, a head turn); leave long gaps empty."""
    out = list(targets)
    last_t, last_v = None, None
    for i, v in enumerate(out):
        if v is not None:
            last_t, last_v = times[i], v
        elif last_v is not None and times[i] - last_t <= hold_s:
            out[i] = last_v
    first = next((v for v in out if v is not None), None)
    return [first if v is None and first is not None else v for v in out]


def smooth(times: list[float], targets: list[float], *, dead_zone: float, omega: float = 3.5) -> list[float]:
    """Camera position per sample: dead zone, then a critically damped spring toward the face."""
    if not targets:
        return []
    cam, vel = targets[0], 0.0
    out = [cam]
    for i in range(1, len(targets)):
        dt = max(1e-3, times[i] - times[i - 1])
        err = targets[i] - cam
        goal = cam if abs(err) <= dead_zone else targets[i] - math.copysign(dead_zone, err)
        steps = max(1, math.ceil(dt / 0.02))
        h = dt / steps
        for _ in range(steps):
            acc = omega * omega * (goal - cam) - 2 * omega * vel
            vel += acc * h
            cam += vel * h
        out.append(cam)
    return out


def plan_face_path(
    samples: list[tuple[float, list[Box]]],
    *,
    crop_frac: float,
    min_coverage: float = 0.4,
    hold_s: float = 1.5,
) -> FacePath | None:
    """None when faces are too rare to follow (screen share, B-roll): use another layout."""
    if not samples or crop_frac >= 1:
        return None
    times = [t for t, _ in samples]
    raw = pick_targets(samples)
    coverage = sum(v is not None for v in raw) / len(raw)
    if coverage < min_coverage:
        return None
    filled = _fill(raw, times, hold_s)
    if any(v is None for v in filled):
        return None
    half = crop_frac / 2
    cams = smooth(times, [float(v) for v in filled], dead_zone=0.15 * crop_frac)
    cx = [round(min(max(c, half), 1 - half), 4) for c in cams]
    return FacePath(
        times=times,
        cx=cx,
        coverage=round(coverage, 3),
        faces_max=max((len(b) for _, b in samples), default=0),
    )


# --------------------------------------------------------------------------- ffmpeg expression


@dataclass(frozen=True)
class Keyframe:
    t: float  # output seconds
    x: float  # crop x in scaled pixels


def _interp(times: list[float], values: list[float], t: float) -> float:
    if t <= times[0]:
        return values[0]
    if t >= times[-1]:
        return values[-1]
    lo, hi = 0, len(times) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if times[mid] <= t:
            lo = mid
        else:
            hi = mid
    span = times[hi] - times[lo]
    k = (t - times[lo]) / span if span > 0 else 0.0
    return values[lo] + k * (values[hi] - values[lo])


def crop_keyframes(
    path: FacePath, tm: TimeMap, *, scaled_w: int, out_w: int, step: float = 0.1, max_points: int = 48
) -> list[Keyframe]:
    """Crop x over output time (after cuts), simplified to at most max_points keyframes."""
    span = max(0, scaled_w - out_w)
    n = max(2, int(tm.duration / step) + 1)
    pts = []
    for i in range(n):
        u = min(tm.duration, i * step)
        cx = _interp(path.times, path.cx, tm.to_src(u))
        pts.append(Keyframe(round(u, 3), float(min(max(cx * scaled_w - out_w / 2, 0), span))))
    tol = 1.5
    simple = _rdp(pts, tol)
    while len(simple) > max_points:
        tol *= 1.6
        simple = _rdp(pts, tol)
    return simple


def _rdp(pts: list[Keyframe], tol: float) -> list[Keyframe]:
    """Ramer-Douglas-Peucker on (t, x): drop points that a straight line already explains."""
    if len(pts) <= 2:
        return list(pts)
    keep = [False] * len(pts)
    keep[0] = keep[-1] = True
    stack = [(0, len(pts) - 1)]
    while stack:
        a, b = stack.pop()
        ta, xa, tb, xb = pts[a].t, pts[a].x, pts[b].t, pts[b].x
        worst, idx = 0.0, -1
        for i in range(a + 1, b):
            k = (pts[i].t - ta) / (tb - ta) if tb > ta else 0.0
            d = abs(pts[i].x - (xa + k * (xb - xa)))
            if d > worst:
                worst, idx = d, i
        if worst > tol and idx > 0:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(pts, keep, strict=True) if k]


def _num(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def crop_x_expr(keys: list[Keyframe]) -> str:
    """Piecewise-linear x(t) for ffmpeg's crop filter. Commas get escaped by the graph builder."""
    if not keys:
        return "0"
    if len(keys) == 1 or all(abs(k.x - keys[0].x) < 0.5 for k in keys):
        return _num(round(keys[0].x))
    expr = _num(keys[-1].x)
    for a, b in reversed(list(zip(keys, keys[1:], strict=False))):
        slope = (b.x - a.x) / (b.t - a.t) if b.t > a.t else 0.0
        if abs(slope) < 1e-3:
            piece = _num(a.x)
        else:
            sign = "-" if slope < 0 else "+"
            piece = f"{_num(a.x)}{sign}{_num(abs(slope))}*(t-{_num(a.t)})"
        expr = f"if(lt(t,{_num(b.t)}),{piece},{expr})"
    return expr
