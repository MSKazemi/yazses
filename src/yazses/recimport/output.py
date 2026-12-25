"""Write a transcript file without destroying the one already there.

``Path.write_text`` empties the file before it writes, so an interrupted run or a full
disk left a truncated transcript where a complete (perhaps hand-corrected) one had been.
"""
from __future__ import annotations

import os
import stat
import tempfile
from pathlib import Path


def write_transcript(path, text: str) -> None:
    """Replace *path* with *text* whole or not at all. Raises ``OSError``.

    The new file is written beside the target and renamed over it. A symlink is followed
    and an existing file keeps its permissions. A target that cannot be replaced this way
    (a device or pipe such as ``/dev/stdout``, a read-only file, a folder that takes no
    new files) is written directly, which behaves as before.
    """
    path = Path(path)
    if path.exists() and not (path.is_file() and os.access(path, os.W_OK)):
        path.write_text(text, encoding="utf-8")
        return
    target = Path(os.path.realpath(path))
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    try:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".yazses-", suffix=".part")
    except PermissionError:
        path.write_text(text, encoding="utf-8")
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    finally:
        Path(tmp).unlink(missing_ok=True)
