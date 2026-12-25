"""A participant name must make one plain file, on Windows as much as anywhere (pure)."""
from __future__ import annotations

import ntpath
from types import SimpleNamespace

import pytest

from yazses.meeting.participants import participant_path, participant_stem

_DIR = "C:\\data\\participants"


@pytest.mark.parametrize(
    "name",
    ["D:x", "C:x", "bob:x", "CON", "nul", "com1.smith", "Aux .b", 'a<b>c|d?e*f"g', "a\tb\nc"],
)
def test_the_file_stays_a_plain_file_in_the_folder(name):
    filename = participant_stem(name) + ".vp"

    assert ntpath.dirname(ntpath.join(_DIR, filename)) == _DIR
    assert not set(filename) & set('<>:"/\\|?*')
    assert all(ord(c) >= 32 for c in filename)
    assert filename.split(".")[0].rstrip().upper() not in {"CON", "NUL", "COM1", "AUX"}


@pytest.mark.parametrize("name", ["x" * 400, "é" * 400])
def test_a_very_long_name_still_fits_a_filename(name):
    assert len(participant_stem(name).encode("utf-8")) <= 180


@pytest.mark.parametrize("name", ["Alice", "Dr. O'Neil", "محسن", "Connor", "console"])
def test_ordinary_names_are_unchanged(name):
    assert participant_stem(name) == name


@pytest.mark.parametrize("asked", ["Dr: X", "dr: x"])
def test_a_profile_enrolled_under_the_old_rule_is_still_found(tmp_path, monkeypatch, asked):
    # Listing is faked: Windows could not have created this file.
    old = tmp_path / "Dr: X.vp"
    monkeypatch.setattr(type(tmp_path), "glob", lambda self, pattern: iter([old]))

    assert participant_path(asked, SimpleNamespace(participants_dir=str(tmp_path))) == old
