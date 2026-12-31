"""X11 XGrabKey global hotkey backend.

Works under strict snap confinement (x11 interface) without needing
/dev/input access. X11-only — does not work on pure Wayland sessions.
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from yazses.inject.xdotool import grabbed_keycodes

log = logging.getLogger(__name__)

_KEY_SYM_MAP: dict[str, str] = {
    "space": "space",
    "right_ctrl": "Control_R",
    "left_ctrl": "Control_L",
    "right_alt": "Alt_R",
    "left_alt": "Alt_L",
    "right_meta": "Super_R",
    "left_meta": "Super_L",
    "right_shift": "Shift_R",
    "left_shift": "Shift_L",
    "right_option": "Alt_R",
    "left_option": "Alt_L",
}

_CHARACTER_KEYS: frozenset[str] = frozenset({"space"})

# X11 keysym of AltGr. Spelled as a number because python-xlib does not load the
# "xkb" keysym group by default.
_ISO_LEVEL3_SHIFT = 0xFE03
# The physical right Alt key: evdev keycodes, then the old `kbd` driver's.
_RIGHT_ALT_KEYCODES = (108, 113)


def resolve_grab_keycode(
    key_id: str,
    keysym: int,
    keysym_to_keycode: Callable[[int], int],
    keycode_to_keysym: Callable[[int, int], int],
) -> int:
    """The keycode to grab for *key_id*. Pure. Never returns 0.

    ``keysym_to_keycode`` returns 0 for a keysym the layout does not bind, and 0
    handed to ``XGrabKey`` is ``AnyKey``: the grab would take the whole keyboard
    from every application, or fail against the window manager's grabs and leave
    no hotkey. German, French and most other AltGr layouts have no ``Alt_R`` --
    their right Alt is ``ISO_Level3_Shift``, the same physical key. That keysym
    cannot be looked up by ``keysym_to_keycode``: standard XKB also binds it to
    the virtual ``<LVL3>`` key (92), which has the lower keycode and which no
    keyboard sends. So the physical key is asked what it is bound to.
    """
    keycode = keysym_to_keycode(keysym)
    if keycode:
        return keycode
    if key_id in ("right_alt", "right_option"):
        for keycode in _RIGHT_ALT_KEYCODES:
            if keycode_to_keysym(keycode, 0) != _ISO_LEVEL3_SHIFT:
                continue
            log.warning(
                "This keyboard layout's right Alt is AltGr. It is the dictation key, so "
                "AltGr characters are unavailable while YazSes runs; to keep them, run "
                "`yazses hotkey set right_ctrl` and `yazses restart`."
            )
            return keycode
    raise RuntimeError(
        f"The keyboard layout has no {key_id!r} key, so it cannot be the hotkey. "
        "Choose another, e.g. `yazses hotkey set right_ctrl`."
    )


class X11GrabHotkey:
    """Global hotkey via XGrabKey — works inside strict snap under x11 interface."""

    def __init__(
        self,
        key_id: str,
        threshold_ms: int,
        on_hold_start: Callable[[int], None],
        on_hold_end: Callable[[], None],
    ) -> None:
        name = key_id.lower()
        if name == "auto":
            name = "right_alt"
        if name not in _KEY_SYM_MAP:
            raise ValueError(
                f"Unknown hotkey {key_id!r}. Supported: {sorted(_KEY_SYM_MAP)} or 'auto'."
            )
        self._key_id = name
        self._key_sym_str = _KEY_SYM_MAP[name]
        self._produces_char = name in _CHARACTER_KEYS
        self._threshold_ms = threshold_ms
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end
        self._stop_event = threading.Event()
        self._timer: threading.Timer | None = None
        self._press_time: float | None = None
        self._recording = False
        self._leaked_count = 0
        # ``_fire_hold_start`` runs on a threading.Timer thread and ``_handle_release``
        # on the X listener thread. One lock serialises them -- including the user
        # callbacks -- so a release that arrives while ``on_hold_start`` is still
        # opening the microphone waits for it and then runs ``on_hold_end`` on a
        # recorder that is really recording, instead of racing it. ``_press_gen``
        # identifies the press a Timer belongs to, so one that fires after its press
        # was released (``Timer.cancel`` cannot stop a callback already running) is
        # recognised as stale and does nothing.
        self._lock = threading.Lock()
        self._press_gen = 0

    # ── public interface ──────────────────────────────────────────────────────

    def run(self) -> None:
        from Xlib import XK, X
        from Xlib import display as xdisplay

        d = xdisplay.Display()
        root = d.screen().root
        keysym = XK.string_to_keysym(self._key_sym_str)
        try:
            keycode = resolve_grab_keycode(
                self._key_id, keysym, d.keysym_to_keycode, d.keycode_to_keysym
            )
        except RuntimeError:
            d.close()
            raise
        # A refused grab (BadAccess: another program holds this key with some modifier)
        # arrives asynchronously and fails for every modifier at once; python-xlib
        # would only print it, leaving a hotkey that does nothing.
        refused: list[object] = []
        root.grab_key(
            keycode, X.AnyModifier, True, X.GrabModeAsync, X.GrabModeAsync,
            lambda error, _request: refused.append(error),
        )
        root.change_attributes(event_mask=X.KeyPressMask | X.KeyReleaseMask)
        d.sync()
        if refused:
            log.error(
                "X11 refused to grab %s, so the hotkey will not work: another program "
                "already uses it, alone or with a modifier. Choose another with "
                "`yazses hotkey set`, then `yazses restart`.",
                self._key_id,
            )
        else:
            grabbed_keycodes.add(keycode)
            log.info("X11GrabHotkey: listening on key=%s keycode=%d", self._key_sym_str, keycode)

        try:
            while not self._stop_event.is_set():
                if d.pending_events():
                    event = d.next_event()
                    if event.type == X.KeyPress and event.detail == keycode:
                        self._handle_press()
                    elif event.type == X.KeyRelease and event.detail == keycode:
                        # Detect X11 auto-repeat: KeyRelease immediately followed
                        # by KeyPress for the same key — ignore both.
                        if d.pending_events():
                            next_ev = d.next_event()
                            if next_ev.type == X.KeyPress and next_ev.detail == keycode:
                                continue  # auto-repeat, skip
                            # Anything else queued behind the release (another key
                            # pressed next) is not the hotkey and must not start a hold.
                            self._handle_release()
                        else:
                            self._handle_release()
                else:
                    self._stop_event.wait(timeout=0.01)
        finally:
            grabbed_keycodes.discard(keycode)
            self._cancel_timer()
            try:
                root.ungrab_key(keycode, X.AnyModifier)
                d.close()
            except Exception:
                pass

    def stop(self) -> None:
        self._cancel_timer()
        self._stop_event.set()

    @property
    def key_id(self) -> str:
        return self._key_id

    # ── internal ──────────────────────────────────────────────────────────────

    def _acquire(self) -> bool:
        """Take ``_lock``, but give up once ``stop()`` has been called.

        The lock is held across the user callbacks, so while ``on_hold_start`` is
        opening the microphone a plain ``with self._lock`` would park the listener
        thread in ``_handle_release`` with no way out: ``run()`` would never see
        ``_stop_event`` and the daemon could not be stopped. Waiting in short slices
        and re-checking the event keeps shutdown reachable.
        """
        while not self._lock.acquire(timeout=0.05):
            if self._stop_event.is_set():
                return False
        return True

    def _handle_press(self) -> None:
        if not self._acquire():
            return
        try:
            if self._press_time is not None:
                return  # already tracking a press
            self._press_time = time.monotonic()
            self._press_gen += 1
            if self._produces_char:
                self._leaked_count += 1
                delay = self._threshold_ms / 1000.0
            else:
                # A modifier types nothing, so there is no tap to tell from a hold: start
                # at once, as the evdev and Windows backends do. Waiting out the threshold
                # only clipped the first words of speech, and in toggle mode (#869) it
                # made every press last hold_threshold_ms to count. Still on the Timer
                # thread, so opening the microphone never parks the X listener, and
                # `_handle_release` runs a start this Timer has not reached yet.
                delay = 0.0
            self._timer = threading.Timer(delay, self._fire_hold_start, args=(self._press_gen,))
            self._timer.start()
        finally:
            self._lock.release()

    def _handle_release(self) -> None:
        if not self._acquire():
            return
        try:
            self._cancel_timer()
            if (not self._produces_char and self._press_time is not None
                    and not self._recording):
                # A quick tap of a modifier whose zero-delay Timer has not run yet: the
                # tap still counts. Start here, under the lock, then end below; the late
                # Timer then finds no press and does nothing.
                self._recording = True
                self._on_hold_start(0)
            was = self._recording
            self._recording = False
            self._press_time = None
            self._leaked_count = 0
            if was:
                self._on_hold_end()
        finally:
            self._lock.release()

    def _fire_hold_start(self, press_gen: int | None = None) -> None:
        if not self._acquire():
            return
        try:
            if press_gen is not None and press_gen != self._press_gen:
                return  # a stale Timer: its press was already released
            if self._press_time is not None and not self._recording:
                self._recording = True
                self._on_hold_start(self._leaked_count if self._produces_char else 0)
        finally:
            self._lock.release()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
