"""Regression: shutdown must not drop a dictation another thread is still typing.

The command key, the toggle and auto-stop watchers, the recording cap and the switch
sources transcribe and type on daemon threads (on Windows every hold does). `_shutdown`
waited for none of them, so the process exited with the burst half done. Synthetic: the
"dictation" is a thread inside the daemon's own in-flight tracker.
"""
from __future__ import annotations

import threading
import time

import pytest

import yazses.core.daemon as daemon_module
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.core.inflight import InFlight
from yazses.platform import get_platform

# The daemon and CLI here must not reach the real user directories.
pytestmark = pytest.mark.usefixtures("sandbox_paths")


def _burst(tracker: InFlight, release: threading.Event, done: list[str]) -> threading.Thread:
    """A thread that is 'transcribing' until `release` is set."""
    entered = threading.Event()

    def work() -> None:
        with tracker.track():
            entered.set()
            release.wait(5)
            done.append("typed")

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    assert entered.wait(5)
    return thread


@pytest.fixture
def daemon(mocker):
    d = Daemon(config=Config(), platform=get_platform())
    # The real lifecycle backend would delete the running daemon's pid file.
    mocker.patch.object(d._platform.lifecycle, "clear_pid")
    return d


def test_nothing_in_flight_returns_at_once():
    started = time.monotonic()
    assert InFlight().wait_idle(30) is True
    assert time.monotonic() - started < 1


def test_the_callers_own_work_is_not_waited_for():
    tracker = InFlight()
    with tracker.track():
        assert tracker.wait_idle(30) is True


def test_a_wait_is_bounded():
    tracker, release = InFlight(), threading.Event()
    thread = _burst(tracker, release, [])
    assert tracker.wait_idle(0.05) is False
    release.set()
    thread.join(5)


def test_a_burst_queued_behind_the_first_is_waited_for():
    tracker = InFlight()
    done: list[str] = []
    first = threading.Event()

    def worker() -> None:
        with tracker.track():
            first.wait(5)
        time.sleep(0.02)  # picking up the next queued callback
        with tracker.track():
            time.sleep(0.05)
            done.append("second")

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    while not tracker._active:
        time.sleep(0.001)
    threading.Timer(0.05, first.set).start()
    assert tracker.wait_idle(5, settle=1.0) is True
    assert done == ["second"]
    thread.join(5)


def test_shutdown_waits_before_closing_what_the_burst_uses(daemon, mocker):
    release, done, order = threading.Event(), [], []
    corpus = mocker.MagicMock()
    corpus.stop.side_effect = lambda: order.append(list(done))
    daemon._corpus = corpus
    thread = _burst(daemon._bursts_in_flight(), release, done)
    threading.Timer(0.1, release.set).start()
    daemon._shutdown()
    assert order == [["typed"]]
    thread.join(5)


def test_shutdown_gives_up_on_a_stuck_burst(daemon, mocker, monkeypatch):
    monkeypatch.setattr(daemon_module, "_INFLIGHT_WAIT_S", 0.05)
    release = threading.Event()
    lock = mocker.MagicMock()
    daemon._instance_lock = lock
    thread = _burst(daemon._bursts_in_flight(), release, [])
    daemon._shutdown()
    lock.release.assert_called_once()
    release.set()
    thread.join(5)


def test_the_hold_end_handler_is_tracked(daemon, mocker):
    """A release on another thread is visible to shutdown while it runs."""
    inside, release = threading.Event(), threading.Event()

    def autostop_defer() -> bool:
        inside.set()
        release.wait(5)
        return True  # end the handler here: the tracking is what is under test

    daemon._autostop = mocker.MagicMock()
    mocker.patch.object(daemon, "_autostop_defer_end", side_effect=autostop_defer)
    thread = threading.Thread(target=daemon._on_hold_end, daemon=True)
    thread.start()
    assert inside.wait(5)
    assert daemon._bursts_in_flight().wait_idle(0.05) is False
    release.set()
    assert daemon._bursts_in_flight().wait_idle(5) is True
    thread.join(5)


def test_no_recording_starts_once_shutdown_has_begun(daemon, mocker):
    daemon._recorder = mocker.MagicMock()
    daemon._earcon = mocker.MagicMock()
    daemon._stop_event.set()
    daemon._on_hold_start(0)
    daemon._recorder.start.assert_not_called()
    daemon._earcon.play.assert_not_called()


def test_restart_lets_the_old_daemon_exit_before_force_killing_it(tmp_path, monkeypatch):
    """A kill one second after the stop request cut the dictation being typed."""
    from yazses import cli

    order: list[str] = []
    monkeypatch.setattr(cli, "_systemd_managed", lambda: False)
    monkeypatch.setattr(cli, "_force_kill_signal", lambda: "kill")
    monkeypatch.setattr(cli, "_kill_yazses_daemons", lambda sig: order.append(
        "force" if sig == "kill" else "term"))
    monkeypatch.setattr(cli, "_wait_for_daemon_exit", lambda _pid, **_kw: order.append("wait") or True)
    monkeypatch.setattr(cli, "_spawn_daemon", lambda _plat: order.append("spawn"))
    monkeypatch.setattr("time.sleep", lambda _s: None)

    class _Lifecycle:
        def read_pid(self):
            return 4242

        def stop_daemon(self, pid):
            order.append("stop")

        def clear_pid(self):
            pass

    class _Platform:
        lifecycle = _Lifecycle()
        paths = type("P", (), {"data_dir": tmp_path})()

    cli._restart_daemon(_Platform())
    assert order == ["stop", "term", "wait", "force", "spawn"]
