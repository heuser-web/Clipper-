from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from rich.logging import RichHandler

_FMT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()
    if any(isinstance(h, RichHandler) for h in root.handlers):
        return
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    h = RichHandler(rich_tracebacks=True, show_path=False, markup=False)
    h.setLevel(logging.DEBUG if verbose else logging.INFO)
    root.addHandler(h)
    for noisy in ("httpx", "httpcore", "urllib3", "pyscenedetect", "huggingface_hub", "filelock"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@contextmanager
def source_log(path: Path) -> Iterator[None]:
    """Tee all log records into data/sources/{id}/logs/pipeline.log while a source is being processed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    fh.setFormatter(logging.Formatter(_FMT))
    root = logging.getLogger()
    root.addHandler(fh)
    # When used as a library (RQ workers in M3) nobody may have configured logging, so the
    # root level is WARNING and INFO records would be dropped before reaching this file.
    pkg = logging.getLogger("clipforge")
    prev_level = pkg.level
    if pkg.getEffectiveLevel() > logging.INFO:
        pkg.setLevel(logging.INFO)
    try:
        yield
    finally:
        pkg.setLevel(prev_level)
        root.removeHandler(fh)
        fh.close()
