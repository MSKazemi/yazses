"""Settings window: quitting waits for maintenance work; no IPC on the GUI thread."""
from __future__ import annotations

import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from yazses.config import Config  # noqa: E402
from yazses.settingsui.app import SettingsWindow  # noqa: E402
from yazses.settingsui.controller import SettingsController  # noqa: E402
from yazses.settingsui.maintenance_panel import QtRunner  # noqa: E402
from yazses.settingsui.model import build_settings_model  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp):
    controller = SettingsController(Config, lambda *a: None, lambda modules: [])
    win = SettingsWindow(build_settings_model(Config()), controller)
    win._daemon_running = lambda: False  # type: ignore[method-assign]
    win._daemon_status = lambda: None  # type: ignore[method-assign]
    win._level_timer.stop()
    yield win
    win._page_timer.stop()


def _wait(qapp, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_quitting_waits_for_a_running_maintenance_job(window):
    runner = window._maintenance._runner
    assert isinstance(runner, QtRunner)
    done = []

    def work(_progress):
        time.sleep(0.3)
        done.append(True)

    runner.run(work, lambda _line: None, lambda _result: None)
    window._finish_workers()

    assert done == [True]
    assert all(not thread.isRunning() for thread, _task, _relay in runner._live)


def test_the_level_meter_does_not_wait_for_the_daemon_on_the_gui_thread(qapp, window):
    release = threading.Event()
    calls = []

    def stalled():
        calls.append(threading.current_thread())
        release.wait(5)
        return {"audio_level": 0.0, "state": "recording"}

    window._daemon_status = stalled  # type: ignore[method-assign]
    window._level_timer.timeout.emit()
    window._level_timer.timeout.emit()
    assert _wait(qapp, lambda: len(calls) == 1)
    assert calls[0] is not threading.main_thread()

    release.set()
    assert _wait(qapp, lambda: not window._background.running("level"))
    assert len(calls) == 1
    assert window._recording


def test_a_refused_start_leaves_the_overview_button_usable(window, monkeypatch):
    page = window._app_pages["overview"]
    page._action = "start"
    monkeypatch.setattr(page._ctx, "run", lambda *a: False)
    page._act()
    assert page.action_button.isEnabled()
