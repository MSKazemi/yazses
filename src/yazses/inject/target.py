"""Detect whether the focused UI element accepts text — the "text target" guard.

Dictation silently fails when you speak with no editable field focused: the transcript is
typed into a window that ignores it (or nowhere). This module answers "is there a text
target?" so the daemon can warn (yellow tray) and copy the transcript to the clipboard
instead of typing it into the wrong place.

Answer is tri-state: ``True`` (editable text focused), ``False`` (no text target), ``None``
(unknown → treat as OK, never false-alarm). Precedence: AT-SPI (reliable, opt-in) → xdotool
best-effort → ``None``. All pieces are import-guarded and injectable, so the pure logic
unit-tests without pyatspi, X11, or a running desktop.
"""
from __future__ import annotations

import contextlib
import importlib
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping

from yazses.fieldaware.profile import profile_for_role

log = logging.getLogger(__name__)

# AT-SPI role names (``getRoleName()``) that accept typed text even without the EDITABLE
# state (terminals, document bodies). STATE_EDITABLE is the primary signal; this backstops it.
_EDITABLE_ROLES = frozenset(
    {
        "text",
        "entry",
        "password text",
        "terminal",
        "document text",
        "document frame",
        "document web",
        "paragraph",
        "spin button",
    }
)


# Bounds on the walk up to an element's window, and on the password fields remembered
# for windows the user may come back to.
_MAX_DEPTH = 32
_MAX_PASSWORD_WINDOWS = 16


def _window_of(accessible) -> object | None:
    """The child of the application that contains ``accessible``, or None."""
    try:
        node = accessible
        for _ in range(_MAX_DEPTH):
            parent = node.parent
            if parent is None:
                return None
            if parent.getRoleName() == "application":
                return node
            node = parent
    except Exception:
        pass  # no accessible tree: report no application
    return None


def _app_of(accessible) -> object | None:
    try:
        return accessible.getApplication()
    except Exception:
        return None


def is_editable_role(role_name: str, editable: bool) -> bool:
    """Whether an accessible with ``role_name`` and STATE_EDITABLE=``editable`` takes text."""
    if editable:
        return True
    return (role_name or "").strip().lower() in _EDITABLE_ROLES


def _x11_a11y_address(display_name: str) -> str | None:
    """The ``AT_SPI_BUS`` property of the X root window; "" if unset, None if unreadable."""
    try:
        from Xlib import X
        from Xlib import display as xdisplay

        # libatspi drops the screen suffix, so it reads the first screen's root.
        connection = xdisplay.Display(re.sub(r"\.\d+$", "", display_name))
        try:
            root = connection.screen(0).root
            prop = root.get_full_property(
                connection.intern_atom("AT_SPI_BUS"), X.AnyPropertyType
            )
        finally:
            connection.close()
        if prop is None:
            return ""
        value = prop.value
        return value.decode(errors="replace") if isinstance(value, bytes) else str(value)
    except Exception:
        return None


def _session_a11y_address() -> str | None:
    """Ask ``org.a11y.Bus`` on the session bus; "" if it does not answer, None if untestable.

    A private connection, closed afterwards. ``Gio.bus_get_sync`` hands out a shared one
    with exit-on-close set and keeps it open, so the session bus going away would send
    the daemon SIGTERM.
    """
    try:
        # By name: PyGObject is a system package with no stubs.
        repository = importlib.import_module("gi.repository")
        Gio, GLib = repository.Gio, repository.GLib
    except Exception:
        return None
    try:
        flags = Gio.DBusConnectionFlags
        bus = Gio.DBusConnection.new_for_address_sync(
            Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None),
            flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION,
            None, None,
        )
        try:
            bus.set_exit_on_close(False)
            reply = bus.call_sync(
                "org.a11y.Bus", "/org/a11y/bus", "org.a11y.Bus", "GetAddress",
                None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 2000, None,
            )
        finally:
            with contextlib.suppress(Exception):
                bus.close_sync(None)
        return str(reply.unpack()[0])
    except Exception:
        return ""


def atspi_bus_reachable(environ: Mapping[str, str] | None = None) -> bool | None:
    """Whether an AT-SPI accessibility bus is advertised here; None if untestable.

    pyatspi imports, and its listener thread starts, with no bus at all, so
    ``available()`` alone cannot tell. This looks where libatspi looks, in its order:
    ``AT_SPI_BUS_ADDRESS``, the X root window (X11 sessions only), the session bus.
    """
    env = os.environ if environ is None else environ
    if env.get("AT_SPI_BUS_ADDRESS"):
        return True
    x11: str | None = ""
    if env.get("DISPLAY") and env.get("WAYLAND_DISPLAY") is None:
        x11 = _x11_a11y_address(env.get("AT_SPI_DISPLAY") or env["DISPLAY"])
        if x11:
            return True
    address = _session_a11y_address()
    if address:
        return True
    # An unreadable X property might have held the address: unknown, not absent.
    return None if address is None or x11 is None else False


def field_role_blocker() -> str | None:
    """Why the focused field's role cannot be read here, or None when it can.

    Field-Aware Dictation recognises a password field by its role alone, so any reason
    returned here means password fields are not refused.
    """
    try:
        available = AtspiFocusTracker.available()
    except Exception:
        available = False
    if not available:
        if sys.platform.startswith(("win", "darwin", "cygwin")):
            return "field roles are read through AT-SPI, which this OS does not have"
        return (
            "the AT-SPI Python bindings (pyatspi) are not installed "
            "(apt install python3-pyatspi gir1.2-atspi-2.0)"
        )
    if atspi_bus_reachable() is False:
        return "no AT-SPI accessibility bus answers in this session (is at-spi2-core running?)"
    return None


class AtspiFocusTracker:
    """Background AT-SPI listener caching whether the focused element is editable text.

    Runs the pyatspi event loop on a daemon thread and updates a cached tri-state on every
    focus change, so ``has_text_target()`` is an instant read at hold-start. Entirely
    import-guarded: with no pyatspi / accessibility bus it simply never becomes available
    and the caller falls back to the xdotool heuristic.
    """

    def __init__(self) -> None:
        self._editable: bool | None = None
        self._app_class: str = ""
        # The focused element's AT-SPI role name, kept for Field-Aware Dictation
        # (ADR-v2-047). It was already read to compute `_editable` and then thrown
        # away; a password field and a plain entry are both "editable text", so the
        # tri-state cannot tell them apart and the role is the only thing that can.
        self._role: str = ""
        # The focused accessible and its application, kept only to tell whether a
        # later "lost focus" event is about what is cached here.
        self._source: object | None = None
        self._app: object | None = None
        self._window: object | None = None
        # Password fields by window (by application if the window is unknown), oldest
        # first. A toolkit need not re-announce a field when its window comes back,
        # and that field must still refuse dictation.
        self._passwords: list[tuple[object, tuple]] = []
        self._thread: threading.Thread | None = None
        self._started = False

    @staticmethod
    def available() -> bool:
        try:
            import pyatspi  # noqa: F401
        except Exception:
            return False
        return True

    def start(self) -> bool:
        if self._started:
            return True
        try:
            import pyatspi
        except Exception as exc:
            log.debug("AT-SPI unavailable (%s); using best-effort target detection.", exc)
            return False

        def _on_focus(event) -> None:
            self.on_focus_event(event, pyatspi.STATE_EDITABLE)

        def _run() -> None:
            try:
                pyatspi.Registry.registerEventListener(
                    _on_focus, "object:state-changed:focused"
                )
                pyatspi.Registry.registerEventListener(_on_focus, "focus")
                pyatspi.Registry.registerEventListener(
                    self.on_window_deactivate, "window:deactivate"
                )
                pyatspi.Registry.registerEventListener(
                    self.on_window_activate, "window:activate"
                )
                pyatspi.Registry.start()  # blocks on the GLib main loop
            except Exception as exc:
                log.debug("AT-SPI registry loop ended: %s", exc)

        self._thread = threading.Thread(target=_run, name="atspi-focus", daemon=True)
        self._thread.start()
        self._started = True
        log.info("AT-SPI focus tracker started (precise text-target detection).")
        return True

    def on_focus_event(self, event, editable_state: object) -> None:
        """Cache what gained focus; forget it when it loses focus.

        ``object:state-changed:focused`` fires on both gain (detail1 == 1) and loss.
        A password field is not forgotten on a loss or an unreadable focus: toolkits
        send those around window switches too, and only a readable new focus or
        another window says the user is really somewhere else.
        """
        try:
            if getattr(event, "detail1", 1) != 1:
                lost = str(getattr(event, "type", "")).startswith("object:state-changed:focused")
                # Only the element we cached: its loss can arrive after the next gain.
                if lost and event.source == self._source and not self._on_password():
                    self._forget()
                return
            src = event.source
            role = src.getRoleName()
            editable = src.getState().contains(editable_state)
        except Exception:
            # Focus moved somewhere unreadable: the old answer no longer describes it.
            # (Transient AT-SPI errors must never break the listener.)
            app = _app_of(getattr(event, "source", None))
            elsewhere = app is not None and self._app is not None and app != self._app
            if elsewhere or not self._on_password():
                self._forget()
            return
        try:
            app = src.getApplication()
            name = (app.getName() or "") if app else ""
        except Exception:
            app, name = None, ""
        window = _window_of(src)
        state = (src, app, window, is_editable_role(role, editable), role or "", name)
        self._restore(state)
        self._passwords = [
            (key, held) for key, held in self._passwords if key != window and key != app
        ]
        key = window if window is not None else app
        if key is not None and self._on_password():
            self._passwords.append((key, state))
            del self._passwords[:-_MAX_PASSWORD_WINDOWS]

    def on_window_deactivate(self, event) -> None:
        """A window lost focus, so whatever was cached from it is stale.

        This is the only notice we get when focus moves to an application that sends
        no accessibility events. Without it the previous field's answer stays, and
        dictation can be diverted or refused because of a window the user has left.
        """
        source = getattr(event, "source", None)
        app = _app_of(source)
        # A late event from another application or window must not erase the newer answer.
        if app is not None and self._app is not None and app != self._app:
            return
        window = _window_of(source)
        if window is not None and self._window is not None and window != self._window:
            return
        self._forget()

    def on_window_activate(self, event) -> None:
        """Bring back the password field of a window the user has returned to."""
        window = getattr(event, "source", None)
        if window is None:
            return
        app = _app_of(window)
        for key, state in self._passwords:
            if key == window or (app is not None and key == app):
                # Already there means a newer focus event answered first.
                if self._window != window:
                    self._restore(state)
                return
        # No password field here, and what is cached belongs somewhere else.
        if self._window is not None:
            if window != self._window:
                self._forget()
        elif app is not None and self._app is not None and app != self._app:
            self._forget()

    def _on_password(self) -> bool:
        return bool(self._role) and profile_for_role(self._role).refuse

    def _restore(self, state: tuple) -> None:
        (self._source, self._app, self._window,
         self._editable, self._role, self._app_class) = state

    def _forget(self) -> None:
        """Back to unknown, which never blocks."""
        self._restore((None, None, None, None, "", ""))

    def has_text_target(self) -> bool | None:
        return self._editable

    def get_app_class(self) -> str:
        return self._app_class

    def get_role(self) -> str:
        """The focused element's AT-SPI role name, or ``""`` when unknown."""
        return self._role

    def stop(self) -> None:
        try:
            import pyatspi

            pyatspi.Registry.stop()
        except Exception:
            pass


def xdotool_target_ok(
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    env: dict[str, str] | None = None,
) -> bool | None:
    """Best-effort (X11): ``False`` when no real window is focused, else ``None`` (unknown).

    Cannot tell whether a *field* inside a focused app has the caret — only AT-SPI can — so
    it stays conservative: it reports a definite "no target" only when there is no focused
    window at all (desktop/root), and ``None`` otherwise so we never false-alarm.
    """
    env = env if env is not None else dict(os.environ)
    if not env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return None  # not plain X11 → can't use xdotool reliably
    if not shutil.which("xdotool"):
        return None
    try:
        proc = runner(
            ["xdotool", "getwindowfocus", "getwindowname"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except Exception:
        return None
    if getattr(proc, "returncode", 0) != 0:
        return False  # no focused window → nowhere to type
    name = (getattr(proc, "stdout", "") or "").strip()
    if not name:
        return False
    return None  # a window is focused; can't tell if a text field is


def xdotool_app_class(
    runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    env: dict[str, str] | None = None,
) -> str:
    """Best-effort (X11) get window class."""
    env = env if env is not None else dict(os.environ)
    if not env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"):
        return ""
    if not shutil.which("xdotool"):
        return ""
    try:
        proc = runner(
            ["xdotool", "getwindowfocus", "getwindowclassname"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except Exception:
        return ""
    if getattr(proc, "returncode", 0) != 0:
        return ""
    return (getattr(proc, "stdout", "") or "").strip()


class TargetDetector:
    """Resolve whether there's a text target: AT-SPI first, then xdotool, then unknown.

    A platform ``block_probe`` outranks all three. It reports a window that *cannot*
    receive what we type, whatever its widgets accept (Windows: one running elevated,
    where UIPI drops the input and reports success). That is a definite "no", and
    ``last_block_reason`` says why, so the message can name the real cause.
    """

    def __init__(
        self,
        atspi: AtspiFocusTracker | None = None,
        xdotool_fn: Callable[[], bool | None] = xdotool_target_ok,
        xdotool_class_fn: Callable[[], str] = xdotool_app_class,
        block_probe: Callable[[], str | None] | None = None,
    ) -> None:
        self._atspi = atspi
        self._xdotool = xdotool_fn
        self._xdotool_class = xdotool_class_fn
        self._block_probe = block_probe
        self.last_block_reason: str | None = None

    def resolve(self) -> bool | None:
        self.last_block_reason = None
        if self._block_probe is not None:
            try:
                reason = self._block_probe()
            except Exception:
                reason = None  # cannot tell is not a block
            if reason:
                self.last_block_reason = reason
                return False
        if self._atspi is not None:
            result = self._atspi.has_text_target()
            if result is not None:
                return result
        try:
            return self._xdotool()
        except Exception:
            return None

    def get_field_role(self) -> str:
        """The focused element's role name, or ``""`` when nothing can report one.

        AT-SPI only. There is deliberately no xdotool fallback: X11 reports a *window*
        class, not the role of the focused widget inside it, so a fallback here could
        only ever guess — and the one caller that matters uses this to decide whether
        it is looking at a password box. Guessing "not a password field" is the exact
        wrong direction to be wrong in, so an unknown role stays unknown and
        Field-Aware Dictation stays inert.
        """
        if self._atspi is None:
            return ""
        try:
            return self._atspi.get_role() or ""
        except Exception:
            return ""

    def get_app_class(self) -> str:
        if self._atspi is not None:
            c = self._atspi.get_app_class()
            if c:
                return c
        try:
            return self._xdotool_class()
        except Exception:
            return ""
