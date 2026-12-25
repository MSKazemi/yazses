"""The copy-instead-of-type fallbacks on Windows and macOS (no real clipboard is touched)."""
from __future__ import annotations

import sys
import types

import pytest

from yazses.platform import factory
from yazses.platform.macos.clipboard import MacosClipboardWriter
from yazses.platform.windows import clipboard as win
from yazses.system import clipboard


class _Writer:
    def __init__(self, error: Exception | None = None) -> None:
        self.written: list[str] = []
        self.error = error

    def write_text(self, text: str) -> None:
        if self.error:
            raise self.error
        self.written.append(text)


def test_set_clipboard_uses_the_native_writer(monkeypatch):
    writer = _Writer()
    monkeypatch.setattr(clipboard, "get_clipboard_writer", lambda: writer)
    assert clipboard.set_clipboard("hi", runner=lambda *a, **k: pytest.fail("ran a tool"))
    assert writer.written == ["hi"]


def test_a_failing_native_writer_reports_false(monkeypatch):
    monkeypatch.setattr(clipboard, "get_clipboard_writer", lambda: _Writer(OSError("busy")))
    assert clipboard.set_clipboard("hi") is False


@pytest.mark.parametrize(
    ("name", "kind"),
    [("win32", "WindowsClipboardWriter"), ("darwin", "MacosClipboardWriter")],
)
def test_the_factory_picks_the_native_writer(monkeypatch, name, kind):
    monkeypatch.setattr(sys, "platform", name)
    assert type(factory.get_clipboard_writer()).__name__ == kind


def test_linux_has_no_native_writer(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert factory.get_clipboard_writer() is None


def test_windows_writer_marks_the_text_and_sends_no_keys(monkeypatch):
    calls: list[tuple] = []

    class _User32:
        def OpenClipboard(self, _owner):
            return 1

        def CloseClipboard(self):
            return 1

    monkeypatch.setattr(win, "_load_clipboard_user32", lambda: _User32())
    monkeypatch.setattr(win, "_load_kernel32", lambda: None)
    monkeypatch.setattr(
        win, "_write_unicode_text",
        lambda user32, kernel32, text, marks=None: calls.append((text, marks)),
    )
    win.WindowsClipboardWriter().write_text("a\nb")
    assert calls == [("a\r\nb", win._DICTATION_MARKS)]


class _Pasteboard:
    def __init__(self, refuse: str | None = None) -> None:
        self.refuse = refuse
        self.options: int | None = None
        self.data: dict[str, str] = {}

    def generalPasteboard(self):
        return self

    def prepareForNewContentsWithOptions_(self, options: int) -> int:
        self.options = options
        return 1

    def setString_forType_(self, string: str, kind: str) -> bool:
        if kind == self.refuse:
            return False
        self.data[kind] = string
        return True


def _appkit(monkeypatch, board: _Pasteboard) -> None:
    module = types.ModuleType("AppKit")
    module.NSPasteboard = board
    module.NSPasteboardContentsCurrentHostOnly = 1
    module.NSPasteboardTypeString = "public.utf8-plain-text"
    monkeypatch.setitem(sys.modules, "AppKit", module)


def test_macos_writer_conceals_the_text_and_keeps_it_on_this_mac(monkeypatch):
    board = _Pasteboard()
    _appkit(monkeypatch, board)
    MacosClipboardWriter().write_text("hi")
    assert board.options == 1
    assert board.data == {
        "org.nspasteboard.ConcealedType": "",
        "public.utf8-plain-text": "hi",
    }


def test_macos_writer_does_not_write_unmarked_text(monkeypatch):
    board = _Pasteboard(refuse="org.nspasteboard.ConcealedType")
    _appkit(monkeypatch, board)
    with pytest.raises(OSError):
        MacosClipboardWriter().write_text("hi")
    assert board.data == {}
