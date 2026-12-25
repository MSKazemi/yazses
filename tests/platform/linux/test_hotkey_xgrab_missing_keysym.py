"""X11GrabHotkey on a layout that lacks the hotkey's keysym.

``keysym_to_keycode`` returns 0 there, and ``XGrabKey`` reads 0 as ``AnyKey``.
"""
from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="X11/Xlib is Linux-only")

_ALT_R = 0xFFEA
_ISO_LEVEL3_SHIFT = 0xFE03
# A German layout: no Alt_R anywhere, and AltGr on both the virtual <LVL3> key
# (92) and the physical right Alt (108). Keycode -> unshifted keysym.
_GERMAN = {92: _ISO_LEVEL3_SHIFT, 108: _ISO_LEVEL3_SHIFT}


def _resolve(key_id, keysym, table):
    from yazses.platform.linux.hotkey_xgrab import resolve_grab_keycode

    return resolve_grab_keycode(
        key_id,
        keysym,
        # Lowest keycode first, as python-xlib's `keysym_to_keycode` answers.
        lambda sym: min((code for code, s in table.items() if s == sym), default=0),
        lambda code, _index: table.get(code, 0),
    )


def test_right_alt_resolves_to_altgr():
    assert _resolve("right_alt", _ALT_R, _GERMAN) == 108
    assert _resolve("right_option", _ALT_R, _GERMAN) == 108


def test_the_old_kbd_driver_keycode_is_found():
    table = {113: _ISO_LEVEL3_SHIFT, 124: _ISO_LEVEL3_SHIFT}
    assert _resolve("right_alt", _ALT_R, table) == 113


def test_a_virtual_altgr_key_alone_is_never_grabbed():
    with pytest.raises(RuntimeError, match="right_alt"):
        _resolve("right_alt", _ALT_R, {92: _ISO_LEVEL3_SHIFT})


def test_a_bound_keysym_is_used_as_is():
    assert _resolve("right_alt", _ALT_R, {108: _ALT_R, 92: _ISO_LEVEL3_SHIFT}) == 108


def test_an_unbound_keysym_never_becomes_any_key():
    with pytest.raises(RuntimeError, match="right_meta"):
        _resolve("right_meta", 0xFFEC, _GERMAN)
