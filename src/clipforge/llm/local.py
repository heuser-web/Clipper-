"""Is the local clip picker (Ollama on this Mac) ready?"""

from __future__ import annotations

from dataclasses import dataclass

import httpx

from ..config import Settings


@dataclass(frozen=True)
class LocalLLMStatus:
    ready: bool
    model: str
    detail: str  # what's wrong, in words the user can act on ("" when ready)


def local_llm_status(settings: Settings, timeout_s: float = 2.0) -> LocalLLMStatus:
    model = settings.local_llm_model
    try:
        r = httpx.get(f"{settings.local_llm_base_url.rstrip('/')}/models", timeout=timeout_s)
        r.raise_for_status()
        names = {m.get("id") for m in r.json().get("data", []) if isinstance(m, dict)}
    except (httpx.HTTPError, ValueError):
        return LocalLLMStatus(False, model, "Ollama isn't running. Open the Ollama app, then try again.")
    if model not in names:
        return LocalLLMStatus(False, model, f"Ollama has no model {model!r}. Run: ollama pull {model}")
    return LocalLLMStatus(True, model, "")


def cloud_llm_ok(settings: Settings) -> bool:
    """A cloud key is set and looks like it belongs to the configured provider."""
    return settings.llm_api_key is not None and settings.llm_key_hint() is None


def best_scorer(settings: Settings, status: LocalLLMStatus | None = None) -> str:
    """The clip picker to use by default: the cloud model if its key looks right, else the free
    model on this Mac if Ollama has it, else the offline (signals-only) picker."""
    if cloud_llm_ok(settings):
        return "llm"
    status = status or local_llm_status(settings)
    return "local" if status.ready else "heuristic"
