"""Dictation on the clipboard is marked so history and cloud sync leave it alone."""

from __future__ import annotations

import ctypes
import subprocess

import pytest

from yazses.platform.windows import clipboard as win
from yazses.system.clipboard import set_clipboard

EXCLUDE = "ExcludeClipboardContentFromMonitorProcessing"
HISTORY = "CanIncludeInClipboardHistory"
CLOUD = "CanUploadToCloudClipboard"
ZERO = bytes(4)
ONE = (1).to_bytes(4, "little")


def _wide(text: str) -> bytes:
    return text.encode("utf-16-le") + b"\x00\x00"


def _wstring_at(ptr: int) -> str:
    """`ctypes.wstring_at` as on Windows: UTF-16 up to the NUL. Elsewhere wchar_t is 4 bytes."""
    end = ptr
    while ctypes.string_at(end, 2) != b"\x00\x00":
        end += 2
    return ctypes.string_at(ptr, end - ptr).decode("utf-16-le")


class _Win32:
    """The clipboard and global-memory calls, over real buffers so ctypes can read them."""

    def __init__(self, *, refuse: str | None = None):
        self.formats: dict[str, int] = {}
        self.data: dict[int, int] = {}  # format -> handle
        self.blocks: dict[int, ctypes.Array] = {}
        self.writes: list[dict[object, bytes]] = []
        self.freed: list[int] = []
        self.refuse = refuse

    def fmt(self, name: str) -> int:
        return self.formats.setdefault(name, 0xC000 + len(self.formats))

    def name(self, fmt: int) -> object:
        return next((n for n, f in self.formats.items() if f == fmt), fmt)

    def seed(self, contents: dict) -> None:
        for key, value in contents.items():
            fmt = key if isinstance(key, int) else self.fmt(key)
            self.data[fmt] = self.GlobalAlloc(0, len(value))
            ctypes.memmove(self.GlobalLock(self.data[fmt]), value, len(value))

    # user32
    def RegisterClipboardFormatW(self, name):
        return self.fmt(name)

    def OpenClipboard(self, _hwnd):
        return 1

    def CloseClipboard(self):
        return 1

    def EmptyClipboard(self):
        self.data = {}
        self.writes.append({})
        return 1

    def IsClipboardFormatAvailable(self, fmt):
        return int(fmt in self.data)

    def GetClipboardData(self, fmt):
        return self.data.get(fmt)

    def SetClipboardData(self, fmt, handle):
        if self.name(fmt) == self.refuse:
            return None
        self.data[fmt] = handle
        self.writes[-1][self.name(fmt)] = self.blocks[handle].raw
        return handle

    # kernel32
    def GlobalAlloc(self, _flags, size):
        handle = len(self.blocks) + 1
        self.blocks[handle] = ctypes.create_string_buffer(size)
        return handle

    def GlobalLock(self, handle):
        return ctypes.addressof(self.blocks[handle])

    def GlobalUnlock(self, _handle):
        return 1

    def GlobalSize(self, handle):
        return len(self.blocks[handle])

    def GlobalFree(self, handle):
        self.freed.append(handle)


def _utf16_at(ptr: int) -> str:
    """`ctypes.wstring_at` as on Windows: wchar_t is 4 bytes on Linux and macOS."""
    raw = b""
    while (unit := ctypes.string_at(ptr + len(raw), 2)) != b"\x00\x00":
        raw += unit
    return raw.decode("utf-16-le")


def _paste(monkeypatch, fake: _Win32, text: str = "secret") -> None:
    monkeypatch.setattr(win, "_load_clipboard_user32", lambda: fake)
    monkeypatch.setattr(win, "_load_kernel32", lambda: fake)
    monkeypatch.setattr(win.ctypes, "wstring_at", _utf16_at)
    monkeypatch.setattr(win.ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(win.time, "sleep", lambda _s: None)
    monkeypatch.setattr(win.ctypes, "wstring_at", _wstring_at)
    injector = win.WindowsClipboardInjector()
    monkeypatch.setattr(injector, "_send_ctrl_v", lambda _u: True)
    injector.inject(text)


def test_the_dictation_write_carries_all_three_marks(monkeypatch):
    fake = _Win32()
    _paste(monkeypatch, fake)
    assert fake.writes[0] == {
        EXCLUDE: ZERO, HISTORY: ZERO, CLOUD: ZERO, win.CF_UNICODETEXT: _wide("secret"),
    }


def test_the_users_unmarked_text_is_restored_unmarked(monkeypatch):
    fake = _Win32()
    fake.seed({win.CF_UNICODETEXT: _wide("mine")})
    _paste(monkeypatch, fake)
    assert fake.writes[-1] == {win.CF_UNICODETEXT: _wide("mine")}


@pytest.mark.parametrize(
    "marks", [{EXCLUDE: ZERO}, {HISTORY: ZERO, CLOUD: ONE}, {HISTORY: ONE}]
)
def test_the_users_own_marks_are_restored(monkeypatch, marks):
    fake = _Win32()
    fake.seed({win.CF_UNICODETEXT: _wide("mine"), **marks})
    _paste(monkeypatch, fake)
    assert fake.writes[-1] == {win.CF_UNICODETEXT: _wide("mine"), **marks}


def test_a_refused_mark_leaves_the_text_off_the_clipboard(monkeypatch):
    fake = _Win32(refuse=CLOUD)
    with pytest.raises(OSError):
        _paste(monkeypatch, fake)
    assert win.CF_UNICODETEXT not in fake.writes[0]
    assert len(fake.freed) == 2  # the refused mark and the text, never handed over


@pytest.mark.skipif(not hasattr(ctypes, "WinDLL"), reason="needs the Win32 loader")
def test_register_clipboard_format_is_typed():
    import ctypes.wintypes as wintypes

    register = win._load_clipboard_user32().RegisterClipboardFormatW
    assert register.restype is wintypes.UINT
    assert register.argtypes == [wintypes.LPCWSTR]


def test_a_new_wl_copy_is_asked_to_mark_the_text():
    calls: list[list[str]] = []
    copied = set_clipboard(
        "hi", runner=lambda cmd, **_k: calls.append(cmd), candidates=[["wl-copy", "--"]]
    )
    assert copied
    assert calls == [["wl-copy", "--sensitive", "--", "hi"]]


def test_an_old_wl_copy_still_copies(monkeypatch):
    monkeypatch.setattr("yazses.system.clipboard._sensitive_unsupported", False)
    calls: list[list[str]] = []

    def run(cmd, **_k):
        calls.append(cmd)
        if "--sensitive" in cmd:
            raise subprocess.CalledProcessError(1, cmd)

    assert set_clipboard("hi", runner=run, candidates=[["wl-copy", "--"]])
    # Not necessarily the last call: the `wl-copy --help` probe follows the copy.
    assert calls[1] == ["wl-copy", "--", "hi"]


@pytest.mark.parametrize(
    ("usage", "asked_again"),
    [
        (b"  -p, --primary  Use the primary clipboard.", False),
        (b"  -p, --primary\n  -o, --sensitive", True),
        (b"", True),
    ],
)
def test_a_wl_copy_without_the_option_is_asked_once(monkeypatch, usage, asked_again):
    monkeypatch.setattr("yazses.system.clipboard._sensitive_unsupported", False)
    calls: list[list[str]] = []

    def run(cmd, **_k):
        calls.append(cmd)
        if "--sensitive" in cmd:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=usage, stderr=b"")

    for _ in range(2):
        assert set_clipboard("hi", runner=run, candidates=[["wl-copy", "--"]])
    assert sum("--sensitive" in c for c in calls) == (2 if asked_again else 1)
