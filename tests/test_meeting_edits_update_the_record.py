"""Post-hoc commands must update what `meeting list` and `summary` read."""
from __future__ import annotations

import json

from yazses.meeting import store


def _meeting(d):
    words = [
        {"start": 0.0, "end": 1.0, "text": "hello", "speaker": "speaker_0"},
        {"start": 1.0, "end": 2.0, "text": "there", "speaker": "speaker_1"},
    ]
    (d / "transcript.json").write_text(json.dumps({
        "diarized": True,
        "speakers": {"speaker_0": "Speaker 1", "speaker_1": "Speaker 2"},
        "text": "hello there",
        "words": words,
        "utterances": words,
    }), encoding="utf-8")
    store.write_meta(d, {
        "id": "m", "diarized": True, "num_speakers": 2,
        "speakers": ["Speaker 1", "Speaker 2"], "has_notes": False, "status": "done",
    })
    store.write_summary(d, ["Meeting m", "  Speakers: Speaker 1, Speaker 2"])
    return d


def test_relabel_updates_the_metadata_and_summary(tmp_path):
    d = _meeting(tmp_path)

    store.relabel(d, merges={"speaker_1": "speaker_0"}, renames={"speaker_0": "Alice"})

    meta = store.read_meta(d)
    assert (meta["num_speakers"], meta["speakers"]) == (1, ["Alice"])
    summary = (d / "summary.md").read_text(encoding="utf-8")
    assert "Speakers: Alice" in summary
    assert "Speaker 2" not in summary


def test_recording_new_notes_lists_them_in_the_summary(tmp_path):
    d = _meeting(tmp_path)

    store.record_edit(d, {"has_notes": True})

    assert store.read_meta(d)["has_notes"] is True
    assert "notes.md" in (d / "summary.md").read_text(encoding="utf-8")
