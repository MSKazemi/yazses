"""Linux system-tray indicator, built on PySide6 ``QSystemTrayIcon``.

A ``TrayBackend`` implementation (``run``/``set_state``/``stop``) driven by the generic
``yazses.tray.app`` runner: the app polls the daemon ``status`` on a worker thread and
calls ``set_state``; ``run`` owns the Qt event loop. PySide6 is already a base dependency
(the overlay uses it) so this adds nothing new.

The icon shows daemon state (and flags a live silent-streak in orange); the click-menu —
rebuilt fresh each time it opens — offers the one fix for a reported problem, opens the
graphical window or its settings, lets you pick/pin the input microphone, re-calibrate,
restart/stop the daemon, reach the docs and the issue tracker, see which version is
running, and check for a newer one. On GNOME/AppIndicator the
menu is the *primary* interaction (shown on click via ``setContextMenu``); left-click
activation isn't delivered there.

Unlike the macOS/Windows trays where quitting the tray stops the daemon, "Quit tray" here
only closes the icon — dictation keeps running; a separate "Stop daemon" item stops it.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from yazses.platform.base import TrayModel

if TYPE_CHECKING:
    from yazses.tray.controller import TrayController

log = logging.getLogger(__name__)

_ICON_PX = 64


def _daemon_words(res: dict, fallback: str) -> str:
    """The daemon's own explanation of a refusal or failure, else *fallback*.

    The daemon names its failure `reason` (a refusal) or `error` (an exception, or a
    client that could not reach it). Either is shown verbatim.
    """
    return str(res.get("reason") or res.get("error") or fallback)


class LinuxTray:
    """TrayBackend for Linux, backed by a PySide6 QSystemTrayIcon."""

    #: What this tray imports (`tray/launch.py`). Linux reaches it through a factory
    #: function, which declares nothing, so the same default applies there.
    RUNTIME_MODULES: tuple[str, ...] = ("PySide6",)

    def __init__(self) -> None:
        # The Qt objects are typed ``Any`` on purpose: PySide6 is imported lazily
        # inside run(), so naming QApplication/QSystemTrayIcon here would drag the
        # import back to module scope and break importing this module without it.
        self._app: Any = None
        self._tray: Any = None
        self._bridge: Any = None  # QObject carrying a thread-safe state Signal
        self._latest: dict = {}
        self._lock = threading.Lock()
        self._controller: TrayController | None = None
        # From the last status poll: Restart and Stop warn that a recording ends.
        self._meeting_active = False

    # ---- TrayBackend protocol ---------------------------------------------

    def run(self, on_quit: Callable[[], None]) -> None:
        try:
            from PySide6.QtCore import QObject, Signal
            from PySide6.QtWidgets import QApplication, QSystemTrayIcon
        except ImportError as exc:  # pragma: no cover - PySide6 is the desktop extra
            from yazses.system.remedy import install_hint

            hint = install_hint("desktop", feature="tray")
            raise RuntimeError(
                "The tray needs PySide6, which is not installed. "
                + (f"{hint}\n" if hint else "")
                + "Or run the daemon without the tray."
            ) from exc

        from yazses.platform import get_platform
        from yazses.tray.controller import TrayController

        platform = get_platform()
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        self._controller = TrayController(
            client,
            data_dir=platform.paths.data_dir,
            running=platform.lifecycle.is_running,
        )

        self._app = QApplication.instance() or QApplication([])
        self._app.setQuitOnLastWindowClosed(False)  # menu closing must not exit

        if not QSystemTrayIcon.isSystemTrayAvailable():
            # No SNI/AppIndicator host (e.g. plain GNOME without the extension).
            log.warning(
                "No system tray is available on this desktop; the tray icon can't show. "
                "On GNOME install/enable the AppIndicator extension."
            )
            return

        # Marshal work done off the GUI thread back onto it: state from the poller, and
        # the update check / install, which block on the network and must not run here.
        class _Bridge(QObject):
            changed = Signal(object)
            update_ready = Signal(object)
            notified = Signal(object)
            reported = Signal(object)

        self._bridge = _Bridge()
        self._bridge.changed.connect(self._apply_model)
        self._bridge.update_ready.connect(self._show_update_result)
        self._bridge.notified.connect(lambda pair: self._notify(*pair))
        self._bridge.reported.connect(lambda pair: self._dialog(*pair))

        self._tray = QSystemTrayIcon()
        self._tray.setToolTip("YazSes")
        self._build_menu()
        with self._lock:
            self._apply_status(self._latest)  # reflect any state seen before run()
        self._tray.show()

        log.info("System-tray icon shown (QSystemTrayIcon).")
        self._app.exec()
        # "Quit tray" only exits the loop; the daemon is left running on purpose.

    def set_state(self, model: TrayModel) -> None:
        # Called from the poller thread. Stash a status-shaped dict and, once the Qt
        # bridge exists, hand it to the GUI thread via a queued signal. The mapping is
        # shared with the Windows tray so the two backends cannot drift.
        from yazses.tray.menu import status_from_model

        # Reap anything the menu started and did not wait on. This is the per-tick
        # hook: the poller calls `set_state` every interval, and a settings window
        # closed an hour ago should not still hold a PID as a zombie.
        #
        # The None check is separate from the except on purpose: no controller means
        # the tray was built without one and there is nothing to reap, while an
        # exception means reaping itself failed. Folding the first into the second
        # would let a wiring bug look exactly like a transient waitpid error.
        if self._controller is not None:
            try:
                self._controller.reap()
            except Exception:  # pragma: no cover - never let bookkeeping break the icon
                pass

        status = status_from_model(model)
        with self._lock:
            self._latest.update(status)
            snap = dict(self._latest)
        if self._bridge is not None:
            self._bridge.changed.emit(snap)

    def notify(self, title: str, body: str) -> None:
        """Deliberately a no-op — on Linux the daemon already toasted directly.

        `system/notify.py` uses `notify-send`, which exists here, so the relay
        that feeds the Windows and macOS trays never fires on Linux. Showing
        anything would be a duplicate of a toast the user has already seen.
        Present rather than absent because `TrayBackend` is `runtime_checkable`,
        so a missing method makes `isinstance(tray, TrayBackend)` fail.
        """
        log.debug("Ignoring relayed notification on Linux (notify-send handled it).")

    def stop(self) -> None:
        if self._app is not None:
            try:
                self._app.quit()
            except Exception:
                log.exception("Tray stop raised")

    # ---- internals ---------------------------------------------------------

    def _apply_model(self, status: dict) -> None:
        """GUI-thread slot: refresh the icon/tooltip from a status snapshot."""
        self._meeting_active = bool(status.get("meeting_active"))
        self._apply_status(status)

    def _apply_status(self, status: dict) -> None:
        if self._tray is None:
            return
        from yazses.tray.menu import icon_spec

        color, tooltip = icon_spec(status)
        try:
            self._tray.setIcon(self._make_icon(color, status))
            self._tray.setToolTip(tooltip)
        except Exception:
            log.exception("Tray icon update failed")

    def _make_icon(self, color_hex: str, status: dict | None = None):
        """Draw the YazSes mark — a rounded badge in ``color_hex`` with a bold "Y".

        *status* is the live poll result, passed in rather than read from
        ``self._latest``: that cache is only refreshed when the context menu opens,
        so a level ring drawn from it would freeze at whatever was true the last time
        someone right-clicked.
        """
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap

        pm = QPixmap(_ICON_PX, _ICON_PX)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            self._paint_mark(p, color_hex)
            self._draw_level_ring(p, status or {}, QRectF, Qt, QColor)
        finally:
            p.end()
        return QIcon(pm)

    @staticmethod
    def _paint_mark(p, color_hex: str) -> None:
        """Paint the YazSes mark from `brandmark`'s geometry, with Qt.

        The badge used to be a rounded rect with an invented radius plus a bold
        letter "Y" from whatever `QFont` the system supplied — while Windows drew
        the same badge from `brandmark.py`, whose numbers come from the committed
        SVG. Two platforms, visibly different icons for identical state, and the
        Linux glyph changing with the user's installed fonts.

        The numbers are now shared and the painting is not. Reusing
        `brandmark.render_mark` directly was the obvious move and is a trap:
        Pillow is a `sys_platform == "win32"` runtime dependency plus a dev-group
        one, so on the snap, the .deb, the AUR package or `pip install
        yazses[desktop]` there is no Pillow. The import would raise inside
        `_apply_status`'s `except`, which swallows it — leaving a tray with no
        icon at all, silently. Qt anti-aliases natively and has round caps and
        joins, so it needs neither Pillow nor brandmark's 8x supersampling.

        Kept inset by 5px of 64, as before: the level ring is drawn in the band
        outside the badge, and a full-bleed mark would fill it.
        """
        from PySide6.QtCore import QPointF, QRectF, Qt
        from PySide6.QtGui import QBrush, QColor, QPainterPath, QPen

        from yazses.brandmark import _GRID, _RADIUS, _Y_PATHS, _Y_STROKE

        inset = 5.0
        side = _ICON_PX - 2 * inset
        # brandmark's coordinates are on a 48-unit grid; scale them onto the badge.
        k = side / _GRID

        def at(x: float, y: float) -> QPointF:
            return QPointF(inset + x * k, inset + y * k)

        p.setBrush(QBrush(QColor(color_hex)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(inset, inset, side, side), _RADIUS * k, _RADIUS * k)

        from yazses.tray.menu import glyph_for

        # Not always white: on the yellow "nowhere to type" badge a white
        # mark measures 1.71:1, which is unreadable at 16 px. glyph_for
        # picks whichever of black/white is legible on this state colour.
        pen = QPen(QColor(glyph_for(color_hex)))
        pen.setWidthF(_Y_STROKE * k)
        # Round caps and joins are what make the fork read as one stroke rather
        # than three segments — the same choice the SVG makes.
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)

        for stroke in _Y_PATHS:
            path = QPainterPath(at(*stroke[0]))
            for point in stroke[1:]:
                path.lineTo(at(*point))
            p.drawPath(path)

    def _draw_level_ring(self, p, status: dict, QRectF, Qt, QColor) -> None:
        """Draw the live input-level ring, if there is one to draw.

        The badge colour says what YazSes is *doing*; this says whether the
        microphone is actually hearing you. They come apart precisely when it
        matters — a muted mic or a VAD threshold above your voice looks identical to
        working, right up until nothing is typed.

        The notch is the silence gate. Ring short of the notch means what you are
        saying will be discarded; past it, it will be transcribed.
        """
        from PySide6.QtGui import QPen

        from yazses.tray.menu import level_ring

        ring = level_ring(status)
        if not ring.show:
            return

        inset = 1.5
        box = QRectF(inset, inset, _ICON_PX - 2 * inset, _ICON_PX - 2 * inset)
        # Qt angles are sixteenths of a degree, anticlockwise from 3 o'clock. Start at
        # the top and sweep clockwise, which is how a level meter is read.
        start = 90 * 16
        span = -int(360 * 16 * ring.fraction)

        p.setBrush(Qt.BrushStyle.NoBrush)
        # Track: a faint full circle, so a short arc reads as "low" rather than as a
        # rendering glitch.
        p.setPen(QPen(QColor(255, 255, 255, 60), 3.0))
        p.drawArc(box, 0, 360 * 16)
        # The level itself. White above the gate, muted below it: below-gate is not an
        # error state (you may simply not be speaking yet), it is "this will not count".
        p.setPen(QPen(QColor("#ffffff") if ring.above_gate else QColor(255, 255, 255, 130), 3.0))
        p.drawArc(box, start, span)
        # The gate notch.
        p.setPen(QPen(QColor(0, 0, 0, 160), 2.0))
        p.drawArc(box, start - int(360 * 16 * ring.gate_fraction), -int(2.5 * 16))

    def _build_menu(self) -> None:
        """Attach a context menu that rebuilds itself each time it opens."""
        from PySide6.QtWidgets import QMenu

        menu = QMenu()
        menu.aboutToShow.connect(lambda: self._populate_menu(menu))
        self._populate_menu(menu)
        self._tray.setContextMenu(menu)

    def _populate_menu(self, menu) -> None:
        from PySide6.QtGui import QActionGroup

        from yazses.tray.about import help_links
        from yazses.tray.menu import (
            ABOUT_LABEL,
            HELP_LABEL,
            OPEN_LABEL,
            REPORT_BUG_LABEL,
            UPDATE_LABEL,
            build_menu_model,
            meeting_entries,
            meeting_notice,
        )

        menu.clear()
        # A QMenu renders an action's tooltip only when this is on -- it is off by
        # default, which is why every reason the tray attached below was written and
        # never seen. Free where the menu is a Qt widget; the visible notice line below
        # is what covers the desktops that render the menu themselves.
        menu.setToolTipsVisible(True)
        ctrl = self._controller
        fresh = ctrl.status() if ctrl is not None else {}
        # `ctrl.status()` is `{}` when the daemon does not answer. Read as-is that is a
        # menu headed "idle" with Start meeting enabled, for a daemon that is not there.
        # The poller has the last thing it learned (and, once the daemon is gone, the
        # `error` state with its reason), so overlay the fresh reading onto that.
        with self._lock:
            self._latest.update(fresh)
            if fresh:
                # It just answered, so what the poller said about reaching it is stale.
                self._latest["daemon_reach"] = ""
            status = dict(self._latest)
        devices = ctrl.list_devices() if ctrl is not None else []
        pinned = str(status.get("input_device") or "") if status.get("input_device") else ""
        # Prefer the configured pin over the live device name for the checkmark.
        from yazses.config import load_config
        from yazses.platform import get_platform

        try:
            pinned = (load_config(get_platform().paths.config_file).audio.device or "").strip()
        except Exception:
            pass
        model = build_menu_model(status, devices, pinned)

        # A problem one click can fix goes first, above the lines that describe it.
        if model.fix is not None:
            menu.addAction(model.fix.text).triggered.connect(
                lambda _checked=False, a=model.fix.action: self._on_fix(a)
            )
            menu.addSeparator()
        header = menu.addAction(model.header)
        header.setEnabled(False)
        mic = menu.addAction(model.mic_line)
        mic.setEnabled(False)
        if model.residency:
            # `[stt] idle_unload_s` only: whether the speech model is in memory.
            residency = menu.addAction(model.residency)
            residency.setEnabled(False)
        if model.warning:
            warn = menu.addAction(model.warning)
            warn.setEnabled(False)
        if model.target_warning:
            no_target = menu.addAction(model.target_warning)
            no_target.setEnabled(False)
        menu.addSeparator()
        menu.addAction(OPEN_LABEL).triggered.connect(self._on_open_window)
        menu.addSeparator()

        # Microphone submenu: an exclusive radio group of devices + actions.
        mic_menu = menu.addMenu("Microphone")
        group = QActionGroup(mic_menu)
        group.setExclusive(True)
        for item in model.devices:
            act = mic_menu.addAction(item.label)
            act.setCheckable(True)
            act.setChecked(item.checked)
            group.addAction(act)
            act.triggered.connect(lambda _checked, d=item.device: self._on_pick_device(d))
        mic_menu.addSeparator()
        mic_menu.addAction("Re-calibrate mic level").triggered.connect(self._on_recalibrate)

        # Meeting Mode. This menu rebuilds on every open, so the inapplicable action is
        # greyed out with its reason as the tooltip rather than failing on click —
        # something the rumps and pystray menus, built once at startup, cannot do.
        menu.addSeparator()
        entries = meeting_entries(status)
        notice = meeting_notice(entries)
        if notice:
            note = menu.addAction(notice)
            note.setEnabled(False)
        for entry in entries:
            act = menu.addAction(entry.label)
            act.setEnabled(entry.enabled)
            if entry.reason:
                act.setToolTip(entry.reason)
            act.triggered.connect(
                lambda _checked=False, a=entry.action: self._on_meeting(a)
            )

        self._add_camera_entries(menu, status)

        menu.addSeparator()
        menu.addAction("Restart daemon").triggered.connect(self._on_restart)
        menu.addAction("Stop daemon").triggered.connect(self._on_stop_daemon)
        menu.addSeparator()
        menu.addAction(model.settings_label).triggered.connect(self._on_settings)

        # Help / About / updates — the questions you have *at the icon*, where a terminal
        # (`yazses about`, `yazses update`) is exactly what you don't have to hand.
        help_menu = menu.addMenu(HELP_LABEL)
        for label, url in help_links():
            if label == REPORT_BUG_LABEL:
                help_menu.addSeparator()
            help_menu.addAction(label).triggered.connect(
                lambda _checked=False, u=url: self._on_open_url(u)
            )
        menu.addAction(ABOUT_LABEL).triggered.connect(self._on_about)
        menu.addAction(UPDATE_LABEL).triggered.connect(self._on_check_updates)

        menu.addSeparator()
        menu.addAction("Quit tray").triggered.connect(self._on_quit_tray)

    def _add_camera_entries(self, menu, status: dict) -> None:
        """The camera block (#924). Absent when no camera feature is enabled.

        A checkable toggle (checked = ON), a held/released line, which camera, the
        daemon's notes, a retry after a failed reopen, and a submenu to choose another.
        The listing behind the submenu is read from the system and opens no camera.
        """
        from PySide6.QtGui import QActionGroup

        from yazses.tray.camera import (
            CHOOSE_LABEL,
            ON,
            RETRY_LABEL,
            camera_choices,
            camera_entry,
        )

        if camera_entry(status) is None:
            return
        lister = getattr(self._controller, "list_cameras", None)
        devices = (lister() if lister is not None else None) or []
        cam = camera_entry(status, devices)
        if cam is None:  # pragma: no cover - the same status answered above
            return
        menu.addSeparator()
        cam_act = menu.addAction(cam.label)
        cam_act.setCheckable(True)
        cam_act.setChecked(cam.checked)
        cam_act.triggered.connect(lambda _checked=False, a=cam.action: self._on_camera(a))
        for line in (cam.indicator, cam.name_line, *cam.notes):
            if line:
                menu.addAction(line).setEnabled(False)
        if cam.retry:
            menu.addAction(RETRY_LABEL).triggered.connect(
                lambda _checked=False: self._on_camera(ON)
            )
        choices = camera_choices(cam, devices)
        if not choices:
            return
        submenu = menu.addMenu(CHOOSE_LABEL)
        group = QActionGroup(submenu)
        group.setExclusive(True)
        for choice in choices:
            act = submenu.addAction(choice.label)
            act.setCheckable(True)
            act.setChecked(choice.checked)
            group.addAction(act)
            act.triggered.connect(
                lambda _checked=False, t=choice.target: self._on_camera_use(t)
            )

    # ---- menu action handlers ---------------------------------------------

    def _notify(self, title: str, body: str) -> None:
        if self._tray is not None:
            try:
                self._tray.showMessage(title, body)
            except Exception:
                pass

    def _notify_from_thread(self, title: str, body: str) -> None:
        """`_notify` for a worker thread: the bridge's signal crosses to the Qt one."""
        bridge = self._bridge
        if bridge is not None:
            bridge.notified.emit((title, body))

    def _on_pick_device(self, device: str) -> None:
        if self._controller is None:
            return
        res = self._controller.pin(device)
        if not res.get("ok"):
            self._notify("YazSes microphone", _daemon_words(res, "Could not change the microphone."))
            return
        self._notify(
            "YazSes microphone",
            f"Pinned to '{device}'." if device else "Following the OS default input.",
        )

    def _on_recalibrate(self) -> None:
        from yazses.tray.fix import RECALIBRATE, describe

        if self._controller is None:
            return
        res = self._controller.recalibrate()
        if res.get("started"):
            self._notify(*describe(RECALIBRATE, res))
        else:
            self._notify("YazSes", _daemon_words(res, "Could not re-calibrate right now."))

    def _on_fix(self, action: str) -> None:
        """Carry out the fix at the top of the menu, as the window's Overview page does."""
        from yazses.tray.fix import RECALIBRATE, RESTART, START, describe

        if action == RECALIBRATE:
            self._on_recalibrate()
        elif action == RESTART:
            self._on_restart()
        elif action == START and self._controller is not None:
            self._notify(*describe(START, self._controller.start_daemon()))

    def _on_meeting(self, action: str) -> None:
        """Start or stop a meeting, reporting whatever the daemon actually answered.

        A meeting has no other visible signal at the moment it begins — no window, no
        typed text, and the badge only turns green once audio arrives — so a click that
        said nothing would be indistinguishable from one that did nothing.
        """
        from yazses.tray.meeting import START, describe

        if self._controller is None:
            return
        res = (
            self._controller.start_meeting() if action == START
            else self._controller.stop_meeting()
        )
        # The controller does the call (its IPC client is already open); the wording
        # comes from the shared describer, so the same click reads the same on every OS.
        self._notify(*describe(action, res))

    def _on_camera(self, action: str) -> None:
        """Switch the camera on or off through the daemon and say what it answered (#924)."""
        from yazses.tray.camera import ON, describe

        ctrl = self._controller
        if ctrl is None:
            return
        self._camera_in_background(lambda: describe(action, ctrl.set_camera(action == ON)))

    def _on_camera_use(self, target: str) -> None:
        """Move the camera features to another camera and say what the daemon answered."""
        from yazses.tray.camera import USE, describe

        ctrl = self._controller
        if ctrl is None:
            return
        self._camera_in_background(lambda: describe(USE, ctrl.use_camera(target)))

    def _camera_in_background(self, call: Callable[[], tuple[str, str]]) -> None:
        def _work() -> None:
            # The daemon call waits for the device to be released or reopened, which can
            # take seconds; on the Qt thread that would freeze the menu and the icon.
            message = call()
            bridge = self._bridge
            if bridge is not None:
                bridge.notified.emit(message)

        threading.Thread(target=_work, name="tray-camera", daemon=True).start()

    def _on_restart(self) -> None:
        if self._controller is not None:
            from yazses.tray.fix import MEETING_ENDS

            ok = self._controller.restart(self._notify_from_thread)
            done = MEETING_ENDS if self._meeting_active else "Restarting the daemon…"
            self._notify(
                "YazSes",
                done if ok else "Could not run `yazses restart` — is yazses on PATH?",
            )

    def _on_stop_daemon(self) -> None:
        if self._controller is not None:
            from yazses.tray.fix import MEETING_ENDS

            res = self._controller.stop_daemon()
            if res.get("ok"):
                self._notify(
                    "YazSes",
                    MEETING_ENDS if self._meeting_active else "Stopping the daemon…",
                )
            else:
                self._notify("YazSes", _daemon_words(res, "Could not stop the daemon."))

    def _on_open_window(self) -> None:
        # Opening a window is the one menu action with no visible effect of its own if
        # the launch fails, so say so rather than leaving the click looking ignored.
        if self._controller is not None and not self._controller.launch_settings():
            self._notify(
                "YazSes", "Could not open the YazSes window — is `yazses` on PATH?"
            )

    def _on_settings(self) -> None:
        from yazses.tray.menu import SETTINGS_PAGE

        if self._controller is not None and not self._controller.launch_settings(
            SETTINGS_PAGE
        ):
            self._notify(
                "YazSes", "Could not open Settings — is `yazses` on PATH?"
            )

    def _brand_icon(self):
        """The YazSes mark in the brand colour, for dialog windows."""
        from yazses import branding

        return self._make_icon("#%02x%02x%02x" % branding.BRAND_TOP)

    def _dialog(self, title: str, text: str, *, rich: bool = False,
                accept_label: str | None = None) -> bool:
        """Show a modal dialog. Returns True only when ``accept_label`` was clicked.

        Falls back to a tray notification if Qt's dialogs are unavailable, so a click
        still says something rather than doing nothing visible.
        """
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QMessageBox
        except ImportError:  # pragma: no cover - PySide6 is a base dep
            self._notify(title, text)
            return False
        try:
            box = QMessageBox()
            box.setWindowTitle(title)
            box.setWindowIcon(self._brand_icon())
            box.setIconPixmap(self._brand_icon().pixmap(_ICON_PX, _ICON_PX))
            box.setText(text)
            if rich:
                # Rich text so the Website/Source/Issues URLs are clickable; the browser
                # interaction flag is what actually lets a click open them.
                box.setTextFormat(Qt.TextFormat.RichText)
                box.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
            if accept_label:
                accept = box.addButton(accept_label, QMessageBox.ButtonRole.AcceptRole)
                box.addButton("Later", QMessageBox.ButtonRole.RejectRole)
                box.exec()
                return box.clickedButton() is accept
            box.addButton(QMessageBox.StandardButton.Ok)
            box.exec()
            return False
        except Exception:
            log.exception("Tray dialog failed")
            self._notify(title, text)
            return False

    def _on_open_url(self, url: str) -> None:
        if self._controller is not None and not self._controller.open_url(url):
            self._notify("YazSes", f"Could not open your browser. The link is:\n{url}")

    def _on_about(self) -> None:
        from yazses.tray.about import about_html, about_title

        self._dialog(about_title(), about_html(), rich=True)

    def _on_check_updates(self) -> None:
        """Check for a newer release — on a worker thread, never on the Qt loop.

        The check reaches PyPI (5 s timeout) or shells ``snap info`` (10 s). Running that
        inline would freeze the menu and the icon for as long as it takes, which on a slow
        or captive network looks exactly like a crashed tray.
        """
        ctrl = self._controller
        if ctrl is None:
            return
        self._notify("YazSes", "Checking for updates…")

        def _work() -> None:
            status = ctrl.check_updates()
            bridge = self._bridge
            if bridge is not None:
                bridge.update_ready.emit(status)

        threading.Thread(target=_work, name="tray-update-check", daemon=True).start()

    def _show_update_result(self, status) -> None:
        """GUI-thread slot: report the check, and offer the install when we can run it."""
        from yazses.tray.about import needs_terminal, update_message, upgrade_result_message

        title, body = update_message(status)
        offerable = bool(status.available and status.command) and not needs_terminal(status)
        accepted = self._dialog(
            title, body, accept_label="Install now" if offerable else None
        )
        # Both conditions, not just the dialog's answer: nothing may install unless there
        # was an install to offer *and* the user clicked it.
        ctrl = self._controller
        if not (offerable and accepted) or ctrl is None:
            return
        self._notify("YazSes", "Installing the update…")

        def _work() -> None:
            outcome = ctrl.install_update(status)
            bridge = self._bridge
            if bridge is not None:
                # A balloon vanishes in seconds, and a failed update is the one result
                # the user has to read and act on -- so only success is a balloon.
                signal = bridge.notified if outcome.ok else bridge.reported
                signal.emit(upgrade_result_message(outcome))

        threading.Thread(target=_work, name="tray-update-install", daemon=True).start()

    def _on_quit_tray(self) -> None:
        # Close the tray only; leave the daemon running.
        if self._tray is not None:
            self._tray.hide()
        if self._app is not None:
            self._app.quit()
