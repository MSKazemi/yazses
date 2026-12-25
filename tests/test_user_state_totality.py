"""Damaged or hand-edited state files are read as absent or default, never raised."""
import json

import pytest

from yazses.facegesture.calibration import load_baselines
from yazses.facegesture.levels import load_levels
from yazses.meeting.store import read_meta, read_quality
from yazses.outline.store import load_outline
from yazses.outline.tree import render
from yazses.srscap.store import review_card

_DEEP = "[" * 100_000 + "]" * 100_000


@pytest.mark.parametrize("loader", [load_levels, load_baselines])
def test_deeply_nested_json_is_no_calibration(tmp_path, loader):
    path = tmp_path / "f.json"
    path.write_text(_DEEP, encoding="utf-8")
    assert loader(path) == {}


@pytest.mark.parametrize("name,loader", [("meeting.json", read_meta), ("quality.json", read_quality)])
def test_deeply_nested_json_is_an_unreadable_meeting_file(tmp_path, name, loader):
    (tmp_path / name).write_text(_DEEP, encoding="utf-8")
    assert loader(tmp_path) == {}


def test_level_too_large_for_a_float_is_skipped(tmp_path):
    path = tmp_path / "f.json"
    entry = {"gesture": "jaw_open", "kind": "active", "level": 10**400, "peak": 1, "samples": 5}
    path.write_text(json.dumps({"levels": [entry]}), encoding="utf-8")
    assert load_levels(path) == {}


@pytest.mark.parametrize("bad", ["x", None, [], 1e400, float("nan"), -1, 10**400])
@pytest.mark.parametrize("key", ["reps", "interval", "ease"])
def test_review_survives_a_bad_schedule_value(tmp_path, key, bad):
    path = tmp_path / "srscap.json"
    path.write_text(json.dumps([{"front": "a", "back": "b", key: bad}]), encoding="utf-8")
    assert review_card(path, 0, 5)["interval"] >= 1


@pytest.mark.parametrize("level,expected", [(10**12, 64), (-3, 0)])
def test_outline_level_is_bounded(tmp_path, level, expected):
    path = tmp_path / "outline.json"
    path.write_text(json.dumps({"items": [{"text": "a", "level": level}]}), encoding="utf-8")
    state = load_outline(path)
    assert state["items"][0].level == expected
    render(state)
