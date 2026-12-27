"""`daemon.log` itself, at the configured level, is checked for dictated text.

``test_no_log_record_carries_dictated_text.py`` drives the same paths and inspects the
records reaching the root logger. That is the right unit, but it is not the artifact: the
file the user reads with ``yazses logs`` and attaches to a bug report is written by
``PrivateRotatingFileHandler``, with its own formatter and its own level. A record can be
clean and still reach the file through a handler-level change (a formatter that renders
``record.args`` differently, a filter that is added later, a second handler), and none of
that is visible to a capture handler the test attached itself.

So this file closes the gap between "the record was clean" and "the bytes on disk are
clean". It configures the real ``Daemon._configure_logging`` against a temporary log
directory, drives a burst through the real ``_on_hold_end`` path with a sentinel
transcript, and reads ``daemon.log``.

At the default ``[general] log_level = "INFO"`` the file must not contain the sentence at
all. At ``"DEBUG"`` -- the documented, supported setting that *does* write each
transcript -- the sentinel may appear only in the designed ``Injecting text:`` record.
That second assertion is the one that catches a new leak: an exception message, a status
line or a notification body that quotes the burst would be a sentinel line with a
different prefix, and it fails here even though the designed record is present.

Everything is offline and mocked: no microphone, no model, no keystroke tool is run.
"""
from __future__ import annotations

import logging
import subprocess

import numpy as np
import pytest

#: Words no log template, key name or diagnosis text contains.
SENTINEL_WORDS = ("quixotrel", "vambrazine", "plinthwort")
SENTINEL = " ".join(SENTINEL_WORDS)

#: The one record the daemon is documented to write with the text in it, at DEBUG.
_DESIGNED_DEBUG_PREFIX = "Injecting text:"


class _FakeRecorder:
    def __init__(self) -> None:
        self._audio = np.full(16000, 0.5, dtype="float32")

    def start(self) -> None:
        pass

    def stop(self):
        return self._audio


class _FakeEngine:
    def transcribe(self, *_a, **_k) -> str:
        return SENTINEL


class _RecordingInjector:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def inject(self, text: str) -> None:
        self.calls.append(text)

    def inject_backspaces(self, n: int) -> None:
        pass

    def inject_key_sequence(self, keys) -> None:
        pass


def _daemon(injector):
    from yazses.config import Config
    from yazses.core.daemon import Daemon
    from yazses.platform import get_platform

    cfg = Config()
    cfg.streaming.enabled = False
    cfg.injection.continuation_window_ms = 0
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _FakeRecorder()
    d._engine = _FakeEngine()
    d._padding_buffer = None
    d._injector = injector
    return d


@pytest.fixture
def configured_log(tmp_path):
    """The real ``Daemon._configure_logging`` writing into *tmp_path*.

    Yields ``(set_level, log_file)``. Every ``yazses.*`` logger is forced to propagate
    for the duration and put back afterwards: an earlier test may have configured
    logging, and a logger left at WARNING or with ``propagate = False`` would make the
    file empty -- which would let the assertions below pass on nothing.
    """
    from yazses.core.daemon import Daemon

    root = logging.getLogger()
    log_dir = tmp_path / "log"
    before = set(map(id, root.handlers))
    saved_root_level = root.level
    saved: dict[str, tuple[int, bool, bool]] = {}
    handler = None

    def configure(level_name: str):
        nonlocal handler
        for name, obj in list(logging.Logger.manager.loggerDict.items()):
            if name == "yazses" or name.startswith("yazses."):
                if isinstance(obj, logging.Logger):
                    saved[name] = (obj.level, obj.propagate, obj.disabled)
                    obj.setLevel(logging.NOTSET)
                    obj.propagate = True
                    obj.disabled = False
        fake = type(
            "FakeDaemon",
            (),
            {
                "_config": type(
                    "Cfg", (), {"general": type("G", (), {"log_level": level_name})()}
                )(),
                "_platform": type(
                    "Platform", (), {"paths": type("Paths", (), {"log_dir": log_dir})()}
                )(),
            },
        )()
        Daemon._configure_logging(fake)  # type: ignore[arg-type]
        added = [h for h in root.handlers if id(h) not in before]
        assert len(added) == 1, added
        handler = added[0]
        # basicConfig only sets the root level when it installed the first handler;
        # under pytest the root already has one, so set it explicitly.
        root.setLevel(logging.getLevelName(level_name))
        return log_dir / "daemon.log"

    try:
        yield configure
    finally:
        if handler is not None:
            root.removeHandler(handler)
            handler.close()
        for h in list(root.handlers):
            if id(h) not in before:
                root.removeHandler(h)
        root.setLevel(saved_root_level)
        for name, (level, propagate, disabled) in saved.items():
            lg = logging.getLogger(name)
            lg.setLevel(level)
            lg.propagate = propagate
            lg.disabled = disabled


def _sentinel_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if any(w in line.lower() for w in SENTINEL_WORDS)]


@pytest.fixture
def failing_wtype(monkeypatch):
    """The real ``WtypeInjector`` with its tool failing, and no clipboard behind it."""
    from yazses.inject.wtype import WtypeInjector

    def run(argv, *_a, check=False, timeout=None, **_k):
        if check:
            raise subprocess.CalledProcessError(1, argv, stderr="compositor refused")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="compositor refused")

    monkeypatch.setattr(subprocess, "run", run)
    return WtypeInjector()


def test_the_default_log_file_holds_none_of_the_burst(configured_log):
    log_file = configured_log("INFO")
    injector = _RecordingInjector()
    d = _daemon(injector)

    d._on_hold_end()

    assert injector.calls, "the burst was not typed, so the path under test did not run"
    assert any(w in injector.calls[0].lower() for w in SENTINEL_WORDS)
    text = log_file.read_text(encoding="utf-8")
    assert _sentinel_lines(text) == [], (
        "dictated text reached daemon.log at the default INFO level:\n"
        + "\n".join(_sentinel_lines(text))
    )
    # Positive control: the metadata record this path writes is in the file, so the
    # assertion above was made over a file that the burst actually reached.
    assert "Injecting " in text, text


def test_the_debug_log_file_carries_the_burst_only_in_the_designed_record(configured_log):
    log_file = configured_log("DEBUG")
    injector = _RecordingInjector()
    d = _daemon(injector)

    d._on_hold_end()

    assert injector.calls, "the burst was not typed, so the path under test did not run"
    text = log_file.read_text(encoding="utf-8")
    carrying = _sentinel_lines(text)
    assert carrying, (
        "no line in daemon.log carried the sentinel even at DEBUG -- the capture saw "
        "nothing, so the assertion below proves nothing"
    )
    unexpected = [line for line in carrying if _DESIGNED_DEBUG_PREFIX not in line]
    assert unexpected == [], (
        "a line in daemon.log carried the burst outside the designed DEBUG record:\n"
        + "\n".join(unexpected)
    )


def test_a_failed_injection_leaves_no_unexpected_line_in_the_debug_log(
    configured_log, failing_wtype
):
    """The error path logs the failure at WARNING; it must describe the payload, not quote it."""
    log_file = configured_log("DEBUG")
    d = _daemon(failing_wtype)

    d._on_hold_end()

    text = log_file.read_text(encoding="utf-8")
    assert "Pipeline error" in text, (
        "the failed injection was not logged, so the path under test did not run"
    )
    unexpected = [
        line for line in _sentinel_lines(text) if _DESIGNED_DEBUG_PREFIX not in line
    ]
    assert unexpected == [], (
        "the failed injection put the burst into daemon.log outside the designed "
        "DEBUG record:\n" + "\n".join(unexpected)
    )
    assert not any(w in (d._state.last_error or "").lower() for w in SENTINEL_WORDS)
