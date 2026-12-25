"""Persistent clipboard history (JSON file) — ADR-v2-060.

A durable, newest-first clipboard ring stored next to ``config.toml`` as
``cliphistory.json``, so ``yazses cliphistory`` accumulates and recalls across
invocations (the ``ClipboardRing`` core is otherwise in-memory with no runtime entry
point). Reuses ``ClipboardRing`` for the dedup/cap semantics. Pure filesystem/logic —
unit-testable with ``tmp_path``.
"""
from __future__ import annotations

import json
from pathlib import Path

from yazses.cliphistory.history import ClipboardRing
from yazses.damaged_file import read_store_text, set_aside_if_unreadable
from yazses.system.private_files import private_dir, replace_private_text

DEFAULT_CAPACITY = 20


def cliphistory_path(config_dir) -> Path:
    return Path(config_dir) / "cliphistory.json"


def load_items(path) -> list[str]:
    """Return the history, newest first (empty if absent/unreadable)."""
    p = Path(path)
    if not p.exists():
        return []
    try:
        return _parse(read_store_text(p))
    except (ValueError, OSError, RecursionError):
        return []


def _parse(text: str) -> list[str]:
    data = json.loads(text)
    if not isinstance(data, list):
        raise ValueError("not a JSON list")
    return [str(x) for x in data]


def _save(path, items: list[str]) -> None:
    p = Path(path)
    # What the user copied, in plain text: owner-only (0700 dir / 0600 file) on POSIX.
    private_dir(p.parent)
    set_aside_if_unreadable(p, _parse)
    replace_private_text(p, json.dumps(items, ensure_ascii=False, indent=2) + "\n")


def add_item(path, text: str, capacity: int = DEFAULT_CAPACITY) -> list[str]:
    """Record a copied string (dedup/cap via :class:`ClipboardRing`); return newest-first."""
    ring = ClipboardRing(capacity)
    for it in reversed(load_items(path)):  # replay oldest→newest so order is preserved
        ring.add(it)
    ring.add(text)
    items = ring.items()
    _save(path, items)
    return items
