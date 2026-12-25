"""Windows hotkey backend via WH_KEYBOARD_LL low-level keyboard hook.

The hook runs on the thread that calls ``SetWindowsHookExW``; that thread
must pump messages with ``GetMessageW`` for the callback to fire. ``run()``
installs the hook and enters the message loop; ``stop()`` posts ``WM_QUIT``
to the loop, which is thread-safe.

Right Ctrl vs Left Ctrl: the low-level hook reports distinct virtual keys
(VK_RCONTROL vs VK_LCONTROL), so a simple vk-code comparison suffices —
no need to inspect ``LLKHF_EXTENDED``.

**The hold threshold is driven by a timer, not by key events.** Windows only
delivers repeated ``WM_KEYDOWN`` for typematic keys, and modifier keys — which
is every hotkey we support except ``space`` — do not repeat while held. An
implementation that re-checks the elapsed time only when another key event
arrives therefore never fires for the default ``right_ctrl``: the single
keydown arrives at t=0, when no threshold has elapsed yet, and the next event
is the keyup. Even for ``space``, which does repeat, the first repeat is gated
on the user's typematic *repeat delay* (250–1000 ms, and disableable entirely
via Accessibility → Filter Keys), so the configured threshold would be
silently replaced by an OS setting. Arming a ``threading.Timer`` on the initial
press — the same approach the X11 backend uses in
``platform/linux/hotkey_xgrab.py`` — makes the threshold mean what it says on
every key and every machine.

**The daemon's callbacks never run on the hook thread.** Windows calls a
low-level hook synchronously, once per keystroke, for *every* application, and
waits up to ``LowLevelHooksTimeout`` (about 300 ms by default) before giving up
on it. ``on_hold_end`` transcribes, which takes seconds. Run inline, it froze
the whole keyboard for that long: measured on Windows 11 22H2, every key typed
in any application waited the full timeout, one after another — ten keys typed
during a 4 s transcription arrived 3.5 s late — and other programs' hooks
(AutoHotkey, PowerToys) never saw those keys at all, because a timed-out event
skips the rest of the chain. The hook now only updates the press/hold state and
hands the callbacks to one worker thread, which runs them in order: a hold
always starts before it ends, as it does on Linux, where evdev buffers events
while the listener thread is busy.
"""

from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time
from collections.abc import Callable
from ctypes import wintypes

from yazses.platform.windows.injector import INJECTED_TAG

log = logging.getLogger(__name__)


# WinAPI constants
WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
PM_NOREMOVE = 0x0000

# Virtual key codes (subset; see Microsoft "Virtual-Key Codes" docs).
VK_BACK = 0x08
VK_SPACE = 0x20
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C


_KEY_MAP: dict[str, int] = {
    "space": VK_SPACE,
    "right_ctrl": VK_RCONTROL,
    "left_ctrl": VK_LCONTROL,
    "right_shift": VK_RSHIFT,
    "left_shift": VK_LSHIFT,
    "right_alt": VK_RMENU,
    "left_alt": VK_LMENU,
    "right_meta": VK_RWIN,
    "left_meta": VK_LWIN,
    # macOS naming compatibility.
    "right_option": VK_RMENU,
    "left_option": VK_LMENU,
}

_CHARACTER_KEYS: frozenset[str] = frozenset({"space"})


def resolve_key_id(key_id: str, default: str = "right_ctrl") -> tuple[str, int]:
    """Return (canonical_key_id, vk_code). 'auto' resolves to default."""
    name = key_id.lower()
    if name == "auto":
        name = default
    if name not in _KEY_MAP:
        raise ValueError(
            f"Unknown hotkey {key_id!r}. Supported: {sorted(_KEY_MAP)} or 'auto'."
        )
    return name, _KEY_MAP[name]


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


# CALLBACK prototype: LRESULT __stdcall LowLevelKeyboardProc(int, WPARAM, LPARAM)
_LRESULT = ctypes.c_ssize_t
_LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
    _LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
) if hasattr(ctypes, "WINFUNCTYPE") else None


def _load_user32():
    """Return user32 with `use_last_error` and correct 64-bit prototypes.

    Two things this fixes over a bare ``ctypes.windll.user32``:

    * ``ctypes.get_last_error()`` only ever returns a meaningful value when the
      library was opened with ``use_last_error=True``. Read off ``windll`` it is
      a private ctypes copy that nothing ever wrote to, so every "lastError=..."
      in a failure message was reporting 0 regardless of the real error.
    * Without an explicit ``restype``, ctypes assumes the return value is a C
      ``int``. ``SetWindowsHookExW`` and ``GetModuleHandleW`` return pointers,
      so on 64-bit Windows their handles are silently truncated to 32 bits —
      after which ``UnhookWindowsHookEx`` and ``CallNextHookEx`` are handed a
      corrupt handle.
    """
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetWindowsHookExW.restype = wintypes.HHOOK
    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int, _LowLevelKeyboardProc, wintypes.HINSTANCE, wintypes.DWORD
    ]
    user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
    user32.CallNextHookEx.restype = _LRESULT
    user32.CallNextHookEx.argtypes = [
        wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
    ]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
    ]
    user32.PeekMessageW.restype = wintypes.BOOL
    user32.PeekMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
        wintypes.UINT,
    ]
    user32.PostThreadMessageW.restype = wintypes.BOOL
    user32.PostThreadMessageW.argtypes = [
        wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    return user32


def _load_kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    kernel32.GetCurrentThreadId.argtypes = []
    return kernel32


class _CallbackWorker:
    """Runs the hold callbacks in order, on one thread that is not the hook's.

    Started on first use rather than in ``run()``, so the press/hold state
    machine behaves the same whether or not a hook is installed. ``close()``
    lets queued work finish — a release already seen still gets its
    transcription — and a later ``submit`` starts a fresh thread with a fresh
    queue, so nothing from before a restart leaks into it.
    """

    def __init__(self, name: str) -> None:
        self._name = name
        self._lock = threading.Lock()
        self._queue: queue.SimpleQueue | None = None
        self._thread: threading.Thread | None = None

    def submit(self, fn: Callable[..., None], *args) -> None:
        with self._lock:
            work = self._queue
            if work is None:
                work = self._queue = queue.SimpleQueue()
                self._thread = threading.Thread(
                    target=self._loop, args=(work,), name=self._name, daemon=True
                )
                self._thread.start()
            work.put((fn, args))

    def close(self) -> None:
        with self._lock:
            if self._queue is not None:
                self._queue.put(None)
            self._thread = None
            self._queue = None

    @staticmethod
    def _loop(work: queue.SimpleQueue) -> None:
        while True:
            item = work.get()
            if item is None:
                return
            fn, args = item
            try:
                fn(*args)
            except Exception:
                log.exception("Hotkey callback raised")


class WindowsHotkey:
    """HotkeyBackend implementation for Windows."""

    def __init__(
        self,
        key_id: str,
        threshold_ms: int,
        on_hold_start: Callable[[int], None],
        on_hold_end: Callable[[], None],
    ) -> None:
        self._key_id, self._vk = resolve_key_id(key_id)
        self._produces_char = self._key_id in _CHARACTER_KEYS

        self._threshold_ms = threshold_ms
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end

        # Press/hold state. `_press_time` is the "a press is being tracked"
        # flag; `_timer` fires the hold once the threshold elapses.
        self._press_time: float | None = None
        self._leaked_count = 0
        self._recording = False
        self._timer: threading.Timer | None = None
        self._state_lock = threading.Lock()
        self._callbacks = _CallbackWorker(f"yazses-hotkey-{self._key_id}")

        self._user32 = None
        self._hook_handle: int | None = None
        self._hook_thread_id: int | None = None
        self._hook_proc = None  # Strong ref so the C callback isn't GC'd.
        # A stop() that lands before run() has a message queue has nothing to post to.
        self._stop_requested = threading.Event()

    # ------------------------------------------------------------------

    def run(self) -> None:
        if _LowLevelKeyboardProc is None:
            raise RuntimeError("WINFUNCTYPE unavailable; not running on Windows.")

        user32 = self._user32 = _load_user32()
        kernel32 = _load_kernel32()

        # PostThreadMessageW fails for a thread that has no message queue, and Windows
        # creates one only at the thread's first User/GDI call. Make that call before
        # publishing the thread id, so a stop() that sees the id can always post to it.
        # A stop() that did not see it has set the event checked just below.
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_NOREMOVE)
        self._hook_thread_id = kernel32.GetCurrentThreadId()
        if self._stop_requested.is_set():
            self._teardown()
            return

        # Build and pin the callback.
        self._hook_proc = _LowLevelKeyboardProc(self._on_hook)

        h_module = kernel32.GetModuleHandleW(None)
        self._hook_handle = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, self._hook_proc, h_module, 0
        )
        if not self._hook_handle:
            err = ctypes.get_last_error()
            raise OSError(
                f"SetWindowsHookExW failed (lastError={err}). A low-level keyboard "
                "hook needs an interactive desktop session; it is unavailable in "
                "services and over some remote-desktop configurations."
            )

        log.info("WH_KEYBOARD_LL installed for key_id=%s (vk=0x%x)", self._key_id, self._vk)

        try:
            while True:
                rv = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if rv == 0:  # WM_QUIT
                    break
                if rv == -1:
                    err = ctypes.get_last_error()
                    raise OSError(f"GetMessageW failed (lastError={err})")
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        finally:
            self._teardown()

    def stop(self) -> None:
        self._stop_requested.set()
        self._cancel_timer()
        if self._hook_thread_id is None:
            return
        try:
            user32 = self._user32 or _load_user32()
            user32.PostThreadMessageW(self._hook_thread_id, WM_QUIT, 0, 0)
        except Exception:
            log.exception("PostThreadMessageW(WM_QUIT) failed")

    @property
    def key_id(self) -> str:
        return self._key_id

    # ------------------------------------------------------------------

    def _on_hook(self, n_code: int, w_param: int, l_param: int) -> int:
        try:
            if n_code >= 0:
                kbd = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT))[0]
                # Skip our own SendInput traffic. A command sequence containing
                # Ctrl would otherwise look like the user pressing the hotkey,
                # and the daemon would trigger itself. The Linux backend avoids
                # the same loop by refusing to listen on ydotool/uinput devices.
                injected = int(kbd.dwExtraInfo or 0) == INJECTED_TAG
                if not injected and int(kbd.vkCode) == self._vk:
                    if w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                        self._press()
                    elif w_param in (WM_KEYUP, WM_SYSKEYUP):
                        self._release()
        except Exception:
            log.exception("Hook callback raised")
        # Always pass through; we listen, we never block.
        user32 = self._user32
        if user32 is None:  # pragma: no cover - hook can't fire before run()
            return 0
        return user32.CallNextHookEx(self._hook_handle or 0, n_code, w_param, l_param)

    # ---- press/hold state machine (pure enough to unit-test) -------------

    def _press(self) -> None:
        """Handle a keydown. Repeats while held must not re-arm the timer."""
        with self._state_lock:
            if self._press_time is not None:
                # Typematic repeat while still held. A character key leaks one
                # more character into the focused app per repeat, so keep
                # counting — that count is what gets backspaced away.
                if self._produces_char:
                    self._leaked_count += 1
                return
            self._press_time = time.monotonic()
            self._leaked_count = 1 if self._produces_char else 0

            if not self._produces_char:
                # A modifier types nothing, so there is no tap to tell apart
                # from a hold and nothing to wait for. Starting immediately is
                # what platform/linux/evdev_hold.py does, for the reason it
                # records there: waiting out the threshold on a modifier only
                # clips the first words of speech. The pre-speech padding is a
                # silence lead-in, not a buffer of real audio, so anything said
                # before the hold starts is simply lost.
                self._recording = True
                self._timer = None
                on_start = self._on_hold_start
            else:
                # A character key has already typed something by the time we
                # see it, so tap-vs-hold genuinely needs the threshold. Use a
                # timer rather than waiting for the next repeat event: typematic
                # delay is a user setting (250 ms–1 s), which would otherwise
                # silently redefine hold_threshold_ms per machine.
                timer = threading.Timer(self._threshold_ms / 1000.0, self._fire_hold_start)
                timer.daemon = True
                self._timer = timer
                on_start = None

        if on_start is not None:
            self._callbacks.submit(on_start, 0)
        elif self._timer is not None:
            self._timer.start()

    def _release(self) -> None:
        self._cancel_timer()
        with self._state_lock:
            was_recording = self._recording
            self._recording = False
            self._press_time = None
            self._leaked_count = 0
        if was_recording:
            self._callbacks.submit(self._on_hold_end)

    def _fire_hold_start(self) -> None:
        """Timer callback: the key has now been held for the full threshold.

        Queued like every other callback rather than run on the timer thread,
        so a release that lands while it is starting cannot overtake it.
        """
        with self._state_lock:
            if self._press_time is None or self._recording:
                return  # released before the threshold, or already recording
            self._recording = True
            leaked = self._leaked_count if self._produces_char else 0
        self._callbacks.submit(self._on_hold_start, leaked)

    def _cancel_timer(self) -> None:
        with self._state_lock:
            timer, self._timer = self._timer, None
        if timer is not None:
            timer.cancel()

    def _teardown(self) -> None:
        self._cancel_timer()
        if self._hook_handle is not None:
            try:
                user32 = self._user32 or _load_user32()
                user32.UnhookWindowsHookEx(self._hook_handle)
            except Exception:
                log.exception("UnhookWindowsHookEx failed")
            self._hook_handle = None
        self._hook_thread_id = None
        self._hook_proc = None
        self._callbacks.close()
