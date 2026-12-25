"""A write that fails part way must leave the previous file in place."""
from __future__ import annotations

import os

import pytest

from yazses.acronyms import store as acronyms
from yazses.learning import analysis
from yazses.wordgoal import store as wordgoal


class _FewShots:
    target = "few_shots"
    examples = ["new"]


@pytest.mark.parametrize(
    ("body", "save"),
    [
        ('{"API": "x"}\n', lambda p: acronyms.add_entry(p, "CPU", "y")),
        ('{"count": 5, "goal": 9}\n', lambda p: wordgoal.save_state(p, count=6, goal=9)),
        ("# old\n", lambda p: analysis.apply_proposal(_FewShots(), p, p)),
    ],
    ids=["acronyms", "wordgoal", "few_shots"],
)
def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch, body, save):
    path = tmp_path / "store"
    path.write_text(body, encoding="utf-8")

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        save(path)
    assert path.read_text(encoding="utf-8") == body
    assert list(tmp_path.iterdir()) == [path]
