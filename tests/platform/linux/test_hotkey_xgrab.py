"""Tests for the X11GrabHotkey backend."""
from __future__ import annotations

import sys
import threading

import pytest

# X11GrabHotkey pulls in python-xlib, a Linux-only dependency.
pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="X11/Xlib is Linux-only"
)


def _make_hotkey(key_id="space", threshold_ms=300, on_start=None, on_end=None):
    from yazses.platform.linux.hotkey_xgrab import X11GrabHotkey
    return X11GrabHotkey(
        key_id=key_id,
        threshold_ms=threshold_ms,
        on_hold_start=on_start or (lambda leaked: None),
        on_hold_end=on_end or (lambda: None),
    )


def test_unknown_key_raises():
    with pytest.raises(ValueError, match="Unknown hotkey"):
        _make_hotkey(key_id="f13_super_extra")


def test_auto_resolves_to_default():
    hk = _make_hotkey(key_id="auto")
    assert hk.key_id == "right_alt"


def test_known_keys_accepted():
    for key in ["space", "right_ctrl", "left_ctrl", "right_alt", "left_alt",
                "right_meta", "left_meta", "right_shift", "left_shift"]:
        hk = _make_hotkey(key_id=key)
        assert hk.key_id == key


def test_hold_fires_on_start_after_threshold():
    """Timer fires on_hold_start after threshold_ms."""
    started = threading.Event()
    leaked_ref = []

    def on_start(leaked):
        leaked_ref.append(leaked)
        started.set()

    hk = _make_hotkey(key_id="space", threshold_ms=50, on_start=on_start)
    hk._handle_press()
    assert started.wait(timeout=10), "on_hold_start never fired"
    assert leaked_ref[0] == 1  # space is a character key, one leaked press


# A threshold no loaded machine can outlast between two calls of one test, so
# "released before the threshold" does not depend on the scheduler.
_NEVER_MS = 60_000


def test_hold_cancelled_on_quick_release():
    """Timer is cancelled when key is released before threshold."""
    started = threading.Event()

    def on_start(leaked):
        started.set()

    hk = _make_hotkey(key_id="space", threshold_ms=_NEVER_MS, on_start=on_start)
    hk._handle_press()
    timer = hk._timer
    hk._handle_release()
    timer.join(10)  # a cancelled Timer's thread ends at once; a live one waits 60 s
    assert not timer.is_alive(), "the quick release did not cancel the hold timer"
    assert not started.is_set(), "on_hold_start should not fire after quick release"


def test_hold_end_fires_after_recording():
    """on_hold_end is called when key released after hold was triggered."""
    started = threading.Event()
    ended = threading.Event()
    hk = _make_hotkey(
        key_id="space", threshold_ms=50, on_start=lambda _: started.set(), on_end=ended.set
    )
    hk._handle_press()
    assert started.wait(timeout=10), "on_hold_start never fired"
    hk._handle_release()
    assert ended.is_set(), "on_hold_end never fired"


def test_modifier_key_reports_zero_leaked():
    """Modifier keys (not character keys) report 0 leaked presses."""
    leaked_ref = []
    started = threading.Event()

    def on_start(leaked):
        leaked_ref.append(leaked)
        started.set()

    hk = _make_hotkey(key_id="right_ctrl", threshold_ms=50, on_start=on_start)
    hk._handle_press()
    assert started.wait(timeout=10)
    assert leaked_ref[0] == 0


def test_stop_cancels_timer():
    """stop() cancels any pending hold timer."""
    started = threading.Event()
    hk = _make_hotkey(key_id="space", threshold_ms=_NEVER_MS, on_start=lambda _: started.set())
    hk._handle_press()
    timer = hk._timer
    hk.stop()
    timer.join(10)
    assert not timer.is_alive(), "Timer should be cancelled by stop()"
    assert not started.is_set()


def test_double_press_ignored():
    """Second _handle_press while key is already held does not start another timer."""
    count = []
    hk = _make_hotkey(key_id="space", threshold_ms=50, on_start=lambda _: count.append(1))
    hk._handle_press()
    timer = hk._timer
    hk._handle_press()  # should be ignored
    assert hk._timer is timer, "the second press started another timer"
    timer.join(10)  # ends when on_hold_start has returned
    assert len(count) == 1, "on_hold_start should fire exactly once"
