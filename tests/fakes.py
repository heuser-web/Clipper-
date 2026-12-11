"""Test doubles: synthetic transcripts/audio, a fake Whisper backend, and a fake LLM endpoint."""

from __future__ import annotations

import json
import re
import wave
from pathlib import Path

import httpx
import numpy as np

from clipforge.models import Word

SR = 16000


def make_words(
    text: str, start: float = 0.0, wps: float = 3.0, pause_after_sentence: float = 0.3
) -> list[Word]:
    """Evenly timed words; a short pause after sentence-ending punctuation."""
    out: list[Word] = []
    t = start
    step = 1.0 / wps
    for tok in text.split():
        out.append(Word(text=tok, start=round(t, 3), end=round(t + step * 0.85, 3), prob=0.9))
        t += step
        if tok[-1] in ".!?":
            t += pause_after_sentence
    return out


SENTENCES = [
    "Nobody tells you this about building a company.",
    "The first year you will be wrong about almost everything.",
    "I thought customers wanted more features.",
    "They wanted one feature that actually worked.",
    "So we deleted half the product in a weekend.",
    "Revenue doubled the next month.",
    "Why do founders keep adding things?",
    "Because adding feels like progress and deleting feels like failure.",
    "But here is the thing.",
    "Your users never asked for complexity.",
    "They asked for their problem to go away.",
    "That is the whole job.",
]


def podcast_text(repeats: int = 8) -> str:
    return " ".join(SENTENCES * repeats)


def write_wav(path: Path, seconds: float, *, loud_spans: list[tuple[float, float]] = ()) -> Path:
    """16 kHz mono PCM: quiet noise with louder 220 Hz bursts in `loud_spans`."""
    n = int(seconds * SR)
    rng = np.random.default_rng(0)
    x = rng.normal(0, 0.01, n)
    t = np.arange(n) / SR
    for a, b in loud_spans:
        m = (t >= a) & (t < b)
        x[m] += 0.5 * np.sin(2 * np.pi * 220 * t[m])
    pcm = (np.clip(x, -1, 1) * 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())
    return path


class FakeBackend:
    """Returns pre-baked words for whatever slice of audio it's given (times relative to the slice)."""

    name = "fake"
    model = "fake-1"

    def __init__(self, words: list[Word], offsets: list[float] | None = None):
        self.words = words
        self.offsets = list(offsets or [])  # absolute start of each slice, in call order
        self.calls: list[tuple[float, float]] = []

    def transcribe(self, audio: np.ndarray, language):
        dur = len(audio) / SR
        off = self.offsets.pop(0) if self.offsets else 0.0
        self.calls.append((off, off + dur))
        out = [
            w.model_copy(update={"start": w.start - off, "end": w.end - off})
            for w in self.words
            if w.start >= off and w.end <= off + dur
        ]
        return "en", out


_LINE = re.compile(r"^\[(\d+)\] (\S+)–(\S+) \(([\d.]+)s\)", re.M)


def _ts(s: str) -> float:
    parts = [float(p) for p in s.split(":")]
    return sum(p * 60**i for i, p in enumerate(reversed(parts)))


def fake_llm_handler(
    min_s: float = 20, max_s: float = 60, *, bad_first: bool = False, status_seq: list[int] | None = None
):
    """An httpx handler that answers /chat/completions with valid candidates for the window it sees."""
    state = {"n": 0, "requests": []}
    status_seq = list(status_seq or [])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [{"id": "test/model", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}]
                },
            )
        state["n"] += 1
        body = json.loads(request.content)
        state["requests"].append(body)
        if status_seq:
            code = status_seq.pop(0)
            if code != 200:
                return httpx.Response(
                    code, json={"error": {"message": "simulated"}}, headers={"retry-after": "0"}
                )
        user = body["messages"][-1]["content"] if body["messages"][-1]["role"] == "user" else ""
        user = next((m["content"] for m in body["messages"] if m["role"] == "user"), user)
        lines = [(int(i), _ts(a), _ts(b)) for i, a, b, _d in _LINE.findall(user)]
        cands = []
        k = 0
        while k < len(lines) and len(cands) < 2:
            s_idx, s_start, _ = lines[k]
            e = k
            while e + 1 < len(lines) and lines[e + 1][2] - s_start <= (min_s + max_s) / 2:
                e += 1
            if lines[e][2] - s_start >= min_s:
                cands.append(
                    {
                        "start_sentence": s_idx,
                        "end_sentence": lines[e][0],
                        "start": s_start,
                        "end": lines[e][2],
                        "hook_line": "Nobody tells you this",
                        "title": f"Clip from sentence {s_idx}",
                        "score_breakdown": {
                            k2: 7
                            for k2 in (
                                "hook_strength",
                                "standalone_clarity",
                                "emotional_intensity",
                                "controversy_or_surprise",
                                "payoff",
                                "shareability",
                            )
                        },
                        "overall_score": 7.5 - 0.5 * len(cands),
                        "reason": "test",
                    }
                )
            k = e + 1
        content = json.dumps({"candidates": cands})
        if bad_first and state["n"] == 1:
            content = "Sure! Here are some clips: not json"
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "cost": 0.004},
            },
        )

    return handler, state
