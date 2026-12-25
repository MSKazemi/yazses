#!/usr/bin/env python3
"""Count what AT-SPI exposes for one window, for the coverage study (#444).

A human runs this on a real Linux desktop, with test content that holds nothing private::

    python3 scripts/measure_semantic_coverage.py --environment gnome-wayland \
        --app-class browser --eligible 24 --region-px 200

It waits ``--delay`` seconds (switch to the window under test), reads the active window
once, and prints the aggregate report of ``src/yazses/grounding/coverage.py``: counts and
standard role names, never a label, a title or a coordinate. Nothing is sent anywhere.

``pyatspi`` comes from the distribution, so use an interpreter that can see it (the
system ``python3``, or a venv made with ``--system-site-packages``).

``--eligible`` is the number of controls you can see and would want to point at.
``--region-px`` is the side of the square standing for gaze error; there is no default.

Exit codes: 0 report written, 1 no active window found, 2 bad input or no AT-SPI.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from yazses.grounding.contracts import (  # noqa: E402
    CoordinateSpace,
    Rect,
    SemanticCandidate,
)
from yazses.grounding.coverage import APP_CLASSES, summarise  # noqa: E402
from yazses.grounding.treewalk import TreeLimits, walk  # noqa: E402
from yazses.platform.linux.accessibility import INSTALL_HINT  # noqa: E402
from yazses.platform.linux.atspi_tree import (  # noqa: E402
    FOCUS_ACTION,
    PyatspiOps,
    _active_window,
)

LINUX_ENVIRONMENTS = ("linux-x11", "gnome-wayland", "kde-wayland")

#: Positions inside the window: Wayland does not tell a client where its window is, and
#: overlap between controls needs only their positions relative to each other.
_SPACE = CoordinateSpace("window")

#: A toolkit that has no geometry reports sentinels such as INT_MIN.
_MAX_COORDINATE = 1_000_000


def with_bounds(candidate: SemanticCandidate, node: Any, mod: Any) -> SemanticCandidate:
    """*candidate* with its rectangle, or unchanged when the node will not give one."""
    try:
        box = node.queryComponent().getExtents(getattr(mod, "WINDOW_COORDS", 1))
        values = (box.x, box.y, box.width, box.height)
        if any(abs(v) > _MAX_COORDINATE for v in values) or box.width <= 0 or box.height <= 0:
            return candidate
        return dataclasses.replace(candidate, space=_SPACE, bounds=Rect(*values))
    except Exception:
        return candidate


def main(
    argv: list[str] | None = None,
    *,
    atspi: Any = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--environment", required=True, choices=LINUX_ENVIRONMENTS)
    parser.add_argument("--app-class", required=True, choices=APP_CLASSES)
    parser.add_argument("--app-version", help="version number of the application")
    parser.add_argument("--eligible", type=int, help="controls you counted on screen")
    parser.add_argument("--region-px", type=float, help="side of the gaze-error square")
    parser.add_argument("--delay", type=float, default=5.0, help="seconds before reading")
    parser.add_argument("--out", type=Path, help="write the report here instead of stdout")
    args = parser.parse_args(argv)

    if atspi is None:
        try:
            import pyatspi as atspi
        except Exception:
            print(f"AT-SPI bindings not available ({INSTALL_HINT})", file=sys.stderr)
            return 2

    print(f"Switch to the window under test ({args.delay:g} s)...", file=sys.stderr)
    sleep(max(args.delay, 0.0))
    root = _active_window(atspi)
    if root is None:
        print("No active window found on the accessibility bus.", file=sys.stderr)
        return 1

    # Far wider bounds than the daemon's: a study wants the whole window, not a burst's worth.
    result = walk(
        root,
        PyatspiOps(atspi),
        # A depth cut is not reported in `stopped`, so only the node count may bound it.
        TreeLimits(max_nodes=5000, max_depth=5000, budget_s=10.0),
        clock=time.monotonic,
        captured_at_s=time.monotonic(),
    )
    candidates = [
        with_bounds(c, result.handles[c.entity_id], atspi) for c in result.candidates
    ]
    try:
        report = summarise(
            candidates,
            environment=args.environment,
            app_class=args.app_class,
            app_version=args.app_version,
            eligible_targets=args.eligible,
            region_px=args.region_px,
            nodes_read=result.visited,
            stopped=result.stopped,
            focus_action=FOCUS_ACTION,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, indent=2) + "\n"
    if args.out is None:
        sys.stdout.write(text)
    else:
        args.out.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
