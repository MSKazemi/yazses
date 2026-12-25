"""A tray restart that is refused or fails is shown, not sent to DEVNULL."""

from __future__ import annotations

import io
import subprocess
import threading
from pathlib import Path

import pytest

from yazses import cli
from yazses.tray import app as tray_app
from yazses.tray import fix as tray_fix
from yazses.tray.controller import TrayController

_REFUSAL = (
    "A meeting is still being written up — diarization and the notes are running.\n"
    "Restarting now loses them.\n"
)


class _Process:
    def __init__(self, code: int) -> None:
        self.code = code
        self.waited = threading.Event()

    def wait(self) -> int:
        self.waited.set()
        return self.code

    def poll(self) -> int:
        return self.code


class _Launcher:
    def __init__(self, code: int, errors: str = "") -> None:
        self.process = _Process(code)
        self._errors = errors

    def __call__(self, argv, **options):
        options["stderr"].write(self._errors.encode("utf-8"))
        return self.process


def _join_watchers() -> None:
    for thread in threading.enumerate():
        if thread.name == "tray-restart":
            thread.join(5.0)


@pytest.mark.parametrize("via", ["controller", "fix"])
def test_a_refused_restart_is_reported_with_the_clis_words(via):
    shown: list[tuple[str, str]] = []
    launcher = _Launcher(1, "ACTION NEEDED\n    sudo usermod\n" + _REFUSAL)

    def report(title: str, body: str) -> None:
        shown.append((title, body))

    if via == "controller":
        assert TrayController(None, launcher=launcher).restart(report) is True
    else:
        tray_fix.run_fix_action(tray_fix.RESTART, launcher=launcher, report=report)
    _join_watchers()

    ((title, body),) = shown
    assert title == "YazSes"
    assert body.splitlines()[:2] == [
        "YazSes did not restart.",
        _REFUSAL.splitlines()[0],
    ]
    assert "usermod" not in body


def test_a_successful_restart_is_reaped_and_says_nothing_more():
    shown: list[tuple[str, str]] = []
    launcher = _Launcher(0, "a warning\n")

    tray_fix.restart_daemon(launcher, lambda t, b: shown.append((t, b)))
    _join_watchers()

    assert launcher.process.waited.is_set()
    assert shown == []


def test_the_click_does_not_wait_for_the_restart():
    release = threading.Event()
    shown = threading.Event()

    class _Slow(_Process):
        def wait(self) -> int:
            release.wait(5.0)
            return 1

    result = tray_fix.restart_daemon(
        lambda argv, **options: _Slow(1), lambda t, b: shown.set()
    )

    assert result == {"ok": True}
    assert not shown.is_set()
    release.set()
    assert shown.wait(5.0)


def test_a_silent_failure_names_the_exit_code():
    _title, body = tray_fix.restart_failure(2, "")
    assert "Exit code 2" in body and "yazses restart" in body


def test_unrecognised_output_keeps_its_last_lines():
    _title, body = tray_fix.restart_failure(1, "one\ntwo\nthree\nValueError: boom\n")
    assert body.splitlines()[1:] == ["two", "three", "ValueError: boom"]


def test_the_recognised_openings_are_the_clis_own():
    source = Path(cli.__file__).read_text(encoding="utf-8")
    for opening in tray_fix._FAILURE_OPENINGS:
        assert opening in source


def test_a_launch_that_fails_closes_the_error_file():
    files: list[io.IOBase] = []

    def _boom(argv, **options):
        files.append(options["stderr"])
        raise OSError("no such file")

    result = tray_fix.restart_daemon(_boom, lambda t, b: None)

    assert not result["ok"] and files[0].closed


def test_the_stale_daemon_restart_reports_a_refusal(monkeypatch, tmp_path):
    shown: list[tuple[str, str]] = []
    launcher = _Launcher(1, _REFUSAL)
    monkeypatch.setattr(subprocess, "Popen", launcher)
    replacer = tray_app.StaleDaemonReplacer(
        tmp_path,
        mine="2.53.0",
        command=lambda: ["yazses", "restart"],
        notify=lambda title, body: shown.append((title, body)),
    )

    assert replacer.check({"state": "idle", "version": "2.43.1"}) == "older"
    _join_watchers()

    assert any("YazSes did not restart." in body for _title, body in shown)
