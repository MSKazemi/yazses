"""Write a transcript file without destroying the one already there.

``Path.write_text`` empties the file before it writes, so an interrupted run or a full
disk left a truncated transcript where a complete (perhaps hand-corrected) one had been.
"""
from __future__ import annotations

import errno
import os
import re
import stat
import tempfile
from pathlib import Path


def write_transcript(path, text: str) -> None:
    """Replace *path* with *text* whole or not at all. Raises ``OSError``.

    The new file is written beside the target and renamed over it. A symlink is followed
    and an existing file keeps its permissions and owner. A target that cannot be replaced
    this way is written directly, which behaves as before: a device, pipe or standard
    stream, a read-only file, a folder that takes no new files, a file whose owner cannot
    be kept, or one the system will not rename over.
    """
    path = Path(path)

    def direct() -> None:
        try:
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            # FreeBSD's fdescfs refuses the truncating open of `/dev/fd/N`. The shell
            # already opened (and truncated) what N points at, so write to a duplicate.
            match = re.fullmatch(r"/dev/fd/(\d+)", str(path))
            if exc.errno not in (errno.EOPNOTSUPP, errno.ENOTSUP) or match is None:
                raise
            with os.fdopen(os.dup(int(match.group(1))), "w", encoding="utf-8") as fh:
                fh.write(text)

    if _is_stream(path) or (path.exists() and not (path.is_file() and os.access(path, os.W_OK))):
        direct()
        return
    target = Path(os.path.realpath(path))
    try:
        old = target.stat()
        mode = stat.S_IMODE(old.st_mode)
    except FileNotFoundError:
        old = None
        umask = os.umask(0)
        os.umask(umask)
        mode = 0o666 & ~umask
    try:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".yazses-", suffix=".part")
    except PermissionError:
        direct()
        return
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            if old is not None and hasattr(os, "chown"):
                os.chown(tmp, old.st_uid, old.st_gid)
            os.chmod(tmp, mode)
            os.replace(tmp, target)
            return
        except OSError:
            # Someone else's file, one another program holds open (Windows), or a mount
            # point: none of these stopped a direct write.
            Path(tmp).unlink(missing_ok=True)
        direct()
    finally:
        Path(tmp).unlink(missing_ok=True)


def _is_stream(path: Path) -> bool:
    """True for ``/dev/stdout`` and friends, even when redirected to a regular file.

    Renaming over the file behind a redirect would leave the shell writing to the old one.
    """
    if os.path.abspath(path).startswith(("/dev/", "/proc/")):
        return True
    try:
        here = os.stat(path)
    except OSError:
        return False
    for fd in (1, 2):
        try:
            if os.path.samestat(here, os.fstat(fd)):
                return True
        except OSError:
            pass  # a closed or invalid descriptor is simply not the output
    return False
