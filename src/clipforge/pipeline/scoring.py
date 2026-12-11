"""Signal score for a time span, and fusion with the LLM score.

The weights are deliberately simple and documented; M5 feeds real performance
(views/shares per clip) back so they can be tuned against what actually performs.
"""

from __future__ import annotations

import math

import numpy as np

from ..models import RUBRIC_KEYS, ScoreBreakdown, Signals

W_ENERGY = 0.30  # loud/animated delivery (top-quartile energy z-score)
W_HOOK_ENERGY = 0.10  # energy in the first 3 seconds
W_DYNAMICS = 0.15  # variation in delivery (not monotone)
W_PACE = 0.30  # words/sec; fast talkers retain better
W_VARIETY = 0.15  # scene cuts (camera switches / reactions)
DEAD_AIR_PENALTY = 0.35  # fraction of near-silent seconds

# How much each rubric dimension counts toward a clip's quality score. Ordered by what the
# feeds reward (docs/RESEARCH.md): the first-3-seconds hold and finishing the clip lead, then
# zero-context clarity (For You viewers have never seen the show), then shares/saves, then the
# comment drivers and rewatches. The coach replaces these with weights learned from your own
# posts once there are enough of them (coach.learned_weights).
RESEARCH_WEIGHTS: dict[str, float] = {
    "hook_strength": 0.24,
    "payoff": 0.18,
    "standalone_clarity": 0.16,
    "shareability": 0.14,
    "emotional_intensity": 0.10,
    "controversy_or_surprise": 0.10,
    "rewatch_value": 0.08,
}
# A clip is not worth anyone's time if it fails one of these outright, however good the rest is.
QUALITY_GATES: dict[str, float] = {"standalone_clarity": 4.0, "payoff": 4.0, "hook_strength": 3.0}

CONNECTORS = {"and", "but", "so", "because", "or", "which", "that", "then", "also", "like", "cause", "anyway"}
CONNECTOR_PENALTY = 4.0  # points out of 100


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x))


def span_signal_score(sig: Signals | None, start: float, end: float) -> tuple[float, dict]:
    """0-1 score (0.5 = neutral when we have no signals)."""
    if sig is None or not sig.energy_z:
        return 0.5, {"note": "no signals"}
    i0 = max(0, int(start))
    i1 = min(len(sig.energy_z), max(i0 + 1, math.ceil(end)))
    ez = np.asarray(sig.energy_z[i0:i1], dtype=float)
    sr = np.asarray(sig.speech_rate[i0:i1], dtype=float)
    if ez.size == 0:
        return 0.5, {"note": "span outside signals"}

    k = max(1, ez.size // 4)
    top = float(np.sort(ez)[-k:].mean())
    energy = _sigmoid(top - 1.0)
    hook = _sigmoid(float(ez[: min(3, ez.size)].mean()))
    dynamics = min(1.0, float(np.std(ez)) / 1.5)
    rate = float(sr.mean()) if sr.size else 0.0
    pace = min(1.0, max(0.0, (rate - 1.0) / 1.8))
    dead = float((sr < 0.3).mean()) if sr.size else 0.0
    dur = max(1e-6, end - start)
    cuts = sum(1 for c in sig.scene_cuts if start <= c <= end)
    variety = min(1.0, cuts / max(1.0, dur / 8.0))

    score = (
        W_ENERGY * energy
        + W_HOOK_ENERGY * hook
        + W_DYNAMICS * dynamics
        + W_PACE * pace
        + W_VARIETY * variety
        - DEAD_AIR_PENALTY * dead
    )
    score = max(0.0, min(1.0, score))
    return round(score, 4), {
        "energy": round(energy, 3),
        "hook_energy": round(hook, 3),
        "dynamics": round(dynamics, 3),
        "words_per_s": round(rate, 2),
        "dead_air": round(dead, 3),
        "scene_cuts": cuts,
    }


def starts_with_connector(text: str) -> bool:
    first = text.strip().split(" ", 1)[0].lower().strip(".,!?;:\"'“”‘’()-—…") if text.strip() else ""
    return first in CONNECTORS


def fuse(llm_overall: float, signal_score: float, llm_weight: float, *, penalty: float = 0.0) -> float:
    """Final 0-100 ranking score."""
    w = max(0.0, min(1.0, llm_weight))
    raw = 100.0 * (w * (max(0.0, min(10.0, llm_overall)) / 10.0) + (1 - w) * signal_score) - penalty
    return round(max(0.0, min(100.0, raw)), 2)


def overlap_fraction(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Intersection over the shorter span (1.0 = one contains the other)."""
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    shorter = max(1e-6, min(a[1] - a[0], b[1] - b[0]))
    return inter / shorter


def rubric_quality(b: ScoreBreakdown, weights: dict[str, float] | None = None) -> float:
    """0-10 weighted rubric score. Dimensions the model left at 0 (didn't score) are skipped."""
    w = weights or RESEARCH_WEIGHTS
    vals = {k: float(getattr(b, k, 0.0)) for k in RUBRIC_KEYS}
    scored = {k: v for k, v in vals.items() if v > 0}
    if not scored:
        return 0.0
    total = sum(w.get(k, 0.0) for k in scored)
    if total <= 0:
        return round(sum(scored.values()) / len(scored), 2)
    return round(sum(w.get(k, 0.0) * v for k, v in scored.items()) / total, 2)


def failed_gates(b: ScoreBreakdown) -> list[str]:
    """Rubric dimensions below the hard floor (only those the model actually scored)."""
    return [k for k, floor in QUALITY_GATES.items() if 0 < float(getattr(b, k, 0.0)) < floor]


def llm_component(overall: float, quality: float) -> float:
    """What the fused ranking uses from the model: its holistic score and the weighted rubric,
    averaged (each alone is noisy). A model that skipped `overall_score` leaves only the rubric."""
    if overall <= 0:
        return quality
    if quality <= 0:
        return overall
    return round(0.5 * overall + 0.5 * quality, 2)
