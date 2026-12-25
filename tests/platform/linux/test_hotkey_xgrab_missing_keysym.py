"""X11GrabHotkey on a layout that lacks the hotkey's keysym.

``keysym_to_keycode`` returns 0 there, and ``XGrabKey`` reads 0 as ``AnyKey``.
"""
from __future__ import annotations

import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="X11/Xlib is Linux-only")

_ALT_R = 0xFFEA
_ISO_LEVEL3_SHIFT = 0xFE03
# A German layout: AltGr on keycode 108 and no Alt_R anywhere.
_GERMAN = {_ISO_LEVEL3_SHIFT: 108}


def _resolve(key_id, keysym, table):
    from yazses.platform.linux.hotkey_xgrab import resolve_grab_keycode

    return resolve_grab_keycode(key_id, keysym, lambda sym: table.get(sym, 0))


def test_right_alt_resolves_to_altgr():
    assert _resolve("right_alt", _ALT_R, _GERMAN) == 108
    assert _resolve("right_option", _ALT_R, _GERMAN) == 108


def test_a_bound_keysym_is_used_as_is():
    assert _resolve("right_alt", _ALT_R, {_ALT_R: 108, _ISO_LEVEL3_SHIFT: 92}) == 108


def test_an_unbound_keysym_never_becomes_any_key():
    with pytest.raises(RuntimeError, match="right_meta"):
        _resolve("right_meta", 0xFFEC, _GERMAN)
