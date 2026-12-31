"""`meeting stop` names the folder the results really land in, on every OS.

The "daemon did not answer in time" branch printed the Linux data directory, which does
not exist on Windows or macOS, and ignored `[meeting] output_dir` everywhere.
"""
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import yazses.cli as cli
from yazses.ipc.client import IpcUnreachableError


def _busy_platform(tmp_path):
    def _call(*_a, **_k):
        raise IpcUnreachableError("timed out")

    return SimpleNamespace(
        paths=SimpleNamespace(
            ipc_socket=tmp_path / "sock",
            config_file=tmp_path / "config.toml",
            # The shape of the macOS data directory.
            data_dir=tmp_path / "Library" / "Application Support" / "yazses",
        ),
        ipc_client_factory=lambda _s: SimpleNamespace(call=_call),
        lifecycle=SimpleNamespace(is_running=lambda: True),
    )


@pytest.mark.parametrize("override", [None, "elsewhere"])
def test_busy_stop_names_the_real_meetings_folder(tmp_path, monkeypatch, override):
    platform = _busy_platform(tmp_path)
    expected = platform.paths.data_dir / "meetings"
    if override:
        expected = tmp_path / override
        platform.paths.config_file.write_text(
            f"[meeting]\noutput_dir = '{expected.as_posix()}'\n", encoding="utf-8"
        )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    monkeypatch.setattr("yazses.platform.get_platform", lambda: platform)

    result = CliRunner().invoke(cli.app, ["meeting", "stop"])

    assert result.exit_code == 0, result.output
    assert f"Results land in: {expected}" in result.output
    assert "~/.local/share" not in result.output
