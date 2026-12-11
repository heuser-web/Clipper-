"""Error taxonomy. The runner retries TransientError; everything else fails the stage immediately."""

from __future__ import annotations


class ClipForgeError(Exception):
    """Base class for all pipeline errors."""


class TransientError(ClipForgeError):
    """Worth retrying: network blips, provider rate limits / 5xx, flaky downloads."""


class RightsGateError(ClipForgeError):
    """The source has no valid rights_basis. The pipeline refuses to touch it."""


class IngestError(ClipForgeError):
    """Bad URL, unavailable/private video, unreadable file, no audio track, etc."""


class TranscriptionError(ClipForgeError):
    pass


class LLMError(ClipForgeError):
    pass


class FFmpegError(ClipForgeError):
    def __init__(self, message: str, *, cmd: list[str] | None = None, stderr: str = ""):
        tail = "\n".join(stderr.strip().splitlines()[-25:])
        super().__init__(f"{message}\n--- ffmpeg stderr (tail) ---\n{tail}" if tail else message)
        self.cmd = cmd
        self.stderr = stderr


class DependencyMissingError(ClipForgeError):
    """A required binary/package is not installed. Message says how to install it."""
