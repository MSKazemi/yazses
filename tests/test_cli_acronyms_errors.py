"""`yazses acronyms` must not report a removal that did not happen."""
from __future__ import annotations

from typer.testing import CliRunner

from yazses import cli


def test_removing_an_unknown_acronym_fails_and_writes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "acronyms.json"
    monkeypatch.setattr(cli, "_acronyms_path", lambda: path)

    result = CliRunner().invoke(cli.app, ["acronyms", "remove", "NOPE"])

    assert result.exit_code == 1
    assert "nothing was removed" in result.output
    assert not path.exists()


def test_a_blank_acronym_is_explained(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_acronyms_path", lambda: tmp_path / "acronyms.json")

    result = CliRunner().invoke(cli.app, ["acronyms", "add", "-", "x"])

    assert result.exit_code == 1
    assert "Nothing was saved" in result.output
