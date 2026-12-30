"""Install a downloaded file only when it is whole (#932). No network code lives here."""
from __future__ import annotations

import glob
import os
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: A partial file not written to for this long belongs to a process that died. A live
#: download keeps its modification time current, far inside this.
STALE_AFTER_S = 3600.0


@contextmanager
def part_file(dest: Path) -> Iterator[Path]:
    """Yield a private temp path beside *dest*; rename it onto *dest* on a clean exit.

    The name is unique per call, so two downloads of one model cannot write into each
    other's bytes. On any exception the temp file is removed and *dest* is untouched.
    """
    _remove_stale(dest)
    part = dest.with_name(f"{dest.name}.{os.getpid()}-{uuid.uuid4().hex[:8]}.part")
    try:
        yield part
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def _remove_stale(dest: Path) -> None:
    """Delete partial files of *dest* left behind by a killed process."""
    cutoff = time.time() - STALE_AFTER_S
    for old in dest.parent.glob(f"{glob.escape(dest.name)}*.part"):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:  # gone already, or not ours to delete
            continue
