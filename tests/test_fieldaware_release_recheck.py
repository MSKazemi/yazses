"""The field focused at typing time is judged too, and fieldaware works with no target guard.

Fakes only: injector, detector, AT-SPI tracker. Says nothing about AT-SPI itself.
"""
from __future__ import annotations

import numpy as np
import pytest

from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.inject.streaming import StreamingInjector
from yazses.platform import get_platform

_PASSWORD = "password text"


class _Injector:
    def __init__(self):
        self.typed: list[str] = []
        self.backspaces = 0

    def inject(self, text):
        self.typed.append(text)

    def inject_backspaces(self, count):
        self.backspaces += count


class _Detector:
    def __init__(self, role=""):
        self.role = role

    def get_field_role(self):
        return self.role


def _daemon(start, now):
    cfg = Config()
    cfg.fieldaware.enabled = True
    d = Daemon(config=cfg, platform=get_platform())
    d._state.field_role = start
    d._target_detector = _Detector(now)
    return d


@pytest.mark.parametrize(
    "start, now, refused",
    [
        ("text", _PASSWORD, True),
        ("", _PASSWORD, True),
        (_PASSWORD, "text", True),
        (_PASSWORD, "", True),
        ("text", "", False),
        ("", "", False),
    ],
)
def test_either_the_start_or_the_current_password_field_refuses(start, now, refused):
    d = _daemon(start, now)
    assert (d._fieldaware_shape("hello", {}) is None) is refused


def test_partials_are_not_erased_from_a_password_field():
    d = _daemon("text", "text")
    injector = _Injector()
    stream = StreamingInjector(injector, may_erase=d._may_erase_partials)
    stream.inject_partial("hello ")
    d._ledger.record("earlier words")
    d._target_detector.role = _PASSWORD
    stream.cancel()
    assert injector.backspaces == 0
    assert not d._ledger.last_text()  # "scratch that" would count over the partials


def test_morse_is_not_typed_into_a_password_field():
    d = _daemon("", _PASSWORD)
    d._injector = _Injector()
    d._morse_inject("sos")
    assert d._injector.typed == []


def test_refused_morse_letters_notify_once(monkeypatch):
    d = _daemon("", _PASSWORD)
    notes: list[str] = []
    monkeypatch.setattr(d, "_notify_spoken", notes.append)
    for letter in "sos":
        d._morse_inject(letter)
    assert len(notes) == 1


def test_paced_typing_stops_when_focus_moves_to_a_password_field(monkeypatch):
    d = _daemon("text", "text")

    def _sleep(_seconds):
        d._target_detector.role = _PASSWORD

    monkeypatch.setattr("yazses.core.daemon.time.sleep", _sleep)
    injector = _Injector()
    text = "First clause, then a second one. And a third."
    assert d._inject_paced(text, injector, {}) is False
    assert len(injector.typed) == 1


class _Tracker:
    started = True

    def available(self):
        return self.started

    def start(self):
        return True

    def get_role(self):
        return _PASSWORD


def test_fieldaware_reads_the_role_without_switching_the_target_guard_on(monkeypatch):
    monkeypatch.setattr("yazses.inject.target.AtspiFocusTracker", _Tracker)
    cfg = Config()
    cfg.fieldaware.enabled = True
    cfg.injection.target_guard = "off"
    d = Daemon(config=cfg, platform=get_platform())
    d._role_detector = d._build_role_detector()
    assert d._target_detector is None
    d._detect_target_async()
    assert d._state.field_role == _PASSWORD


def test_without_atspi_it_says_that_passwords_are_not_refused(monkeypatch, caplog):
    monkeypatch.setattr(_Tracker, "started", False)
    monkeypatch.setattr("yazses.inject.target.AtspiFocusTracker", _Tracker)
    d = Daemon(config=Config(), platform=get_platform())
    assert d._build_role_detector() is None
    assert "password fields are NOT refused" in caplog.text


class _Recorder:
    def stop(self):
        return np.full(16000, 0.5, dtype="float32")


class _Engine:
    def transcribe(self, *a, **k):
        return "commit that"


def test_a_refused_spoken_commit_keeps_the_staged_text(monkeypatch):
    monkeypatch.setattr("yazses.system.notify.notify", lambda *a, **k: None)
    d = _daemon(_PASSWORD, _PASSWORD)
    d._config.staged.enabled = True
    d._config.staged.spoken_commit = True
    d._config.filters.disfluency.enabled = False
    d._config.commands.enabled = False
    d._config.streaming.enabled = False
    injector = _Injector()
    d._recorder, d._engine, d._padding_buffer, d._injector = _Recorder(), _Engine(), None, injector
    d._staged.stage("earlier words")

    d._on_hold_end()

    assert injector.typed == []
    assert d._staged.text == "earlier words"
