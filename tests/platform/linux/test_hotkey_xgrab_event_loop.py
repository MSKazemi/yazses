"""X11GrabHotkey's event loop: what follows a release, and a grab X refuses.

No Xlib is touched -- only fakes -- so this runs on every platform.
"""
from __future__ import annotations

import logging
import sys
import types

from yazses.platform.linux.hotkey_xgrab import X11GrabHotkey

_HOTKEY = 50
_OTHER = 38


def _run(monkeypatch, events, *, refuse=False):
    """Run the listener over *events* until they are used up; return what it called."""
    x = types.SimpleNamespace(
        KeyPress=2, KeyRelease=3, AnyModifier=0x8000, GrabModeAsync=1,
        KeyPressMask=1, KeyReleaseMask=2,
    )
    xk = types.SimpleNamespace(string_to_keysym=lambda name: 1)
    pending = [types.SimpleNamespace(type=getattr(x, kind), detail=code) for kind, code in events]
    calls: list[str] = []
    hk = X11GrabHotkey(
        "right_ctrl", 1, lambda _leaked: calls.append("start"), lambda: calls.append("end")
    )
    grab_errors: list = []

    class _Root:
        def grab_key(self, *args):
            if refuse:
                grab_errors.append(args[-1])

        def ungrab_key(self, *args): pass

        def change_attributes(self, **kw): pass

    class _Display:
        def screen(self): return types.SimpleNamespace(root=_Root())

        def keysym_to_keycode(self, keysym): return _HOTKEY

        def keycode_to_keysym(self, keycode, index): return 0

        def sync(self):
            # An X error is delivered while waiting for the round trip.
            for onerror in grab_errors:
                onerror(RuntimeError("BadAccess"), None)

        def flush(self): pass

        def close(self): pass

        def pending_events(self):
            if not pending:
                hk.stop()
            return len(pending)

        def next_event(self): return pending.pop(0)

    display = types.SimpleNamespace(Display=_Display)
    pkg = types.SimpleNamespace(X=x, XK=xk, display=display)
    for name, mod in (("Xlib", pkg), ("Xlib.X", x), ("Xlib.XK", xk), ("Xlib.display", display)):
        monkeypatch.setitem(sys.modules, name, mod)
    hk.run()
    return calls


def test_another_key_queued_behind_the_release_does_not_start_a_hold(monkeypatch):
    calls = _run(
        monkeypatch,
        [("KeyPress", _HOTKEY), ("KeyRelease", _HOTKEY), ("KeyPress", _OTHER)],
    )
    assert calls == ["start", "end"]


def test_a_refused_grab_is_an_error_not_listening(monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        _run(monkeypatch, [], refuse=True)
    assert any(r.levelno == logging.ERROR and "refused" in r.message for r in caplog.records)
    assert "listening on" not in caplog.text


def test_an_accepted_grab_says_it_is_listening(monkeypatch, caplog):
    with caplog.at_level(logging.INFO):
        _run(monkeypatch, [])
    assert "listening on" in caplog.text
