"""Aggregate semantic-coverage record for the field study (EYE-GROUND-004, #444).

Phase P3 of ``design/specs/eye-grounded-targets.md`` asks what a platform's accessibility
tree actually exposes before anyone promises exact-element grounding. This module turns
one walk's :class:`SemanticCandidate` copies into the numbers that study records, and is
the whole of the report format: ``scripts/measure_semantic_coverage.py`` is the Linux
collector.

**Only counts and closed vocabularies leave this module.** A label, an entity id, an
action name, a window title and a coordinate are never copied into the report. A role is
copied only when it is one of :data:`KNOWN_ROLES`, because a toolkit role string can be
supplied by the application; everything else is counted as :data:`OTHER_ROLE`.

**No default region size.** How large the gaze error envelope is, in pixels, is the thing
the programme has not measured, so the caller states it or gets no per-region figure.

Pure: no platform import, no clock, no I/O.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from yazses.grounding.contracts import Rect, SemanticCandidate

#: Bumped whenever a field changes meaning, so two reports are never summed by mistake.
SCHEMA = "yazses.grounding.coverage/1"

#: The environments #444 asks for, and its application classes.
ENVIRONMENTS = ("linux-x11", "gnome-wayland", "kde-wayland", "macos", "windows")
APP_CLASSES = ("terminal", "browser", "editor", "settings", "file-manager", "form")

#: Standard toolkit role names that may be named in a report.
KNOWN_ROLES = frozenset({
    "alert", "button", "canvas", "check box", "check menu item", "combo box", "dialog",
    "document frame", "document web", "entry", "filler", "frame", "heading", "icon",
    "image", "label", "link", "list", "list item", "menu", "menu bar", "menu item",
    "page tab", "page tab list", "panel", "paragraph", "password text", "push button",
    "radio button", "radio menu item", "scroll bar", "section", "separator", "slider",
    "spin button", "split pane", "status bar", "table", "table cell",
    "table column header", "table row header", "terminal", "text", "toggle button",
    "tool bar", "tool tip", "tree", "tree item", "tree table", "window",
})
OTHER_ROLE = "other"

_VERSION = re.compile(r"[0-9][0-9A-Za-z.+~-]{0,31}")


def _has_area(rect: Rect | None) -> bool:
    return rect is not None and rect.width > 0 and rect.height > 0


def _region_histogram(boxes: Sequence[Rect], region_px: float) -> dict[str, int]:
    """For a *region_px* square centred on each box: how many boxes it touches.

    Keys are the candidate count (as text, for JSON), values the number of targets that
    saw that count. ``"1"`` is the only unambiguous case.
    """
    seen: Counter[int] = Counter()
    for box in boxes:
        centre = box.center
        region = Rect(centre.x - region_px / 2, centre.y - region_px / 2,
                      region_px, region_px)
        seen[sum(1 for other in boxes if region.intersects(other))] += 1
    return {str(count): seen[count] for count in sorted(seen)}


def summarise(
    candidates: Sequence[SemanticCandidate],
    *,
    environment: str,
    app_class: str,
    nodes_read: int,
    stopped: str | None,
    focus_action: str,
    region_px: float | None = None,
    eligible_targets: int | None = None,
    app_version: str | None = None,
) -> dict[str, Any]:
    """The report for one window. Raises ``ValueError`` on a value outside the format.

    *Actionable* means an action other than *focus_action*: nearly everything can take
    focus, so counting that would call a plain text box a control. *eligible_targets* is
    what the human tester counted on screen, the denominator no tree can supply.
    """
    if environment not in ENVIRONMENTS:
        raise ValueError(f"environment must be one of {', '.join(ENVIRONMENTS)}")
    if app_class not in APP_CLASSES:
        raise ValueError(f"app_class must be one of {', '.join(APP_CLASSES)}")
    if app_version is not None and not _VERSION.fullmatch(app_version):
        raise ValueError("app_version must be a version number, e.g. 128.0.3")
    if eligible_targets is not None and eligible_targets < 0:
        raise ValueError("eligible_targets must be >= 0")
    if region_px is not None and not (math.isfinite(region_px) and region_px > 0):
        raise ValueError("region_px must be a positive number")

    actionable = [c for c in candidates if any(a != focus_action for a in c.actions)]
    boxed = [c for c in actionable if _has_area(c.bounds)]
    boxes = [c.bounds for c in boxed if c.bounds is not None]
    places = Counter((c.role, c.bounds) for c in boxed)
    roles = Counter(
        role if role in KNOWN_ROLES else OTHER_ROLE
        for role in (c.role.strip().lower() for c in candidates)
    )
    return {
        "schema": SCHEMA,
        "environment": environment,
        "app_class": app_class,
        "app_version": app_version,
        "eligible_targets": eligible_targets,
        "nodes_read": nodes_read,
        # Set when the walk hit a bound: every count below is then a lower limit.
        "stopped": stopped,
        "labelled_nodes": len(candidates),
        "nodes_with_bounds": sum(1 for c in candidates if _has_area(c.bounds)),
        "actionable_nodes": len(actionable),
        "actionable_with_bounds": len(boxed),
        # Same role on the same rectangle: indistinguishable to a pointing signal.
        "duplicate_actionable_nodes": sum(n - 1 for n in places.values()),
        "roles": dict(sorted(roles.items())),
        "region_px": region_px,
        "candidates_per_region": (
            None if region_px is None else _region_histogram(boxes, region_px)
        ),
    }


__all__ = [
    "APP_CLASSES",
    "ENVIRONMENTS",
    "KNOWN_ROLES",
    "OTHER_ROLE",
    "SCHEMA",
    "summarise",
]
