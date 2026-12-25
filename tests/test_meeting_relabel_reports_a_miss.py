"""`meeting relabel --rename` for a speaker who is not there must say so."""
from __future__ import annotations

import json

from typer.testing import CliRunner

from yazses import cli

runner = CliRunner()


def test_an_unknown_rename_is_reported(tmp_path, monkeypatch):
    words = [{"start": 0.0, "end": 1.0, "text": "hello", "speaker": "speaker_0"}]
    (tmp_path / "transcript.json").write_text(json.dumps({
        "diarized": True,
        "speakers": {"speaker_0": "Speaker 1"},
        "text": "hello",
        "words": words,
        "utterances": words,
    }), encoding="utf-8")
    monkeypatch.setattr(cli, "_meeting_dir", lambda _mid: tmp_path)

    result = runner.invoke(cli.app, ["meeting", "relabel", "m", "--rename", "speaker_9=Bob"])

    assert result.exit_code == 0, result.output
    assert "speaker_9 matched no speaker" in result.output
    assert "it has speaker_0" in result.output
