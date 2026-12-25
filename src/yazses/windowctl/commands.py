"""Spoken window/workspace command grammar (pure) — ADR-v2-070.

Map a spoken layout command to a :class:`WmAction`. Pure and deterministic; the per-compositor
backend that executes the action lives behind the ``windowctl`` extra.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_HALF = {"left": "left", "right": "right", "up": "top", "top": "top",
         "down": "bottom", "bottom": "bottom"}


@dataclass(frozen=True)
class WmAction:
    """A window-manager action: ``kind`` with an optional ``arg``.

    kinds: ``snap`` (arg = left/right/top/bottom/top-left/…), ``maximize``, ``minimize``,
    ``fullscreen``, ``center``, ``close``, ``workspace`` (arg = int), ``workspace_rel`` (arg = ±1).
    """
    kind: str
    arg: object = None


def parse_wm_command(text: str):
    """Parse a spoken window/workspace command into a :class:`WmAction`, or ``None``. Pure."""
    # The daemon tries this on every command-key utterance, ahead of spoken edit, and
    # swallows what it claims, so the whole utterance must be the command: "change
    # minimize to reduce" is an edit.
    t = " ".join((text or "").lower().replace("-", " ").replace(",", " ").split())
    t = t.strip(" .!?;:\"'…")
    t = re.sub(r"^please | please$", "", t)

    def said(pattern: str):
        return re.fullmatch(pattern, t)

    window = r"(?: (?:the |this )?window| this)?"
    move = rf"(?:move|snap|tile){window}(?: to)?(?: the)? "
    screen = r"(?: of the screen)?"
    # Corners (quarters) first, so "top left" isn't consumed as a half.
    corner = r"(top|bottom|up|down) (left|right)"
    m = (said(rf"(?:{move}|window ){corner}(?: (?:quarter|corner))?{screen}")
         or said(rf"{corner} (?:quarter|corner){screen}"))
    if m:
        vert = "top" if m.group(1) in ("top", "up") else "bottom"
        return WmAction("snap", f"{vert}-{m.group(2)}")

    # Halves: "move window left half" / "snap left" / "tile right".
    m = said(rf"{move}(left|right|up|top|down|bottom)(?: half| side)?{screen}")
    if m:
        return WmAction("snap", _HALF[m.group(1)])

    if said(rf"maximi[sz]e{window}"):
        return WmAction("maximize")
    if said(rf"minimi[sz]e{window}"):
        return WmAction("minimize")
    if said(rf"(?:(?:go|toggle|enter|exit|leave) )?full ?screen(?: mode)?{window}"):
        return WmAction("fullscreen")
    if said(rf"cent(?:er|re){window}"):
        return WmAction("center")
    if said(r"close (?:the |this )?window"):
        return WmAction("close")

    go = r"(?:(?:go|switch|move)(?: to)? )?(?:the )?"
    if said(rf"{go}next (?:workspace|desktop)"):
        return WmAction("workspace_rel", 1)
    if said(rf"{go}(?:previous|prev|last) (?:workspace|desktop)"):
        return WmAction("workspace_rel", -1)
    m = said(rf"{go}(?:workspace|desktop) (\d+)")
    if m:
        return WmAction("workspace", int(m.group(1)))

    return None
