"""The coverage record of #444: counts only, and no invented region size."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from yazses.grounding.contracts import (
    CoordinateSpace,
    Rect,
    SemanticCandidate,
    SemanticSourceKind,
)
from yazses.grounding.coverage import summarise

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "measure_semantic_coverage.py"


def _collector():
    spec = importlib.util.spec_from_file_location("measure_semantic_coverage", _SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candidate(i: int, *, role="push button", actions=("click",), bounds=None):
    return SemanticCandidate(
        source=SemanticSourceKind.ACCESSIBILITY,
        entity_id=f"n{i}",
        role=role,
        captured_at_s=0.0,
        confidence=1.0,
        label=f"secret label {i}",
        actions=actions,
        space=CoordinateSpace("window") if bounds else None,
        bounds=bounds,
    )


def _summarise(candidates, **kwargs):
    return summarise(
        candidates, environment="linux-x11", app_class="form",
        nodes_read=len(candidates), stopped=None, focus_action="focus", **kwargs,
    )


def test_counts_bounds_actions_and_duplicates():
    box = Rect(0, 0, 40, 20)
    report = _summarise([
        _candidate(0, bounds=box),
        _candidate(1, bounds=box),
        _candidate(2),
        _candidate(3, role="label", actions=("focus",), bounds=Rect(0, 100, 40, 20)),
    ])
    assert report["labelled_nodes"] == 4
    assert report["nodes_with_bounds"] == 3
    assert report["actionable_nodes"] == 3
    assert report["actionable_with_bounds"] == 2
    assert report["duplicate_actionable_nodes"] == 1
    assert report["candidates_per_region"] is None


def test_region_histogram_counts_neighbours():
    report = _summarise(
        [
            _candidate(0, bounds=Rect(0, 0, 20, 20)),
            _candidate(1, bounds=Rect(30, 0, 20, 20)),
            _candidate(2, bounds=Rect(500, 500, 20, 20)),
        ],
        region_px=60,
    )
    assert report["candidates_per_region"] == {"1": 1, "2": 2}


def test_no_user_text_reaches_the_report():
    report = _summarise([_candidate(0, role="secret role", actions=("secret action",))])
    assert "secret" not in json.dumps(report)
    assert report["roles"] == {"other": 1}


@pytest.mark.parametrize("bad", [
    {"region_px": 0}, {"region_px": float("nan")}, {"eligible_targets": -1},
    {"app_version": "My private document"},
])
def test_refuses_values_outside_the_format(bad):
    with pytest.raises(ValueError):
        _summarise([], **bad)


class _State:
    def __init__(self, *flags):
        self._flags = set(flags)

    def contains(self, flag):
        return flag in self._flags


class _Node:
    def __init__(self, name, role, children=(), flags=("showing",), box=None):
        self.name = name
        self._role = role
        self._children = list(children)
        self._flags = flags
        self._box = box
        self.childCount = len(self._children)

    def getState(self):
        return _State(*self._flags)

    def getRoleName(self):
        return self._role

    def getChildAtIndex(self, i):
        return self._children[i]

    def queryAction(self):
        if self._role != "push button":
            raise NotImplementedError
        return SimpleNamespace(nActions=1, getName=lambda i: "click")

    def queryComponent(self):
        if self._box is None:
            raise NotImplementedError
        x, y, w, h = self._box
        box = SimpleNamespace(x=x, y=y, width=w, height=h)
        return SimpleNamespace(getExtents=lambda coords: box)


def _desktop(window):
    app = _Node("app", "application", [window])
    return SimpleNamespace(
        STATE_SHOWING="showing",
        STATE_ACTIVE="active",
        Registry=SimpleNamespace(getDesktop=lambda i: _Node("", "desktop", [app])),
    )


def test_collector_reads_the_active_window(capsys):
    window = _Node(
        "Private title", "frame",
        [
            _Node("Save", "push button", box=(0, 0, 40, 20)),
            _Node("Gone", "push button", box=(-2147483648, -2147483648, 1, 1)),
        ],
        flags=("showing", "active"),
    )
    code = _collector().main(
        ["--environment", "linux-x11", "--app-class", "form", "--delay", "0"],
        atspi=_desktop(window), sleep=lambda s: None,
    )
    assert code == 0
    out = capsys.readouterr().out
    report = json.loads(out)
    assert report["actionable_nodes"] == 2
    assert report["actionable_with_bounds"] == 1
    assert "Private title" not in out and "Save" not in out


def test_collector_reads_below_the_daemons_depth_bound(capsys):
    node = _Node("Deep", "push button")
    for _ in range(60):  # web content nests this far
        node = _Node("", "section", [node])
    window = _Node("w", "frame", [node], flags=("showing", "active"))
    code = _collector().main(
        ["--environment", "linux-x11", "--app-class", "browser", "--delay", "0"],
        atspi=_desktop(window), sleep=lambda s: None,
    )
    assert code == 0
    assert json.loads(capsys.readouterr().out)["actionable_nodes"] == 1


def test_collector_says_when_there_is_no_window():
    code = _collector().main(
        ["--environment", "linux-x11", "--app-class", "form", "--delay", "0"],
        atspi=_desktop(_Node("", "frame")), sleep=lambda s: None,
    )
    assert code == 1
