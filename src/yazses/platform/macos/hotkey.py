"""macOS hotkey backend via CGEventTap.

The tap is created with ``kCGEventTapOptionListenOnly`` so the key still
reaches the focused application — same model as Linux's monitor-mode evdev.
For non-character modifier keys (Right Option, Right Ctrl) the leaked-character
backspace workaround is unnecessary and is suppressed at this layer.

**The daemon's callbacks never run on the tap thread.** ``on_hold_end``
transcribes, which takes seconds, and macOS can disable a tap whose callback
does not return (``kCGEventTapDisabledByTimeout``); events that happen while it
is disabled are not delivered. The callbacks are queued to one worker thread.
When a disabled notice arrives anyway, the tap is re-enabled and the key state
is read back, so a release lost in between still ends the hold.

**The ``space`` threshold is driven by a timer, not by auto-repeat**, which the
user can turn off (System Settings -> Keyboard -> Key repeat).

Threading: ``run()`` is intended to be called on the daemon's main thread; it
installs a runloop source and runs the thread's run loop, which blocks. Other
threads can call ``stop()`` to break out via ``CFRunLoopStop``. A ``stop()`` that
lands before the loop is running is remembered (see :func:`run_loop_until_stopped`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from yazses.hotkeys.callback_worker import CallbackWorker
from yazses.platform.base import HotkeyPermissionError

log = logging.getLogger(__name__)


# IOKit/IOLLEvent.h modifier bits (NX_DEVICE*KEYMASK). CGEventGetFlags returns
# a 64-bit mask whose low bits include these device-specific flags.
NX_DEVICELCTLKEYMASK = 0x00000001
NX_DEVICELSHIFTKEYMASK = 0x00000002
NX_DEVICERSHIFTKEYMASK = 0x00000004
NX_DEVICELCMDKEYMASK = 0x00000008
NX_DEVICERCMDKEYMASK = 0x00000010
NX_DEVICELALTKEYMASK = 0x00000020
NX_DEVICERALTKEYMASK = 0x00000040
NX_DEVICERCTLKEYMASK = 0x00002000

# Virtual key codes from HIToolbox/Events.h.
KVK_SPACE = 0x31


# key_id strings → either ("modifier", flag_mask) or ("key", virtual_keycode).
_KEY_MAP: dict[str, tuple[str, int]] = {
    "space": ("key", KVK_SPACE),
    "right_option": ("modifier", NX_DEVICERALTKEYMASK),
    "left_option": ("modifier", NX_DEVICELALTKEYMASK),
    "right_ctrl": ("modifier", NX_DEVICERCTLKEYMASK),
    "left_ctrl": ("modifier", NX_DEVICELCTLKEYMASK),
    "right_shift": ("modifier", NX_DEVICERSHIFTKEYMASK),
    "left_shift": ("modifier", NX_DEVICELSHIFTKEYMASK),
    "right_meta": ("modifier", NX_DEVICERCMDKEYMASK),
    "left_meta": ("modifier", NX_DEVICELCMDKEYMASK),
    # Linux compatibility aliases.
    "right_alt": ("modifier", NX_DEVICERALTKEYMASK),
    "left_alt": ("modifier", NX_DEVICELALTKEYMASK),
}


_CHARACTER_KEYS: frozenset[str] = frozenset({"space"})

# Virtual key code (HIToolbox/Events.h) of each modifier, by its flag bit: what
# CGEventSourceKeyState takes when a modifier's state has to be read back.
_MODIFIER_KEYCODES: dict[int, int] = {
    NX_DEVICERCMDKEYMASK: 0x36,
    NX_DEVICELCMDKEYMASK: 0x37,
    NX_DEVICELSHIFTKEYMASK: 0x38,
    NX_DEVICELALTKEYMASK: 0x3A,
    NX_DEVICELCTLKEYMASK: 0x3B,
    NX_DEVICERSHIFTKEYMASK: 0x3C,
    NX_DEVICERALTKEYMASK: 0x3D,
    NX_DEVICERCTLKEYMASK: 0x3E,
}

#: How long ``run()`` waits on the way out for a queued transcription to finish.
_CALLBACK_DRAIN_S = 30.0


def resolve_key_id(key_id: str, default: str = "right_option") -> tuple[str, str, int]:
    """Return (canonical_key_id, kind, value). 'auto' resolves to default."""
    name = key_id.lower()
    if name == "auto":
        name = default
    if name not in _KEY_MAP:
        raise ValueError(
            f"Unknown hotkey {key_id!r}. Supported: {sorted(_KEY_MAP)} or 'auto'."
        )
    kind, value = _KEY_MAP[name]
    return name, kind, value


#: Seconds one pass of the run loop may block before the stop flag is read again.
#: Bounds how long a stop that the run loop itself missed can go unnoticed; the
#: loop still wakes at once for key events and for a ``CFRunLoopStop`` it does see.
_STOP_POLL_S = 0.5


def run_loop_until_stopped(
    run_once: Callable[[], int],
    should_stop: Callable[[], bool],
    *,
    exit_codes: frozenset[int],
) -> None:
    """Run the run loop in bounded passes until asked to stop. Pure.

    ``CFRunLoopRun()`` returns only for a ``CFRunLoopStop`` that arrives while it
    is running: CoreFoundation keeps the stop request in per-run state that a new
    run starts fresh (CFRunLoop.c, ``__CFRunLoopPushPerRunData``; read from the
    open-source CF, UNVERIFIED on a Mac). So a ``stop()`` that landed during
    start-up -- after the daemon's last ``_stop_event`` check, while the Input
    Monitoring request or the tap creation was still in progress -- was lost, and
    the daemon blocked in the run loop for good with the permission it had read at
    start (#578: a daemon from an earlier session outlived Quit).

    *run_once* runs one bounded pass (``CFRunLoopRunInMode`` with a timeout) and
    returns its result code; *exit_codes* are the codes that end the loop the way
    ``CFRunLoopRun`` would end (stopped, or no sources left). *should_stop* is read
    before every pass, so a lost stop costs at most one pass.
    """
    while not should_stop():
        if run_once() in exit_codes:
            return


def _request_input_monitoring() -> bool:
    """Trigger the Input Monitoring prompt, and say whether it is granted now.

    Delegated to :class:`~yazses.platform.macos.permissions.MacosPermissions` so
    the prompt, the `doctor` row and the remedy text all read the same service
    through the same call. Never raises: the caller treats a failure here as
    "not granted" and lets the tap deliver the verdict.
    """
    try:
        from yazses.platform.macos.permissions import MacosPermissions

        return MacosPermissions().request_input_monitoring()
    except Exception:  # pragma: no cover - defensive
        log.exception("Input Monitoring request raised")
        return False


def tap_started_message(
    *, input_monitoring_granted: bool, key_id: str, kind: str
) -> tuple[int, str]:
    """The log line for a tap that was created, as ``(level, message)``.

    Pure, so the wording is testable without a Mac.

    ``CGEventTapCreate`` returning a tap is not proof that key events will arrive.
    #562's daemon log shows ``CGEventTap enabled`` four milliseconds after two
    warnings that the keyboard had been refused, and the hotkey did nothing. Saying
    only "enabled" there reads as a working hotkey in the one file the user is
    asked to paste. When Input Monitoring is not granted the line says so, at
    WARNING, and names the one remedy that is not "toggle it again".
    """
    if input_monitoring_granted:
        return logging.INFO, f"CGEventTap enabled for key_id={key_id} ({kind})"
    return logging.WARNING, (
        f"CGEventTap created for key_id={key_id} ({kind}), but macOS has not granted "
        "Input Monitoring to this process, so key presses may never reach YazSes. "
        "Allow it in System Settings -> Privacy & Security -> Input Monitoring, then "
        "run `yazses restart` (or quit YazSes from the menu bar and open it again)."
    )


def tap_failure_message(*, input_monitoring_granted: bool) -> str:
    """Explain a NULL ``CGEventTapCreate`` in terms of the grant that is missing.

    Pure, so the wording is testable without a Mac.

    The old message named Accessibility and nothing else, which on the first Mac
    this was ever run on was the one permission the user had already granted
    (#182). A keyboard tap needs **two** grants on macOS 10.15+, and NULL does
    not say which is absent -- so the message leads with whichever one we could
    actually determine, and never claims the other is fine.
    """
    if not input_monitoring_granted:
        return (
            "CGEventTapCreate returned NULL and macOS has not granted Input "
            "Monitoring to this process.\n"
            "Since macOS 10.15 the dictation key needs BOTH Input Monitoring and "
            "Accessibility; Accessibility alone is not enough.\n"
            "  System Settings -> Privacy & Security -> Input Monitoring -> enable YazSes\n"
            "Then quit and relaunch YazSes -- the grant is read when the tap is created.\n"
            "Run `yazses doctor` to see both permissions separately."
        )
    return (
        "CGEventTapCreate returned NULL even though Input Monitoring is granted.\n"
        "The other grant a keyboard tap needs is Accessibility:\n"
        "  System Settings -> Privacy & Security -> Accessibility -> enable YazSes\n"
        "Then quit and relaunch YazSes. Run `yazses doctor` to see both separately."
    )


class MacosHotkey:
    """HotkeyBackend implementation for macOS using CGEventTap."""

    def __init__(
        self,
        key_id: str,
        threshold_ms: int,
        on_hold_start: Callable[[int], None],
        on_hold_end: Callable[[], None],
    ) -> None:
        self._key_id, self._kind, self._value = resolve_key_id(key_id)
        self._produces_char = self._key_id in _CHARACTER_KEYS

        self._threshold_ms = threshold_ms
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end
        self._recording = False

        # Press/hold state, shared by the tap thread and the threshold timer.
        self._pressed = False
        self._leaked_count = 0
        self._timer: threading.Timer | None = None
        self._press_gen = 0  # a stale Timer must not start the next press early
        self._state_lock = threading.Lock()
        self._callbacks = CallbackWorker(f"yazses-hotkey-{self._key_id}")

        # Tracks the previous flagsChanged mask so we can derive press/release
        # for modifier keys.
        self._prev_flags: int = 0

        self._runloop = None  # Set when run() starts.
        self._tap = None
        self._loop_source = None
        self._stop_event = threading.Event()

    # ------------------------------------------------------------------
    # HotkeyBackend interface
    # ------------------------------------------------------------------

    def run(self) -> None:
        from Quartz import (  # type: ignore[import-not-found]
            CFMachPortCreateRunLoopSource,
            CFRunLoopAddSource,
            CFRunLoopGetCurrent,
            CFRunLoopRunInMode,
            CFRunLoopStop,  # noqa: F401  (used by stop())
            CGEventMaskBit,
            CGEventTapCreate,
            CGEventTapEnable,
            kCFRunLoopCommonModes,
            kCFRunLoopDefaultMode,
            kCFRunLoopRunFinished,
            kCFRunLoopRunStopped,
            kCGEventFlagsChanged,
            kCGEventKeyDown,
            kCGEventKeyUp,
            kCGEventTapOptionListenOnly,
            kCGHeadInsertEventTap,
            kCGSessionEventTap,
        )

        # A stop that arrived before run() was called: do not ask for a permission
        # or create a tap for a daemon that is already shutting down.
        if self._stop_event.is_set():
            log.info("Hotkey stop requested before the listener started; not starting it.")
            return

        if self._kind == "modifier":
            event_mask = CGEventMaskBit(kCGEventFlagsChanged)
        else:
            event_mask = CGEventMaskBit(kCGEventKeyDown) | CGEventMaskBit(kCGEventKeyUp)

        # Ask for Input Monitoring BEFORE creating the tap. Since macOS 10.15 an
        # observing keyboard tap needs this grant as well as Accessibility, and
        # requesting it is also what puts YazSes in the Input Monitoring list --
        # an app that never asks does not appear there, so "enable it in
        # Settings" was not advice anyone could act on (#182). Never fatal: the
        # tap below is the real test, and a refusal here still produces a NULL
        # tap with the fuller message.
        granted = _request_input_monitoring()

        self._tap = CGEventTapCreate(
            kCGSessionEventTap,
            kCGHeadInsertEventTap,
            kCGEventTapOptionListenOnly,
            event_mask,
            self._on_event,
            None,
        )
        if not self._tap:
            raise HotkeyPermissionError(tap_failure_message(input_monitoring_granted=granted))

        self._loop_source = CFMachPortCreateRunLoopSource(None, self._tap, 0)
        self._runloop = CFRunLoopGetCurrent()
        CFRunLoopAddSource(self._runloop, self._loop_source, kCFRunLoopCommonModes)
        CGEventTapEnable(self._tap, True)
        level, message = tap_started_message(
            input_monitoring_granted=granted, key_id=self._key_id, kind=self._kind
        )
        log.log(level, "%s", message)
        try:
            # Not CFRunLoopRun(): it would never see a stop() that landed between the
            # daemon's last check and this line (#578). The tap source is in the
            # common modes, which include the default mode.
            run_loop_until_stopped(
                lambda: CFRunLoopRunInMode(kCFRunLoopDefaultMode, _STOP_POLL_S, False),
                self._stop_event.is_set,
                exit_codes=frozenset({kCFRunLoopRunFinished, kCFRunLoopRunStopped}),
            )
        finally:
            self._teardown()

    def stop(self) -> None:
        self._stop_event.set()
        with self._state_lock:
            self._cancel_timer_locked()
        if self._runloop is not None:
            try:
                from Quartz import CFRunLoopStop  # type: ignore[import-not-found]

                CFRunLoopStop(self._runloop)
            except Exception:
                log.exception("CFRunLoopStop raised")

    @property
    def key_id(self) -> str:
        return self._key_id

    # ------------------------------------------------------------------
    # CGEventTap callback
    # ------------------------------------------------------------------

    def _on_event(self, _proxy, event_type: int, event, _refcon):  # noqa: ANN001
        # Quartz sometimes disables the tap after timeouts; re-enable it so
        # we keep receiving events.
        try:
            from Quartz import (  # type: ignore[import-not-found]
                CGEventTapEnable,
                kCGEventTapDisabledByTimeout,
                kCGEventTapDisabledByUserInput,
            )

            if event_type in (kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput):
                if self._tap is not None:
                    CGEventTapEnable(self._tap, True)
                self._resync()
                return event
        except ImportError:
            pass

        try:
            self._dispatch(event_type, event)
        except Exception:
            log.exception("Hotkey event dispatch raised")
        return event  # listen-only: pass the event through unchanged

    def _dispatch(self, event_type: int, event) -> None:  # noqa: ANN001
        from Quartz import (  # type: ignore[import-not-found]
            CGEventGetFlags,
            CGEventGetIntegerValueField,
            kCGEventFlagsChanged,
            kCGEventKeyDown,
            kCGEventKeyUp,
            kCGKeyboardEventKeycode,
        )

        if self._kind == "modifier" and event_type == kCGEventFlagsChanged:
            flags = int(CGEventGetFlags(event))
            was_set = bool(self._prev_flags & self._value)
            now_set = bool(flags & self._value)
            self._prev_flags = flags
            if now_set and not was_set:
                self._press()
            elif was_set and not now_set:
                self._release()
        elif self._kind == "key":
            if event_type not in (kCGEventKeyDown, kCGEventKeyUp):
                return
            keycode = int(CGEventGetIntegerValueField(event, kCGKeyboardEventKeycode))
            if keycode != self._value:
                return
            if event_type == kCGEventKeyDown:
                self._press()
            elif event_type == kCGEventKeyUp:
                self._release()

    def _resync(self) -> None:
        """End a press whose release happened while the tap was disabled."""
        with self._state_lock:
            if not self._pressed:
                return
        if self._key_is_down():
            return
        log.warning("The keyboard tap was disabled and the hotkey is now up; ending the hold.")
        if self._kind == "modifier":
            # Left set, this bit would make the next press look like no change.
            self._prev_flags &= ~self._value
        self._release()

    def _key_is_down(self) -> bool:
        """Whether the hotkey is down now. Unreadable counts as up: close the mic."""
        try:
            from Quartz import (  # type: ignore[import-not-found]
                CGEventSourceKeyState,
                kCGEventSourceStateCombinedSessionState,
            )

            keycode = self._value if self._kind == "key" else _MODIFIER_KEYCODES[self._value]
            return bool(CGEventSourceKeyState(kCGEventSourceStateCombinedSessionState, keycode))
        except Exception:
            log.exception("Could not read the hotkey state")
            return False

    def _press(self) -> None:
        """Handle a key-down. Repeats while held must not re-arm the timer."""
        with self._state_lock:
            if self._pressed:
                if self._produces_char:
                    self._leaked_count += 1  # each repeat types one more character
                return
            self._pressed = True
            self._press_gen += 1
            self._leaked_count = 1 if self._produces_char else 0
            if not self._produces_char:
                # A modifier types nothing, so there is no tap to tell from a hold:
                # start on key-down, as the evdev and Windows backends do. In toggle
                # mode (#869) this is also what lets a quick tap count.
                self._recording = True
                self._callbacks.submit(self._on_hold_start, 0)
                return
            self._timer = threading.Timer(
                self._threshold_ms / 1000.0, self._fire_hold_start, args=(self._press_gen,)
            )
            self._timer.daemon = True
            self._timer.start()

    def _fire_hold_start(self, press_gen: int) -> None:
        """Timer callback: the key has now been held for the full threshold."""
        with self._state_lock:
            if press_gen != self._press_gen or not self._pressed or self._recording:
                return
            self._recording = True
            self._callbacks.submit(self._on_hold_start, self._leaked_count)

    def _release(self) -> None:
        with self._state_lock:
            self._cancel_timer_locked()
            was_recording = self._recording
            self._recording = False
            self._pressed = False
            self._leaked_count = 0
            # Queued under the lock, as the start is, so queue order is state order.
            if was_recording:
                self._callbacks.submit(self._on_hold_end)

    def _cancel_timer_locked(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _teardown(self) -> None:
        with self._state_lock:
            self._cancel_timer_locked()
        # A release already seen still gets its transcription before run() returns.
        self._callbacks.close(join_timeout=_CALLBACK_DRAIN_S)
        try:
            from Quartz import (  # type: ignore[import-not-found]
                CFRunLoopRemoveSource,
                CGEventTapEnable,
                kCFRunLoopCommonModes,
            )
        except ImportError:
            return
        if self._tap is not None:
            try:
                CGEventTapEnable(self._tap, False)
            except Exception:
                pass
        if self._loop_source is not None and self._runloop is not None:
            try:
                CFRunLoopRemoveSource(self._runloop, self._loop_source, kCFRunLoopCommonModes)
            except Exception:
                pass
        self._tap = None
        self._loop_source = None
        self._runloop = None
