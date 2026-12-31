"""A hold is ended only by the source that started it.

The hotkey, the command key, the face switch, an ``[emg]`` device and the biosignal switch
share one pair of start and end handlers. A press from a second source restarted the
recording, dropping what had been said, and its release ended the first one's dictation.

No microphone and no key injection: the daemon of ``test_recorder_cap_ends_hold``.
"""
from __future__ import annotations

import threading

import pytest

from tests.test_recorder_cap_ends_hold import _cleanup, _daemon, _speak  # noqa: F401
from yazses.audio import recorder
from yazses.config import Config
from yazses.handsfree.holdowner import HoldOwner
from yazses.platform.base import TrayState


@pytest.fixture(name="sd")
def _sd(mocker):
    fake = mocker.MagicMock(name="sounddevice")
    mocker.patch.object(recorder, "_sd", return_value=fake)
    return fake


SOURCES = {
    "key": ("_on_hold_start", "_on_hold_end", ()),
    "command-key": ("_on_command_hold_start", "_on_command_hold_end", ()),
    "face": ("_on_switch_hold_start", "_on_switch_hold_end", ()),
    "face-command": ("_on_switch_command_hold_start", "_on_switch_command_hold_end", ()),
    "emg": ("_on_switch_hold_start", "_on_switch_hold_end", ("emg",)),
}


def _press(d, source: str) -> None:
    start, _end, extra = SOURCES[source]
    getattr(d, start)(0, *extra)


def _release(d, source: str) -> None:
    _start, end, extra = SOURCES[source]
    getattr(d, end)(*extra)


@pytest.mark.parametrize(
    ("holder", "other"),
    [(a, b) for a in SOURCES for b in SOURCES if a != b],
)
def test_another_source_neither_restarts_nor_ends_a_hold(sd, holder, other):
    d = _daemon(sd)
    _press(d, holder)
    _speak(d, 0.5)
    command_mode = d._command_mode

    _press(d, other)
    _release(d, other)

    assert d._state.state is TrayState.RECORDING
    assert d._command_mode is command_mode, "the refused press changed the open hold"
    assert sd.InputStream.call_count == 1, "the recording was restarted"
    assert d._engine.calls == 0

    _release(d, holder)
    assert d._engine.calls == 1


@pytest.mark.parametrize("holder", ["key", "face"])
def test_a_refused_release_arriving_late_does_nothing(sd, holder):
    other = "face" if holder == "key" else "key"
    d = _daemon(sd)
    _press(d, holder)
    _speak(d, 0.5)
    _press(d, other)
    _release(d, holder)
    _release(d, other)
    assert d._engine.calls == 1 and len(d._injector.injected) == 1

    _press(d, other)  # and the next hold from that source works
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    _release(d, other)
    assert d._engine.calls == 2


def test_the_next_source_can_start_once_the_hold_is_over(sd):
    d = _daemon(sd)
    for source in ("key", "face", "emg", "command-key", "key"):
        _press(d, source)
        assert d._state.state is TrayState.RECORDING, source
        _release(d, source)
        assert d._state.state is not TrayState.RECORDING, source


def test_another_source_can_still_stop_a_tapped_auto_stop_turn(sd):
    cfg = Config()
    cfg.autostop.enabled = True
    d = _daemon(sd, cfg)
    d._autostop = d._build_autostop(d._config)
    d._on_hold_start(0)
    d._autostop._down, d._autostop._latched = False, True  # a tap latched it open
    _speak(d, 0.5)

    _press(d, "face")
    _release(d, "face")

    assert d._state.state is not TrayState.RECORDING
    assert d._engine.calls == 1


def test_the_auto_stop_watcher_ends_a_turn_a_switch_latched(sd, monkeypatch):
    cfg = Config()
    cfg.autostop.enabled = True
    d = _daemon(sd, cfg)
    d._autostop = d._build_autostop(d._config)
    d._on_switch_hold_start(0)
    d._autostop._down, d._autostop._latched = False, True
    _speak(d, 0.5)

    def tick(*_args):
        d._autostop._latched = False
        return True

    monkeypatch.setattr(d._autostop, "tick", tick)
    d._autostop_watch()
    assert d._engine.calls == 1


def test_a_switch_does_not_end_a_toggle_dictation(sd):
    from yazses.hotkeys.toggle import ToggleTurn

    d = _daemon(sd)
    d._toggle = ToggleTurn(max_seconds=0)
    d._on_toggle_press(0)
    d._on_toggle_release()
    _speak(d, 0.5)

    _press(d, "face")
    _release(d, "face")
    assert d._state.state is TrayState.RECORDING

    d._on_toggle_press(0)  # the dictation key stops it, as before
    assert d._engine.calls == 1


def test_a_refused_squeeze_cannot_turn_a_dictation_into_a_command(sd):
    d = _daemon(sd)
    d._biosignal_lock = threading.Lock()
    d._on_hold_start(0)
    _speak(d, 0.5)

    d._biosignal_mode_start("full_text")
    d._biosignal_mode_start("command")  # the squeeze gets harder
    assert d._command_mode is False
    d._biosignal_mode_end()
    assert d._state.state is TrayState.RECORDING

    d._on_hold_end()
    assert len(d._injector.injected) == 1


@pytest.mark.parametrize(("holder", "erased"), [("face", [2]), ("key", [])])
def test_leaked_characters_are_erased_only_when_no_other_key_is_down(sd, holder, erased):
    d = _daemon(sd)
    counts: list[int] = []
    d._injector.inject_backspaces = counts.append
    _press(d, holder)
    d._on_command_hold_start(2)
    assert counts == erased


def test_a_claim_in_progress_already_holds():
    owner = HoldOwner()
    assert owner.claim("key", recording=False, latched=False) is None
    assert owner.claim("face", recording=False, latched=False) == "key"
    owner.opened()
    assert owner.claim("face", recording=False, latched=False) is None  # that hold is over


def test_a_refused_command_squeeze_does_not_swallow_the_next_command_release(sd):
    from yazses.hotkeys.toggle import ToggleTurn

    d = _daemon(sd)
    d._biosignal_lock = threading.Lock()
    d._toggle = ToggleTurn(max_seconds=0)
    d._on_toggle_press(0)
    d._on_toggle_release()
    _speak(d, 0.5)
    d._biosignal_mode_start("command")  # ignored: a toggle dictation is open
    d._biosignal_mode_end()
    d._on_toggle_press(0)
    d._on_toggle_release()

    d._on_command_hold_start(0)
    _speak(d, 0.5)
    d._on_command_hold_end()
    assert d._state.state is not TrayState.RECORDING, "the command key release was swallowed"
