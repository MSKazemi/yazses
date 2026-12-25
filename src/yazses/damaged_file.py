"""Keep a copy of a store file that cannot be read, before it is written over.

The small JSON stores load an unreadable file as empty, so the next save replaced
everything in it with the one new entry.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from yazses.system.private_files import write_private_bytes

log = logging.getLogger(__name__)


def read_store_text(path: str | Path) -> str:
    """The file as UTF-8, without the byte-order mark several Windows editors add."""
    return Path(path).read_text(encoding="utf-8-sig")


def set_aside_if_unreadable(path: str | Path, parse: Callable[[str], object]) -> Path | None:
    """Copy ``path`` to ``<name>.damaged[.N]`` when ``parse`` rejects its text.

    Returns the copy, or ``None`` when there was nothing to keep. Raises ``OSError``
    if the copy cannot be made, so the caller does not go on to overwrite the file.
    """
    p = Path(path)
    if not p.exists():
        return None
    data = p.read_bytes()
    if not data.strip():
        return None
    try:
        parse(data.decode("utf-8-sig"))
        return None
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        pass
    copy = p.with_name(p.name + ".damaged")
    number = 1
    while copy.exists():
        if copy.read_bytes() == data:
            return copy
        number += 1
        copy = p.with_name(f"{p.name}.damaged.{number}")
    write_private_bytes(copy, data)
    log.warning("%s could not be read; its content was kept in %s", p, copy)
    return copy
