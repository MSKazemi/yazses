"""A ``SendInput`` Windows did not take must not be reported as typed."""
from __future__ import annotations

import pytest

from yazses.platform.windows import injector as win_injector


@pytest.mark.parametrize("accepted", [0, 1])
@pytest.mark.parametrize(
    ("method", "argument"),
    [("inject", "hello"), ("inject_backspaces", 3), ("inject_key_sequence", ["ctrl+z"])],
)
def test_a_short_send_raises(monkeypatch, method, argument, accepted):
    class _User32:
        def SendInput(self, _count, _inputs, _size):
            return accepted

    monkeypatch.setattr(win_injector, "_load_user32", _User32)
    monkeypatch.setattr(win_injector.ctypes, "get_last_error", lambda: 5, raising=False)

    with pytest.raises(RuntimeError, match="SendInput sent"):
        getattr(win_injector.WindowsInjector(), method)(argument)


@pytest.mark.parametrize(
    ("method", "argument"),
    [("inject", "hello"), ("inject_backspaces", 3), ("inject_key_sequence", ["ctrl+z"])],
)
def test_a_complete_send_returns(monkeypatch, method, argument):
    class _User32:
        def SendInput(self, count, _inputs, _size):
            return count

    monkeypatch.setattr(win_injector, "_load_user32", _User32)

    getattr(win_injector.WindowsInjector(), method)(argument)
