"""A `launchctl bootstrap` that fails must not be reported as an enabled autostart."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from yazses.platform.macos import lifecycle as lc


def _lifecycle(tmp_path, monkeypatch, *, bootstrap: int, loaded: int) -> lc.MacosLifecycle:
    def run(cmd, **kwargs):
        code = bootstrap if cmd[1] == "bootstrap" else loaded
        return SimpleNamespace(returncode=code, stdout="", stderr="Bootstrap failed: 5\n")

    monkeypatch.setattr(lc.subprocess, "run", run)
    monkeypatch.setattr(lc.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(lc.Path, "home", lambda: tmp_path)
    return lc.MacosLifecycle(SimpleNamespace(log_dir=tmp_path / "logs"))


def test_a_refused_bootstrap_raises_with_launchctls_reason(tmp_path, monkeypatch):
    lifecycle = _lifecycle(tmp_path, monkeypatch, bootstrap=5, loaded=113)

    with pytest.raises(RuntimeError, match="Bootstrap failed: 5"):
        lifecycle.install_autostart()


@pytest.mark.parametrize(("bootstrap", "loaded"), [(0, 0), (37, 0)])
def test_a_loaded_agent_is_success(tmp_path, monkeypatch, bootstrap, loaded):
    _lifecycle(tmp_path, monkeypatch, bootstrap=bootstrap, loaded=loaded).install_autostart()
