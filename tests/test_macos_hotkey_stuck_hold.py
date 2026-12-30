"""The macOS hotkey must not leave the microphone open, or depend on key auto-repeat.

Fakes only: ``Quartz`` is a stand-in and nothing here has run on a Mac.
"""

from __future__ import annotations

import sys
import threading
import types

import pytest

from yazses.platform.macos.hotkey import MacosHotkey

_DISABLED_BY_TIMEOUT, _DISABLED_BY_USER = 0xFFFFFFFE, 0xFFFFFFFF
_FLAGS_CHANGED, _KEY_DOWN = 12, 10
_RIGHT_OPTION_FLAG, _RIGHT_OPTION_KEYCODE, _SPACE_KEYCODE = 0x40, 0x3D, 0x31


@pytest.fixture
def quartz(monkeypatch):
    fake = types.ModuleType("Quartz")
    fake.down = set()  # virtual keycodes physically down
    fake.enabled = []
    fake.kCGEventTapDisabledByTimeout = _DISABLED_BY_TIMEOUT
    fake.kCGEventTapDisabledByUserInput = _DISABLED_BY_USER
    fake.kCGEventFlagsChanged = _FLAGS_CHANGED
    fake.kCGEventKeyDown = _KEY_DOWN
    fake.kCGEventKeyUp = 11
    fake.kCGKeyboardEventKeycode = 9
    fake.kCGEventSourceStateCombinedSessionState = 0
    fake.CGEventTapEnable = lambda tap, on: fake.enabled.append(on)
    fake.CGEventSourceKeyState = lambda state, code: code in fake.down
    fake.CGEventGetFlags = lambda event: event
    fake.CGEventGetIntegerValueField = lambda event, field: event
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    return fake


def _hotkey(key_id, threshold_ms=10_000):
    calls: list[str] = []
    hk = MacosHotkey(key_id, threshold_ms,
                     lambda leaked: calls.append("start"), lambda: calls.append("end"))
    hk._tap = object()
    return hk, calls


def _inline(hk):
    hk._callbacks.submit = lambda fn, *args: fn(*args)


@pytest.mark.parametrize("notice", [_DISABLED_BY_TIMEOUT, _DISABLED_BY_USER])
def test_a_release_lost_while_the_tap_was_disabled_ends_the_hold(quartz, notice):
    hk, calls = _hotkey("right_option")
    _inline(hk)
    hk._on_event(None, _FLAGS_CHANGED, _RIGHT_OPTION_FLAG, None)
    hk._on_event(None, notice, None, None)  # the key-up never arrives
    assert calls == ["start", "end"]
    assert quartz.enabled == [True]
    # And the next press is still seen as a press.
    hk._on_event(None, _FLAGS_CHANGED, _RIGHT_OPTION_FLAG, None)
    assert calls == ["start", "end", "start"]


def test_a_key_still_down_after_a_disabled_notice_keeps_the_hold(quartz):
    hk, calls = _hotkey("right_option")
    _inline(hk)
    hk._on_event(None, _FLAGS_CHANGED, _RIGHT_OPTION_FLAG, None)
    quartz.down.add(_RIGHT_OPTION_KEYCODE)
    hk._on_event(None, _DISABLED_BY_TIMEOUT, None, None)
    assert calls == ["start"]


def test_a_lost_space_release_stops_the_pending_start(quartz):
    hk, calls = _hotkey("space")
    _inline(hk)
    hk._on_event(None, _KEY_DOWN, _SPACE_KEYCODE, None)
    timer, gen = hk._timer, hk._press_gen
    hk._on_event(None, _DISABLED_BY_TIMEOUT, None, None)
    assert timer.finished.is_set()
    hk._fire_hold_start(gen)  # a timer that was already firing
    assert calls == []


def test_space_starts_without_any_auto_repeat():
    started = threading.Event()
    hk = MacosHotkey("space", 10, lambda leaked: started.set(), lambda: None)
    hk._press()  # one key-down, as with Key repeat set to Off
    try:
        assert started.wait(3.0)
    finally:
        hk._release()
        hk._callbacks.close(join_timeout=3.0)


def test_a_slow_hold_end_does_not_block_the_tap_thread():
    gate, ended = threading.Event(), threading.Event()

    def end():
        gate.wait(5.0)
        ended.set()

    hk = MacosHotkey("right_option", 500, lambda leaked: None, end)
    hk._press()
    hk._release()  # returns while the "transcription" is still running
    assert not ended.is_set()
    gate.set()
    hk._callbacks.close(join_timeout=5.0)
    assert ended.is_set()
