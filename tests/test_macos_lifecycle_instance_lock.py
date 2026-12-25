"""The macOS lifecycle trusts the daemon's instance lock over a leftover PID file.

A PID file survives a crash or a power cut, and ``yazses restart`` sends SIGTERM to
whatever ``read_pid`` returns. The lock is released by the OS when the daemon dies.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from yazses.platform.macos.lifecycle import MacosLifecycle
from yazses.system import single_instance

pytestmark = pytest.mark.skipif(single_instance.fcntl is None, reason="macOS locks are POSIX flock")


def _lifecycle(tmp_path) -> MacosLifecycle:
    return MacosLifecycle(SimpleNamespace(pid_file=tmp_path / "daemon.pid", data_dir=tmp_path))


def test_a_stale_pid_file_with_a_free_lock_names_no_process(tmp_path) -> None:
    (tmp_path / "daemon.pid").write_text("4242", encoding="utf-8")
    (tmp_path / "daemon.lock").write_text("4242", encoding="utf-8")
    lifecycle = _lifecycle(tmp_path)

    assert lifecycle.read_pid() is None
    assert lifecycle.is_running() is False


def test_a_held_lock_means_running_without_a_pid_file(tmp_path) -> None:
    lock = single_instance.SingleInstanceLock(tmp_path / "daemon.lock")
    assert lock.acquire()
    try:
        lifecycle = _lifecycle(tmp_path)
        assert lifecycle.is_running() is True
        assert lifecycle.read_pid() == single_instance.holder_pid(tmp_path / "daemon.lock")
    finally:
        lock.release()
