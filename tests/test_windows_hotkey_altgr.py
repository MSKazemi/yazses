"""AltGr's synthetic left Ctrl must not count as the ``left_ctrl`` hotkey."""

from __future__ import annotations

import ctypes

import pytest

from yazses.platform.windows.hotkey import (
    _KBDLLHOOKSTRUCT,
    VK_LCONTROL,
    WM_KEYDOWN,
    WindowsHotkey,
)


@pytest.mark.parametrize(("scan_code", "pressed"), [(0x1D, True), (0x21D, False)])
def test_left_ctrl_ignores_the_altgr_fake(scan_code, pressed):
    hk = WindowsHotkey("left_ctrl", 40, lambda leaked: None, lambda: None)
    seen: list[str] = []
    hk._press = lambda: seen.append("press")
    event = _KBDLLHOOKSTRUCT(vkCode=VK_LCONTROL, scanCode=scan_code)

    hk._on_hook(0, WM_KEYDOWN, ctypes.addressof(event))

    assert bool(seen) is pressed
