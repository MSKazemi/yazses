"""User content stays out of the log above DEBUG: notices, corrections, macros, the agent."""
from __future__ import annotations

import logging
import subprocess
from dataclasses import replace

import pytest

from yazses.commands.macros import load_macros
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform
from yazses.remote.inject import _StandaloneInjector
from yazses.system import notify as notify_mod

SECRET = "zebrasentinel"


@pytest.fixture
def no_notifier(monkeypatch, caplog):
    """The Windows/macOS path, where a notification is also a log line."""
    monkeypatch.setattr(notify_mod, "notifier_available", lambda *a, **k: False)
    caplog.set_level(logging.INFO)
    return caplog


def _daemon() -> Daemon:
    return Daemon(config=Config(), platform=get_platform())


def test_spoken_and_guard_notices_are_not_logged(no_notifier):
    d = _daemon()
    d._notify_spoken(f"Bookmarked '{SECRET}'.")
    d._notify_cmdsafety(f"did you mean {SECRET}?", quotes_user=True)
    assert "body withheld" in no_notifier.text
    assert SECRET not in no_notifier.text


def test_vocabulary_correction_logs_a_count(monkeypatch, caplog):
    from yazses.postprocess import vocab_correct

    d = _daemon()
    d._config = replace(d._config, stt=replace(d._config.stt, vocab_correction=True))
    change = type("Change", (), {"heard": SECRET, "corrected": SECRET.title()})()
    monkeypatch.setattr(vocab_correct, "correct", lambda text, terms: (text, [change]))
    monkeypatch.setattr(d, "_vocabulary_terms", lambda: [])
    caplog.set_level(logging.INFO)

    d._correct_vocabulary("some words", {})

    assert "1 word(s) changed" in caplog.text
    assert SECRET not in caplog.text.lower()


def test_a_skipped_macro_is_not_quoted(tmp_path, caplog):
    path = tmp_path / "macros.toml"
    path.write_text(f'[[macro]]\ntrigger = "sign"\ntype = "nope"\ntext = "{SECRET}"\n', encoding="utf-8")
    load_macros(path)
    assert "skipping invalid macro entry" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("tool", ["xdotool", "ydotool", "wtype"])
def test_standalone_agent_error_does_not_carry_the_text(monkeypatch, tool):
    def fail(argv, **_kw):
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(subprocess, "run", fail)
    injector = _StandaloneInjector()
    injector._tool = tool
    with pytest.raises(subprocess.CalledProcessError) as err:
        injector.inject(SECRET)
    assert SECRET not in str(err.value)
