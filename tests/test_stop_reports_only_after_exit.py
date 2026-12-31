"""`yazses stop` says "stopped" only once the daemon process has gone.

SIGTERM returns at once, while the daemon may spend seconds typing the last dictation.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from yazses import cli


@pytest.fixture
def calls(monkeypatch, tmp_path):
    """A stub platform: no real process is signalled or probed."""
    order: list[object] = []
    platform = SimpleNamespace(
        lifecycle=SimpleNamespace(
            read_pid=lambda: 4242,
            is_running=lambda: True,
            stop_daemon=lambda pid: order.append(("stop", pid)),
        ),
        paths=SimpleNamespace(data_dir=tmp_path),
    )
    monkeypatch.setattr(cli, "get_platform", lambda: platform)
    monkeypatch.setattr(cli, "_refuse_while_finalizing", lambda *_a: None)
    monkeypatch.setattr(cli, "_daemon_status_flag", lambda *_a: False)
    return order


@pytest.mark.parametrize("exited", [True, False])
def test_stop_reports_what_the_process_did(calls, monkeypatch, exited):
    def wait(pid, **_kw):
        calls.append(("wait", pid))
        return exited

    monkeypatch.setattr(cli, "_wait_for_daemon_exit", wait)

    result = CliRunner().invoke(cli.app, ["stop"])

    assert result.exit_code == 0, result.output
    assert calls == [("stop", 4242), ("wait", 4242)]
    assert ("YazSes stopped" in result.output) is exited
    assert ("still stopping (process 4242" in result.output) is not exited
