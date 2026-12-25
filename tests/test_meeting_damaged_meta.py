"""A damaged meeting.json must not stop the meeting list."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from yazses.meeting import store


@pytest.mark.parametrize("damaged", ["[]", '"x"', "null", "7", "{", ""])
def test_list_survives_a_damaged_meta_file(tmp_path, damaged):
    folder = tmp_path / "20261225-100000"
    folder.mkdir()
    (folder / "meeting.json").write_text(damaged, encoding="utf-8")

    meetings = store.list_meetings(SimpleNamespace(output_dir=str(tmp_path)))

    assert [m["id"] for m in meetings] == ["20261225-100000"]
