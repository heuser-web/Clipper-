"""Prompts live in /prompts as editable Markdown. Placeholders use {{name}} so JSON braces stay literal."""

from __future__ import annotations

import re
from pathlib import Path

_PLACEHOLDER = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


def render_template(text: str, **values: object) -> str:
    missing: list[str] = []

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in values:
            missing.append(key)
            return m.group(0)
        return str(values[key])

    out = _PLACEHOLDER.sub(sub, text)
    if missing:
        raise KeyError(f"prompt placeholders without values: {sorted(set(missing))}")
    return out


def load_prompt(prompts_dir: Path, name: str, **values: object) -> tuple[str, str]:
    """Return (system, user) for prompts/{name}.system.md and prompts/{name}.user.md."""
    system = (prompts_dir / f"{name}.system.md").read_text(encoding="utf-8")
    user = (prompts_dir / f"{name}.user.md").read_text(encoding="utf-8")
    return render_template(system, **values).strip(), render_template(user, **values).strip()
