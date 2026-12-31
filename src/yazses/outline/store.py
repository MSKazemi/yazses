"""Persistent outline state (JSON file) — ADR-v2-124.

A durable outline (flat ``[(level, text, collapsed)]`` + cursor) stored next to
``config.toml`` as ``outline.json``, so ``yazses outline`` builds an outline
incrementally across invocations (the ``outline.tree`` ops are otherwise pure state with
no runtime entry point). (De)serialises :class:`~yazses.outline.tree.OutlineItem`. Pure
filesystem/logic — unit-testable with ``tmp_path``.
"""
from __future__ import annotations

import json
from pathlib import Path

from yazses.damaged_file import read_utf8_text, set_aside_if_unreadable
from yazses.outline.tree import OutlineItem, new_outline
from yazses.system.private_files import private_dir, replace_private_text


def outline_path(config_dir) -> Path:
    return Path(config_dir) / "outline.json"


def _to_json(state: dict) -> dict:
    return {
        "items": [
            {"text": it.text, "level": it.level, "collapsed": it.collapsed}
            for it in state.get("items", [])
        ],
        "cursor": int(state.get("cursor", -1)),
    }


_MAX_LEVEL = 64


def _from_json(data: dict) -> dict:
    items = [
        OutlineItem(
            str(d.get("text", "")),
            # Rendering indents by level: an absurd one exhausts memory.
            min(max(int(d.get("level", 0)), 0), _MAX_LEVEL),
            bool(d.get("collapsed", False)),
        )
        for d in data.get("items", [])
        if isinstance(d, dict)
    ]
    return {"items": items, "cursor": int(data.get("cursor", -1))}


def load_outline(path) -> dict:
    """Load the outline state, or an empty one if absent/unreadable."""
    p = Path(path)
    if not p.exists():
        return new_outline()
    try:
        return _parse(read_utf8_text(p))
    except (ValueError, OSError, TypeError, KeyError, AttributeError, OverflowError,
            RecursionError):
        return new_outline()


def _parse(text: str) -> dict:
    return _from_json(json.loads(text))


def save_outline(path, state: dict) -> None:
    p = Path(path)
    # The user's own words in plain text: owner-only (0700 dir / 0600 file) on POSIX.
    private_dir(p.parent)
    # An empty outline is `outline clear`: the user asked for the content to go.
    if state.get("items"):
        set_aside_if_unreadable(p, _parse)
    replace_private_text(p, json.dumps(_to_json(state), ensure_ascii=False, indent=2) + "\n")
