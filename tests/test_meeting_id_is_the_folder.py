"""A listed meeting id is the folder every ``meeting`` command will open."""
from __future__ import annotations

import pytest

from yazses.config import MeetingConfig
from yazses.meeting import store


@pytest.mark.parametrize("recorded", ["20260101-120000", "../elsewhere", "", 7])
def test_listed_id_is_the_folder_name(tmp_path, recorded):
    cfg = MeetingConfig(output_dir=str(tmp_path))
    d = store.new_meeting(cfg, "standup")
    store.write_meta(d, {"id": recorded, "status": "done"})

    (listed,) = store.list_meetings(cfg)

    assert listed["id"] == "standup"
    assert listed["dir"] == str(d)
