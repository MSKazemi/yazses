"""The suite-wide clipboard guard in `conftest.py` refuses every real route.

Each case is built so that nothing reaches a clipboard even if the guard is gone.
"""
from __future__ import annotations

import ctypes
import subprocess
import sys

import pytest

from yazses.platform.macos.clipboard import MacosClipboardWriter
from yazses.platform.windows import clipboard as win

REFUSED = "may not write the real clipboard"


@pytest.mark.parametrize("tool", ["wl-copy", "xclip", "xsel"])
def test_a_clipboard_tool_cannot_be_started(tmp_path, tool):
    with pytest.raises(FileNotFoundError, match=REFUSED):
        subprocess.run([str(tmp_path / tool)], check=True)


def test_a_real_windows_dll_cannot_open_the_clipboard():
    unloaded = object.__new__(ctypes.CDLL)
    with pytest.raises(OSError, match=REFUSED):
        with win._Clipboard(unloaded):
            pass


def test_the_real_appkit_is_not_reached(monkeypatch):
    monkeypatch.setitem(sys.modules, "AppKit", None)
    with pytest.raises(OSError, match=REFUSED):
        MacosClipboardWriter().write_text("x")
