"""Regression: a `stop()` that lands before `run()` is ready must not be forgotten.

`stop()` posts WM_QUIT to the hook thread, which needs that thread's id and message
queue. Before `run()` had both, the stop was dropped and `run()` blocked for good.
Fake user32/kernel32, so this runs on every OS.
"""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from yazses.platform.windows import hotkey as win


@pytest.fixture
def fakes(monkeypatch):
    user32, kernel32 = MagicMock(), MagicMock()
    user32.SetWindowsHookExW.return_value = 1
    user32.GetMessageW.return_value = 0  # WM_QUIT
    kernel32.GetCurrentThreadId.return_value = 42
    monkeypatch.setattr(win, "_load_user32", lambda: user32)
    monkeypatch.setattr(win, "_load_kernel32", lambda: kernel32)
    monkeypatch.setattr(win, "_LowLevelKeyboardProc", lambda fn: fn)
    return user32, kernel32


def _hotkey() -> win.WindowsHotkey:
    return win.WindowsHotkey("right_ctrl", 40, lambda leaked: None, lambda: None)


def test_a_stop_before_run_means_no_hook_and_no_message_loop(fakes):
    user32, _kernel32 = fakes
    hk = _hotkey()
    hk.stop()
    hk.run()
    user32.SetWindowsHookExW.assert_not_called()
    user32.GetMessageW.assert_not_called()


def test_a_stop_while_the_hook_is_installing_reaches_the_queue(fakes):
    """The queue exists before the thread id is published, so the post cannot fail."""
    user32, _kernel32 = fakes
    hk = _hotkey()

    def install(*_args):
        user32.PeekMessageW.assert_called_once()
        hk.stop()
        return 1

    user32.SetWindowsHookExW.side_effect = install
    hk.run()
    user32.PostThreadMessageW.assert_called_once_with(42, win.WM_QUIT, 0, 0)
    user32.UnhookWindowsHookEx.assert_called_once_with(1)
