"""Field-Aware Dictation refuses a password field on every path that types, not only dictation."""
from __future__ import annotations

import numpy as np
import pytest

from yazses.commands.dispatch import DEFAULT_KEYMAP, dispatch, types_text
from yazses.commands.grammar import CommandIntent, IntentType
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.platform import get_platform
from yazses.timeline.history import InjectionTimeline

_PASSWORD = "password text"


class _Recorder:
    def stop(self):
        return np.full(16000, 0.5, dtype="float32")


class _Engine:
    text = ""

    def transcribe(self, *args, **kwargs):
        return self.text


class _Injector:
    def __init__(self):
        self.typed: list[str] = []
        self.keys: list[str] = []

    def inject(self, text):
        self.typed.append(text)

    def inject_backspaces(self, count):
        self.keys += ["BackSpace"] * count

    def inject_key_sequence(self, keys):
        self.keys += keys


class _Detector:
    def __init__(self, role):
        self.role = role

    def get_field_role(self):
        return self.role


def _daemon(role=_PASSWORD, *, enabled=True):
    cfg = Config()
    cfg.filters.disfluency.enabled = False
    cfg.commands.enabled = True
    cfg.commands.spoken_edit = True
    cfg.commands.rewrite = True
    cfg.streaming.enabled = False
    cfg.injection.continuation_window_ms = 0
    cfg.fieldaware.enabled = enabled
    d = Daemon(config=cfg, platform=get_platform())
    d._recorder = _Recorder()
    d._engine = _Engine()
    d._padding_buffer = None
    injector = _Injector()
    d._injector = injector
    d._state.target_ok = True
    d._state.field_role = role
    d._target_detector = _Detector(role)
    return d, injector


def _command(d, text):
    d._command_mode = True
    d._engine.text = text
    d._on_hold_end()


def _intent(action, kind=IntentType.EDIT, **args):
    return CommandIntent(intent=kind, action=action, args=args, raw_text="the words")


_ACTIONS = sorted(set(DEFAULT_KEYMAP) | {
    "new_function", "new_class", "new_file", "run_tests", "run_build", "run_last",
    "run_command", "something_unknown",
})


@pytest.mark.parametrize("action", _ACTIONS)
def test_types_text_agrees_with_dispatch(action):
    intent = _intent(action, n="1", name="x", cmd="ls")
    injector = _Injector()
    dispatch(intent, injector)
    assert types_text(intent) == bool(injector.typed)


@pytest.mark.parametrize("phrase", ["run echo hello", "go to line 12"])
def test_a_typing_command_is_refused_in_a_password_field(phrase):
    d, injector = _daemon()
    _command(d, phrase)
    assert injector.typed == []
    assert injector.keys == []


@pytest.mark.parametrize("role, enabled", [(_PASSWORD, False), ("entry", True), ("", True)])
def test_a_typing_command_runs_otherwise(role, enabled):
    d, injector = _daemon(role, enabled=enabled)
    _command(d, "go to line 12")
    assert injector.typed == ["12"]


def test_a_key_command_still_runs_in_a_password_field():
    d, injector = _daemon()
    _command(d, "press tab")
    assert injector.keys == ["Tab"]


def test_a_key_command_cannot_fall_back_to_typing_its_words():
    d, injector = _daemon()
    guarded = d._fieldaware_guard(_intent("save"), injector, {})
    guarded.inject("the words")
    assert injector.typed == []


def test_a_held_command_is_refused_when_confirmed_on_a_password_field():
    d, injector = _daemon()
    d._cmdsafety_intent = _intent("run_command", IntentType.TERMINAL, cmd="rm -rf build")
    assert d._cmdsafety_dispatch_held() is True
    assert injector.typed == []
    assert injector.keys == []


def test_rewrite_does_not_read_the_selection_of_a_password_field(monkeypatch):
    def _read():
        raise AssertionError("selection was read")

    monkeypatch.setattr("yazses.system.clipboard.read_selection", _read)
    d, injector = _daemon()
    d._cleaner = object()
    event: dict = {}
    assert d._try_rewrite("make this shorter", event) is True
    assert event["discard_reason"] == "fieldaware_refused"
    assert injector.typed == []


def test_spoken_edit_is_refused_in_a_password_field():
    d, injector = _daemon()
    d._ledger.record("hello world")
    event: dict = {}
    assert d._try_spoken_edit("change world to there", event) is True
    assert event["discard_reason"] == "fieldaware_refused"
    assert injector.typed == []
    assert injector.keys == []


def test_punch_in_is_refused_in_a_password_field():
    d, injector = _daemon()
    d._ledger.record("meet me on tuesday")
    result = d._apply_punch_in("on thursday", choose=0, apply=True)
    assert result["ok"] is False
    assert injector.typed == []
    assert injector.keys == []


@pytest.mark.parametrize("role, typed", [(_PASSWORD, []), ("entry", ["a"])])
def test_vocal_morse_is_refused_in_a_password_field(role, typed):
    d, injector = _daemon(role)
    d._morse_inject("a")
    assert injector.typed == typed


@pytest.mark.parametrize("phrase", ["scratch that", "undo the last word"])
@pytest.mark.parametrize("role, erased", [(_PASSWORD, False), ("text", True)])
def test_spoken_undo_sends_no_backspaces_to_a_password_field(phrase, role, erased):
    d, injector = _daemon("text")
    d._config.revise.enabled = True
    d._config.timeline.enabled = True
    if "word" in phrase:
        d._timeline = InjectionTimeline()
        d._timeline.record("earlier words")
    d._ledger.record("earlier words")
    d._target_detector.role = role  # focus moved after the hold began
    d._command_mode = False
    d._engine.text = phrase
    d._on_hold_end()
    assert ("BackSpace" in injector.keys) is erased
    assert injector.typed == []


@pytest.mark.parametrize("role, erased", [(_PASSWORD, False), ("text", True)])
def test_hummed_undo_sends_no_backspaces_to_a_password_field(monkeypatch, role, erased):
    def hum(audio, sample_rate, transcript, actions):
        return "undo", actions["undo"]()

    monkeypatch.setattr("yazses.contour.wiring.run_hum_gesture", hum)
    d, injector = _daemon(role)
    d._config.contour.enabled = True
    d._config.revise.enabled = True
    d._ledger.record("earlier words")
    assert d._contour_gesture(np.zeros(160, dtype="float32"), 16000, None, {}) is True
    assert ("BackSpace" in injector.keys) is erased
