"""`hotkey set` must not take the command key: the daemon would switch command mode off."""
from __future__ import annotations

import types

import pytest
from typer.testing import CliRunner

from yazses import cli


@pytest.mark.parametrize("key", ["right_ctrl", "auto"])
def test_dictation_key_cannot_be_the_command_key(tmp_path, monkeypatch, key):
    config = tmp_path / "config.toml"
    original = '[hotkey]\nkey = "right_alt"\ncommand_key = "right_ctrl"\n'
    config.write_text(original, encoding="utf-8")
    platform = types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=config), default_hotkey="right_ctrl"
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)

    result = CliRunner().invoke(cli.app, ["hotkey", "set", key])

    assert result.exit_code == 1, result.output
    assert "command key" in result.output
    assert config.read_text(encoding="utf-8") == original
