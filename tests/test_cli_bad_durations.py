"""A duration that is not positive is refused, not acted on."""

from __future__ import annotations

import pytest
from typer.testing import CliRunner

from yazses import cli

COMMANDS = [
    ["corpus", "forget", "--minutes"],
    ["verify", "--seconds"],
    ["mic-level", "--seconds"],
]


@pytest.mark.parametrize("command", COMMANDS, ids=lambda c: c[0])
@pytest.mark.parametrize("value", ["-5", "0", "nan"])
def test_non_positive_duration_is_a_usage_error(monkeypatch, command, value):
    def fail():
        raise AssertionError("refused input must not reach the platform")

    monkeypatch.setattr(cli, "get_platform", fail)

    result = CliRunner().invoke(cli.app, [*command, value])

    assert result.exit_code == 2, result.output
    assert "not a positive number" in result.output
