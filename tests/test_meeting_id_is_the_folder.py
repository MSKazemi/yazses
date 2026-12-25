"""A listed meeting id is the folder every ``meeting`` command will open."""
from __future__ import annotations

import pytest

from yazses.config import MeetingConfig
from yazses.meeting import store
from yazses.meeting.recover import recovery_refusal


@pytest.mark.parametrize("recorded", ["20260101-120000", "../elsewhere", "", 7])
def test_listed_id_is_the_folder_name(tmp_path, recorded):
    cfg = MeetingConfig(output_dir=str(tmp_path))
    d = store.new_meeting(cfg, "standup")
    store.write_meta(d, {"id": recorded, "status": "done"})

    (listed,) = store.list_meetings(cfg)

    assert listed["id"] == "standup"
    assert listed["dir"] == str(d)


def test_stale_recorded_id_is_not_repeated_after_an_edit_or_a_refusal(tmp_path):
    d = store.new_meeting(MeetingConfig(output_dir=str(tmp_path)), "standup")
    store.write_meta(d, {"id": "old-name", "status": "done"})

    store.record_edit(d, {"has_notes": True})

    assert store.read_meta(d)["id"] == "standup"
    reason = recovery_refusal(d, {"id": "old-name", "status": "done"})
    assert "Meeting standup " in reason
