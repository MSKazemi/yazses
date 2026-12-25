"""A command must not report a setting saved into a config.toml the loader discards."""
from __future__ import annotations

import types

import pytest
from typer.testing import CliRunner

from yazses import cli

BROKEN = "[stt]\nmodel = \n"


@pytest.mark.parametrize(
    "args",
    [
        ["hotkey", "set", "right_ctrl"],
        ["hotkey", "command", "off"],
        ["audio", "use", "--clear"],
        ["features", "disable", "staged"],
        ["camera", "use", "--clear"],
    ],
)
def test_unreadable_config_is_refused_and_left_alone(tmp_path, monkeypatch, args):
    config = tmp_path / "config.toml"
    config.write_text(BROKEN, encoding="utf-8")
    platform = types.SimpleNamespace(
        paths=types.SimpleNamespace(config_file=config), default_hotkey="right_alt"
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)

    result = CliRunner().invoke(cli.app, args)

    assert result.exit_code == 1, result.output
    assert "Nothing was changed" in result.output
    assert config.read_text(encoding="utf-8") == BROKEN
