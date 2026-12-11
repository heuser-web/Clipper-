"""Run the scout once a day on this Mac (launchd user agent).

launchd catches up on a run missed while the Mac was asleep at the scheduled time and runs it
on wake. The agent runs the project's own virtualenv binary, so it doesn't depend on your
shell's PATH.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from ..config import PROJECT_ROOT, Settings
from ..errors import ClipForgeError

LABEL = "com.clipforge.scout"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _program(settings: Settings) -> list[str]:
    venv_bin = PROJECT_ROOT / ".venv" / "bin" / "clipforge"
    if venv_bin.exists():
        return [str(venv_bin), "scout", "--notify", "--quiet"]
    uv = shutil.which("uv")
    if not uv:
        raise ClipForgeError("No .venv/bin/clipforge and no uv on PATH. Run `make setup` first.")
    return [uv, "run", "--project", str(PROJECT_ROOT), "clipforge", "scout", "--notify", "--quiet"]


def parse_time(at: str) -> tuple[int, int]:
    try:
        h, m = (int(x) for x in at.split(":"))
    except ValueError as e:
        raise ClipForgeError(f"time must be HH:MM (24h), got {at!r}") from e
    if not (0 <= h < 24 and 0 <= m < 60):
        raise ClipForgeError(f"time must be HH:MM (24h), got {at!r}")
    return h, m


def plist_dict(settings: Settings, hour: int, minute: int) -> dict:
    log = settings.scout_dir / "scout.log"
    return {
        "Label": LABEL,
        "ProgramArguments": _program(settings),
        "WorkingDirectory": str(PROJECT_ROOT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
        "ProcessType": "Background",
        "RunAtLoad": False,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def install(settings: Settings, at: str) -> Path:
    if sys.platform != "darwin":
        raise ClipForgeError(
            "Daily scheduling is built for macOS (launchd). On Linux add a cron line instead:\n"
            f"  30 8 * * *  cd '{PROJECT_ROOT}' && uv run clipforge scout --quiet"
        )
    hour, minute = parse_time(at)
    settings.scout_dir.mkdir(parents=True, exist_ok=True)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    domain = f"gui/{os.getuid()}"
    _launchctl("bootout", f"{domain}/{LABEL}")  # replace an existing schedule; fine if absent
    PLIST.write_bytes(plistlib.dumps(plist_dict(settings, hour, minute)))
    r = _launchctl("bootstrap", domain, str(PLIST))
    if r.returncode != 0:
        raise ClipForgeError(f"launchctl bootstrap failed: {r.stderr.strip() or r.stdout.strip()}")
    return PLIST


def uninstall() -> bool:
    if sys.platform != "darwin":
        return False
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    existed = PLIST.exists()
    PLIST.unlink(missing_ok=True)
    return existed


def status() -> str | None:
    """Schedule as HH:MM if installed, else None."""
    if not PLIST.exists():
        return None
    try:
        data = plistlib.loads(PLIST.read_bytes())
        sci = data["StartCalendarInterval"]
        return f"{sci['Hour']:02d}:{sci['Minute']:02d}"
    except (KeyError, plistlib.InvalidFileException, TypeError):
        return "installed (unreadable time)"


def notify(title: str, message: str) -> None:
    """macOS notification; silently does nothing elsewhere."""
    if sys.platform != "darwin":
        return

    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')

    subprocess.run(
        ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
        capture_output=True,
        check=False,
    )
