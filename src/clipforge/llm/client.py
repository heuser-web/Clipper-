"""Provider-agnostic chat client (OpenAI-compatible /chat/completions). OpenRouter by default.

- retries with exponential backoff on 408/429/5xx/network errors (honours Retry-After)
- JSON mode with automatic fallback if the provider rejects `response_format`
- one "repair" round-trip if the model returns invalid JSON
- on-disk cache keyed by a hash of the full request, so re-runs cost nothing
- token + USD accounting into a UsageLedger (provider-reported cost when available)
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import random
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import Settings
from ..errors import LLMError, TransientError
from ..telemetry import UsageLedger

log = logging.getLogger(__name__)

RETRY_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


@dataclass
class LLMResponse:
    data: dict
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    cost_estimated: bool = False
    cache_hit: bool = False


_FENCE = re.compile(r"^```(?:json|JSON)?\s*|\s*```$")


def extract_json(text: str) -> dict:
    """Parse a JSON object out of a model reply (tolerates code fences and surrounding prose)."""
    if text is None:
        raise ValueError("empty reply")
    t = _FENCE.sub("", text.strip()).strip()
    try:
        obj = json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in reply") from None
        obj = json.loads(t[start : end + 1])
    if isinstance(obj, list):  # some models return the bare list
        obj = {"candidates": obj}
    if not isinstance(obj, dict):
        raise ValueError("reply JSON is not an object")
    return obj


class _PriceBook:
    """USD/token prices: .env overrides, else OpenRouter's public /models list (fetched once)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prices: dict[str, tuple[float, float]] | None = None

    def get(self, settings: Settings, model: str, client: httpx.Client) -> tuple[float, float] | None:
        if settings.llm_price_prompt_per_m is not None and settings.llm_price_completion_per_m is not None:
            return settings.llm_price_prompt_per_m / 1e6, settings.llm_price_completion_per_m / 1e6
        if "api.openai.com" in settings.llm_base_url:
            return _openai_price(model)
        if "openrouter.ai" not in settings.llm_base_url:
            return None
        with self._lock:
            if self._prices is None:
                self._prices = {}
                try:
                    r = client.get(f"{settings.llm_base_url.rstrip('/')}/models", timeout=20)
                    r.raise_for_status()
                    for m in r.json().get("data", []):
                        p = m.get("pricing") or {}
                        self._prices[m["id"]] = (float(p.get("prompt") or 0), float(p.get("completion") or 0))
                except Exception as e:  # pricing is best-effort
                    log.warning("could not fetch model pricing: %s", e)
            return self._prices.get(model)


_PRICES = _PriceBook()

# OpenAI list prices in USD per 1M tokens (prompt, completion), for the cost estimate in run.json.
# Check https://openai.com/api/pricing/ and override with CLIPFORGE_LLM_PRICE_* if they change.
OPENAI_PRICES_PER_M: dict[str, tuple[float, float]] = {
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "gpt-4.1-nano": (0.1, 0.4),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-5": (1.25, 10.0),
    "gpt-5-mini": (0.25, 2.0),
    "gpt-5-nano": (0.05, 0.4),
}


def _openai_price(model: str) -> tuple[float, float] | None:
    """Longest known prefix wins, so dated snapshots (gpt-4.1-2025-04-14) price like their family."""
    hit = max((k for k in OPENAI_PRICES_PER_M if model.startswith(k)), key=len, default=None)
    if hit is None:
        return None
    pin, pout = OPENAI_PRICES_PER_M[hit]
    return pin / 1e6, pout / 1e6


def is_reasoning_model(model: str) -> bool:
    """OpenAI reasoning models (o-series, gpt-5 family) take no temperature."""
    m = model.lower()
    return m.startswith(("o1", "o3", "o4", "gpt-5"))


class LLMClient:
    def __init__(
        self,
        settings: Settings,
        *,
        ledger: UsageLedger | None = None,
        cache_dir: Path | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep=time.sleep,
    ):
        if settings.llm_api_key is None:
            raise LLMError(
                "No LLM API key. Set OPENAI_API_KEY in .env, "
                "or run with --scorer heuristic for an offline (lower quality) pass."
            )
        self.s = settings
        self.model = settings.llm_model
        self.ledger = ledger or UsageLedger()
        self.cache_dir = cache_dir
        self._sleep = sleep
        self._json_mode = settings.llm_json_mode
        self._is_openrouter = "openrouter.ai" in settings.llm_base_url
        headers = {
            "Authorization": f"Bearer {settings.llm_api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        if self._is_openrouter:
            headers["X-Title"] = "ClipForge"
        self._http = httpx.Client(
            base_url=settings.llm_base_url.rstrip("/"),
            headers=headers,
            timeout=httpx.Timeout(settings.llm_timeout_s, connect=20),
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    # ------------------------------------------------------------------ public

    def complete_json(
        self,
        system: str,
        user: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        temperature = self.s.llm_temperature if temperature is None else temperature
        max_tokens = max_tokens or self.s.llm_max_tokens
        key = self._cache_key(system, user, temperature, max_tokens)
        cached = self._cache_get(key)
        if cached is not None:
            self.ledger.record(cache_hit=True)
            return cached

        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        resp = self._chat(messages, temperature, max_tokens)
        try:
            resp.data = extract_json(resp.text)
        except (ValueError, json.JSONDecodeError) as e:
            log.warning("model returned invalid JSON (%s); asking it to repair once", e)
            messages += [
                {"role": "assistant", "content": resp.text or ""},
                {
                    "role": "user",
                    "content": "That was not valid JSON. Reply with ONLY the JSON object, no prose.",
                },
            ]
            fix = self._chat(messages, 0.0, max_tokens)
            try:
                fix.data = extract_json(fix.text)
            except (ValueError, json.JSONDecodeError) as e2:
                raise LLMError(f"model returned invalid JSON twice: {e2}") from e2
            fix.prompt_tokens += resp.prompt_tokens
            fix.completion_tokens += resp.completion_tokens
            fix.cost_usd += resp.cost_usd
            fix.cost_estimated = fix.cost_estimated or resp.cost_estimated
            resp = fix
        self._cache_put(key, resp)
        return resp

    # ------------------------------------------------------------------ internals

    def _chat(self, messages: list[dict], temperature: float, max_tokens: int) -> LLMResponse:
        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self._json_mode:
            body["response_format"] = {"type": "json_object"}
        if self._is_openrouter:
            body["usage"] = {"include": True}
        if self.s.llm_reasoning_effort:
            body["reasoning_effort"] = self.s.llm_reasoning_effort
        if "api.openai.com" in self.s.llm_base_url:
            # OpenAI's current chat API: max_completion_tokens; reasoning models reject temperature
            body["max_completion_tokens"] = body.pop("max_tokens")
            if is_reasoning_model(self.model):
                body.pop("temperature")
                body.setdefault("reasoning_effort", "low")  # clip picking needs judgement, not long chains

        attempts = self.s.llm_max_retries + 1
        last_err = ""
        for attempt in range(attempts):
            try:
                r = self._http.post("/chat/completions", json=body)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = f"{type(e).__name__}: {e}"
                self._backoff(attempt, None)
                continue

            if r.status_code == 400 and "response_format" in body and "response_format" in r.text:
                log.info("provider rejected response_format; retrying without JSON mode")
                self._json_mode = False
                body.pop("response_format")
                continue
            if r.status_code in (401, 403):
                hint = self.s.llm_key_hint() or ("Check OPENAI_API_KEY in .env.")
                raise LLMError(
                    f"LLM auth failed ({r.status_code}) at {self.s.llm_base_url}. {hint} {r.text[:300]}"
                )
            if r.status_code in RETRY_STATUS:
                last_err = f"HTTP {r.status_code}: {r.text[:300]}"
                self._backoff(attempt, r.headers.get("retry-after"))
                continue
            if r.status_code >= 400:
                raise LLMError(f"LLM request failed: HTTP {r.status_code}: {r.text[:500]}")

            payload = r.json()
            if "error" in payload and not payload.get("choices"):
                err = payload["error"] or {}
                code = int(err.get("code") or 0) if str(err.get("code", "")).isdigit() else 0
                last_err = f"provider error {code}: {err.get('message', '')[:300]}"
                if code in RETRY_STATUS or code == 0:
                    self._backoff(attempt, None)
                    continue
                raise LLMError(last_err)
            return self._parse(payload)
        raise TransientError(f"LLM call failed after {attempts} attempts: {last_err}")

    def _parse(self, payload: dict) -> LLMResponse:
        choice = (payload.get("choices") or [{}])[0]
        text = (choice.get("message") or {}).get("content") or ""
        usage = payload.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        cost, estimated = usage.get("cost"), False
        if cost is None:
            estimated = True
            price = _PRICES.get(self.s, self.model, self._http)
            cost = (pt * price[0] + ct * price[1]) if price else 0.0
        resp = LLMResponse(
            data={},
            text=text,
            model=payload.get("model") or self.model,
            prompt_tokens=pt,
            completion_tokens=ct,
            cost_usd=float(cost),
            cost_estimated=estimated,
        )
        self.ledger.record(prompt_tokens=pt, completion_tokens=ct, cost_usd=float(cost), estimated=estimated)
        if choice.get("finish_reason") == "length":
            log.warning("LLM reply hit max_tokens (%s); JSON may be truncated", self.s.llm_max_tokens)
        return resp

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self.s.llm_max_retries:
            return
        delay = min(60.0, 2.0**attempt + random.uniform(0, 1))
        if retry_after:
            with contextlib.suppress(ValueError):
                delay = max(delay, min(120.0, float(retry_after)))
        log.info("LLM retry in %.1fs (attempt %d)", delay, attempt + 1)
        self._sleep(delay)

    # cache -------------------------------------------------------------------

    def _cache_key(self, system: str, user: str, temperature: float, max_tokens: int) -> str:
        blob = json.dumps(
            {"m": self.model, "s": system, "u": user, "t": temperature, "x": max_tokens, "v": 1},
            sort_keys=True,
        )
        return hashlib.sha256(blob.encode()).hexdigest()[:32]

    def _cache_get(self, key: str) -> LLMResponse | None:
        if not self.cache_dir:
            return None
        p = self.cache_dir / f"{key}.json"
        if not p.exists():
            return None
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return LLMResponse(**{**d, "cache_hit": True})
        except Exception:
            return None

    def _cache_put(self, key: str, resp: LLMResponse) -> None:
        if not self.cache_dir:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        d = {k: v for k, v in resp.__dict__.items() if k != "cache_hit"}
        (self.cache_dir / f"{key}.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8"
        )
