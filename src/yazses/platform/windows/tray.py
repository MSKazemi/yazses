"""Windows system-tray UI built on pystray.

Like the macOS tray, this runs in its own process and talks to the daemon
over the named-pipe IPC. The tray's icon updates reflect daemon state pushed
by the cross-platform tray entry script (``yazses.tray.app``).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

from yazses.platform.base import TrayModel
from yazses.tray.about import (
    about_title,
    balloon_body,
    fit_balloon,
    fit_balloon_title,
    help_links,
)
from yazses.tray.camera import CAMERA_LABEL, ON, RETRY_LABEL, camera_entry
from yazses.tray.menu import (
    ABOUT_LABEL,
    HELP_LABEL,
    MEETING_START_LABEL,
    MEETING_STOP_LABEL,
    OPEN_LABEL,
    SETTINGS_LABEL,
    SETTINGS_PAGE,
    UPDATE_LABEL,
    FixEntry,
    MeetingEntry,
    fix_entry,
    icon_spec,
    meeting_entries,
    meeting_notice,
    status_from_model,
)
from yazses.tray.updates import describe_update, pending_update_report

log = logging.getLogger(__name__)


# Matches LinuxTray's _ICON_PX. pystray hands the image to Windows through a
# temporary .ico, and Windows picks a frame for the display scaling (16 px at
# 100%, 20 at 125%, 24 at 150%, 32 at 200%) — 64 is a clean multiple of all four.
_ICON_PX = 64

# Shell_NotifyIcon's szTip is 128 wide chars including the terminator and
# truncates silently; icon_spec's richest tooltip can exceed that with a long
# device name, so it is cut here rather than mid-line by the shell.
_TOOLTIP_MAX = 127

# How many messages are kept while the icon is not on screen yet. Start-up produces a
# handful; the bound only matters if the icon never appears at all.
_EARLY_NOTICES_MAX = 5


def _make_icon(color_hex: str):
    """The YazSes mark — a rounded badge in the state colour with a white "Y".

    This used to be a bare `draw.ellipse` disc: no brand mark, and visibly
    jagged because Pillow does not anti-alias. `render_mark` supersamples, and is
    the same renderer that produces assets/yazses.ico, so the tray badge and the
    shortcut icon are the same drawing. `wave=False` keeps the mark legible at
    16 px — the sound-wave bars are sub-pixel there.
    """
    from yazses.brandmark import render_mark
    from yazses.tray.menu import glyph_for

    # The mark is not always white: on the yellow "nowhere to type" badge a
    # white glyph measures 1.71:1, unreadable at tray size. Shared with the Linux
    # painter so the two platforms stay legible in the same way.
    return render_mark(_ICON_PX, fill=color_hex, wave=False, glyph_colour=glyph_for(color_hex))


class WindowsTray:
    """TrayBackend implementation for Windows, backed by pystray."""

    #: What this tray imports: pystray for the icon, Pillow (``PIL``) to draw it. Both
    #: are win32 base dependencies, so no Qt is involved (`tray/launch.py`).
    RUNTIME_MODULES: tuple[str, ...] = ("pystray", "PIL")

    def __init__(self) -> None:
        # pystray is imported lazily, so the concrete Icon type is not nameable here.
        self._icon: Any = None
        self._on_quit: Callable[[], None] | None = None
        self._lock = threading.Lock()
        # Messages that arrived before the icon was on screen; None once it is. The
        # poller starts before `run()`, and its first `status` read takes the daemon's
        # queue, so a message dropped here is gone: pystray sends a balloon as a change
        # to an icon, and Windows has no icon to change until `visible` is set.
        self._early: list[tuple[str, str]] | None = []
        # The colour the icon is currently drawn in. pystray writes a temporary .ico
        # and calls Shell_NotifyIcon on every assignment, equal or not.
        self._painted: str | None = None
        # The last status the poller pushed. The meeting entries read it each time
        # pystray rebuilds the menu, and `_menu_key` says when that is worth doing.
        self._status: dict = status_from_model(TrayModel())
        self._menu_key = self._meeting_menu_key()

    # ---- Meeting Mode entries ------------------------------------------------
    #
    # pystray evaluates a callable `enabled`/`visible`/text whenever it rebuilds the
    # menu, and `update_menu()` makes it rebuild. So the Windows menu can grey out a
    # click that would fail and say why, as the Linux tray does, instead of leaving
    # both entries clickable and answering with a refusal toast.

    def _meeting_entry(self, action: str) -> MeetingEntry:
        return next(e for e in meeting_entries(self._status) if e.action == action)

    def _meeting_notice(self) -> str | None:
        return meeting_notice(meeting_entries(self._status))

    def _fix(self) -> FixEntry | None:
        return fix_entry(self._status)

    def _meeting_menu_key(self) -> tuple:
        entries = meeting_entries(self._status)
        cam = camera_entry(self._status)
        return (
            tuple(e.enabled for e in entries),
            meeting_notice(entries),
            (cam.checked, cam.indicator, cam.name_line, cam.notes, cam.retry)
            if cam is not None else None,
            self._fix(),
        )

    def run(self, on_quit: Callable[[], None]) -> None:
        try:
            import pystray  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "pystray is not installed. Install with `pip install pystray Pillow` "
                "or run the daemon without the tray."
            ) from exc

        self._on_quit = on_quit

        def _quit_clicked(icon, _item) -> None:  # noqa: ANN001
            icon.stop()

        def _notify(icon, title: str, body: str) -> None:  # noqa: ANN001
            # `fit_balloon` here rather than at the call sites, because this is the
            # single point that reaches Shell_NotifyIcon: a body over 255 wide chars
            # overruns `NOTIFYICONDATA.szInfo` and Windows drops the balloon whole —
            # no exception, nothing to log, a menu entry that silently does nothing.
            # That has shipped twice (About, then Check for updates), so the fix
            # belongs where it cannot be forgotten by the next entry.
            try:
                icon.notify(fit_balloon(body), fit_balloon_title(title))
            except Exception:
                log.debug("tray notification failed", exc_info=True)

        def _open_window_clicked(icon, _item) -> None:  # noqa: ANN001
            if not launch_settings():
                _notify(
                    icon, "YazSes",
                    "Could not open the YazSes window — is `yazses` on PATH?",
                )

        def _settings_clicked(icon, _item) -> None:  # noqa: ANN001
            # A menu click with no visible effect reads as a frozen tray, so a
            # failed launch is reported rather than swallowed.
            if not launch_settings(SETTINGS_PAGE):
                _notify(icon, "YazSes", "Could not open Settings — is `yazses` on PATH?")

        def _fix_clicked(icon, _item) -> None:  # noqa: ANN001
            entry = self._fix()
            if entry is None:
                return
            action = entry.action

            # Off the UI thread: an IPC round trip or a process launch.
            def _work() -> None:
                from yazses.tray.fix import run_fix_action

                def _later(title: str, body: str) -> None:
                    _notify(icon, title, body)

                extra: dict[str, Any] = (
                    {"meeting_active": True} if self._status.get("meeting_active") else {}
                )
                _notify(icon, *run_fix_action(action, report=_later, **extra))

            threading.Thread(target=_work, name="tray-fix", daemon=True).start()

        def _link_clicked(url: str):
            def _handler(icon, _item) -> None:  # noqa: ANN001
                if not open_link(url):
                    _notify(icon, "YazSes", f"Could not open your browser. The link is: {url}")

            return _handler

        def _about_clicked(icon, _item) -> None:  # noqa: ANN001
            # pystray has no dialog, so About is a notification. Windows gives that
            # body a 256-wide-char buffer (`NOTIFYICONDATA.szInfo`); the full About
            # text is 347 and overran it, which is why About appeared to do nothing
            # at all. `balloon_body()` trims to fit by dropping whole lines, keeping
            # the version — the one thing About is opened for — at the top.
            _notify(icon, about_title(), balloon_body())

        def _update_clicked(icon, _item) -> None:  # noqa: ANN001
            # Off the UI thread: the check hits the network and would freeze the menu.
            _notify(icon, "YazSes", "Checking for updates…")

            def _work() -> None:
                _run_update(icon, _notify)

            threading.Thread(target=_work, name="tray-update-check", daemon=True).start()

        def _meeting_clicked(action: str):
            def _handler(icon, _item) -> None:  # noqa: ANN001
                # Off the UI thread: starting a meeting builds the recorder and may
                # construct a diarizer, and a pystray menu blocked on that is a frozen
                # icon. The daemon's own answer — including a refusal — comes back as
                # the notification.
                def _work() -> None:
                    from yazses.tray.meeting import run_meeting_action

                    _notify(icon, *run_meeting_action(action))

                threading.Thread(target=_work, name="tray-meeting", daemon=True).start()

            return _handler

        def _camera_clicked(icon, _item) -> None:  # noqa: ANN001
            entry = camera_entry(self._status)
            if entry is not None:
                _camera_run(icon, entry.action)

        def _camera_retry_clicked(icon, _item) -> None:  # noqa: ANN001
            _camera_run(icon, ON)

        def _camera_run(icon, action: str) -> None:  # noqa: ANN001
            # Off the UI thread, like the meeting actions: it is an IPC round trip.
            def _work() -> None:
                from yazses.tray.camera import run_camera_action

                _notify(icon, *run_camera_action(action))

            threading.Thread(target=_work, name="tray-camera", daemon=True).start()

        # The same Help/About/update entries the Linux and macOS trays have. "Help" used
        # to be a disabled placeholder here — a menu item that did nothing when clicked.
        help_menu = pystray.Menu(
            *(pystray.MenuItem(label, _link_clicked(url)) for label, url in help_links())
        )
        menu = pystray.Menu(
            # The one fix for a reported problem, first, as on the other two trays.
            # Hidden while there is nothing to fix.
            pystray.MenuItem(
                lambda _item: f.text if (f := self._fix()) else "",
                _fix_clicked,
                visible=lambda _item: self._fix() is not None,
            ),
            pystray.MenuItem("YazSes", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(OPEN_LABEL, _open_window_clicked),
            # The same entry the Linux and macOS trays have (#63).
            pystray.MenuItem(SETTINGS_LABEL, _settings_clicked),
            pystray.Menu.SEPARATOR,
            # Meeting Mode, from the same `meeting_entries` the Linux tray uses: the
            # entry that cannot work is greyed out and the note above says why. The
            # click still goes to the daemon, which has the final say.
            pystray.MenuItem(
                lambda _item: self._meeting_notice() or "",
                None,
                enabled=False,
                visible=lambda _item: self._meeting_notice() is not None,
            ),
            pystray.MenuItem(
                MEETING_START_LABEL,
                _meeting_clicked("meeting_start"),
                enabled=lambda _item: self._meeting_entry("meeting_start").enabled,
            ),
            pystray.MenuItem(
                MEETING_STOP_LABEL,
                _meeting_clicked("meeting_stop"),
                enabled=lambda _item: self._meeting_entry("meeting_stop").enabled,
            ),
            pystray.Menu.SEPARATOR,
            # Camera switch (#924), from the same `camera_entry` the Linux tray uses:
            # checked = ON, plus a held/released line. Hidden when no camera feature is on.
            pystray.MenuItem(
                CAMERA_LABEL,
                _camera_clicked,
                checked=lambda _item: bool(
                    (e := camera_entry(self._status)) and e.checked
                ),
                visible=lambda _item: camera_entry(self._status) is not None,
            ),
            pystray.MenuItem(
                lambda _item: (
                    e.indicator if (e := camera_entry(self._status)) else ""
                ),
                None,
                enabled=False,
                visible=lambda _item: camera_entry(self._status) is not None,
            ),
            # Which camera, the daemon's notes, and a retry after a failed reopen.
            pystray.MenuItem(
                lambda _item: (
                    e.name_line if (e := camera_entry(self._status)) else ""
                ),
                None,
                enabled=False,
                visible=lambda _item: bool(
                    (e := camera_entry(self._status)) and e.name_line
                ),
            ),
            pystray.MenuItem(
                lambda _item: (
                    " ".join(e.notes) if (e := camera_entry(self._status)) else ""
                ),
                None,
                enabled=False,
                visible=lambda _item: bool(
                    (e := camera_entry(self._status)) and e.notes
                ),
            ),
            pystray.MenuItem(
                RETRY_LABEL,
                _camera_retry_clicked,
                visible=lambda _item: bool(
                    (e := camera_entry(self._status)) and e.retry
                ),
            ),
            pystray.Menu.SEPARATOR,
            # No "Pause hotkey" here any more: it was a greyed-out placeholder with
            # nothing behind it, the kind of entry this menu already dropped once (Help).
            pystray.MenuItem(HELP_LABEL, help_menu),
            pystray.MenuItem(ABOUT_LABEL, _about_clicked),
            pystray.MenuItem(UPDATE_LABEL, _update_clicked),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", _quit_clicked),
        )

        # Seed through the same policy as every later update, so the icon the user
        # first sees is not drawn by a second, divergent code path.
        color, tooltip = icon_spec(status_from_model(TrayModel()))
        self._painted = color
        self._icon = pystray.Icon(
            "yazses",
            _make_icon(color),
            tooltip[:_TOOLTIP_MAX],
            menu,
        )
        def _setup(icon) -> None:  # noqa: ANN001
            # pystray's default setup only shows the icon; this also reports, once, what
            # the last one-click update did — the job that ran it could not tell anyone,
            # because YazSes had to be closed for it to run (ADR-027).
            icon.visible = True
            self._deliver_early_notices()

            def _report() -> None:
                message = pending_update_report(_update_launcher())
                if message is not None:
                    _notify(icon, *message)

            threading.Thread(target=_report, name="tray-update-report", daemon=True).start()

        log.info("Launching pystray tray (blocks the calling thread)")
        try:
            self._icon.run(setup=_setup)
        finally:
            if self._on_quit is not None:
                self._on_quit()

    def set_state(self, model: TrayModel) -> None:
        # Colour and tooltip come from the shared policy in tray/menu.py, the same
        # one the Linux tray uses. This backend used to keep a private seven-entry
        # colour table, so Windows had different colours for the same daemon state,
        # no purple command mode, no yellow "nowhere to type", and five TrayState
        # members that fell through to idle blue.
        status = status_from_model(model)
        with self._lock:
            self._status = status
            if self._icon is None:
                return
            try:
                color, tooltip = icon_spec(status)
                # Only on a change of colour: this runs up to seven times a second.
                # Recorded after the assignment, so a failed one is tried again.
                if color != self._painted:
                    self._icon.icon = _make_icon(color)
                    self._painted = color
                self._icon.title = tooltip[:_TOOLTIP_MAX]
            except Exception:
                log.exception("Tray icon update failed")
            # Rebuild the menu only when the meeting entries would change: the poller
            # calls this four times a second, and the menu rarely moves.
            key = self._meeting_menu_key()
            if key != self._menu_key:
                self._menu_key = key
                try:
                    self._icon.update_menu()
                except Exception:
                    log.debug("tray menu update failed", exc_info=True)

    def notify(self, title: str, body: str) -> None:
        """Show a balloon toast from the tray icon.

        Windows has no libnotify, so the daemon cannot toast at all — every
        self-healing event (the mic auto-heal, a VAD retune, a silent streak) was
        written only to a log file. The daemon now relays them here through the
        `status` reply the tray is already polling. pystray's balloon carries no
        buttons, so the body must already spell out the fix — which is exactly
        what `system/notify.py` builds for its no-actions fallback.
        """
        with self._lock:
            if self._early is not None:
                self._early = [*self._early, (title, body)][-_EARLY_NOTICES_MAX:]
                return
            self._show_balloon(title, body)

    def _deliver_early_notices(self) -> None:
        """Show what arrived before the icon did. Called once the icon is visible."""
        with self._lock:
            early, self._early = self._early or [], None
            for title, body in early:
                self._show_balloon(title, body)

    def _show_balloon(self, title: str, body: str) -> None:
        """One balloon from the tray icon. The caller holds the lock."""
        if self._icon is None:
            return
        try:
            # Fitted for the same reason as the menu's own notifier: these
            # relayed daemon messages carry a fix in prose (the mic auto-heal
            # names the device and what to do), so they are the longest bodies
            # the tray shows and the likeliest to be silently discarded.
            self._icon.notify(fit_balloon(body), fit_balloon_title(title))
        except Exception:
            log.debug("tray notification failed", exc_info=True)

    def stop(self) -> None:
        with self._lock:
            if self._icon is not None:
                try:
                    self._icon.stop()
                except Exception:
                    log.exception("Tray stop raised")


def _update_launcher():
    """The Windows update launcher. Built here rather than through `get_platform()`,
    which would construct the hotkey and IPC stacks just to answer a menu click."""
    from yazses.platform.windows.update_handoff import WindowsUpdateLauncher

    return WindowsUpdateLauncher()


def confirm_dialog(title: str, text: str) -> bool:
    """A native Yes/No box. Anything but an explicit *Yes* — including a failure to show
    the box at all — answers False: nothing is downloaded without that click."""
    try:
        import ctypes

        mb_yesno, mb_iconquestion, mb_setforeground, mb_topmost, idyes = (
            0x4, 0x20, 0x10000, 0x40000, 6,
        )
        user32 = getattr(ctypes, "windll").user32
        answer = user32.MessageBoxW(
            None, text, title, mb_yesno | mb_iconquestion | mb_setforeground | mb_topmost
        )
        return int(answer) == idyes
    except Exception:
        log.warning("could not show the update confirmation", exc_info=True)
        return False


#: Seconds the "closing to install" balloon stays up before the icon (and with it the
#: balloon) goes away. The update job waits for this process anyway.
_HANDOFF_NOTICE_S = 4.0


def _run_update(icon, notify, *, launcher=None, confirm=None, sleep=None) -> None:  # noqa: ANN001
    """Check → confirm → download → verify → install → relaunch, from one click.

    Where the one-click path does not apply (no update, no network, a method without
    it), this is exactly the old behaviour: `describe_update` reports, and opens the
    download page when there is nothing to run. Where it applies and fails, the user
    is told why, the download page is opened, and YazSes keeps running.
    """
    import time

    from yazses.system.installer_update import confirmation_prompt, one_click_offer
    from yazses.system.updater import RELEASES_URL
    from yazses.tray.updates import (
        check_updates,
        record_update_consent,
        run_one_click,
        update_addons,
    )

    status = check_updates()
    launcher = launcher if launcher is not None else _update_launcher()
    offer = one_click_offer(status, launcher)
    if offer is None:
        notify(icon, *describe_update(status=status))
        return
    if not offer.ok:
        # It applies but cannot deliver now (an all-users install, a package feed that
        # has not caught up). Say why, and hand over the page that does work.
        opened = open_link(RELEASES_URL)
        tail = "Opening the download page." if opened else f"Download page: {RELEASES_URL}"
        notify(
            icon,
            "Update available",
            f"YazSes {status.current} → {status.latest}\n{offer.reason}\n{tail}",
        )
        return
    # The add-ons installed now, from this build's own index: the question names them,
    # and a yes is the consent the new version's first start acts on (ADR-028 Q3).
    addons = update_addons()
    try:
        title, prompt = confirmation_prompt(status, all_users=offer.all_users, addons=addons)
    except Exception:
        notify(icon, *describe_update(status=status))
        return
    if not (confirm or confirm_dialog)(title, prompt):
        notify(icon, "YazSes", "Update skipped. Check for updates again whenever you like.")
        return

    def _progress(message: str, fraction) -> None:  # noqa: ANN001
        # Stage changes only: a balloon per 10 % would replace itself faster than it
        # can be read.
        if fraction is None:
            notify(icon, "YazSes", message)

    result = run_one_click(status, launcher, progress=_progress)
    if result.ok:
        record_update_consent(status, addons)
        notify(icon, result.title, result.message)
        (sleep or time.sleep)(_HANDOFF_NOTICE_S)
        # Quit → `on_quit` sends the daemon `shutdown`; the update job is waiting for
        # both processes to exit before it starts the installer.
        icon.stop()
        return
    opened = open_link(RELEASES_URL)
    tail = "Opening the download page." if opened else f"Download page: {RELEASES_URL}"
    notify(icon, result.title, f"{result.message}\n{tail}")


def open_link(url: str) -> bool:
    """Open a Help/About link in the browser. Never raises; returns the handoff."""
    from yazses.system.browser import open_url

    return open_url(url)


def launch_settings(page: str = "") -> bool:
    """Open the settings window, detached, on *page* ("" = its first page).

    Never blocks the tray thread.
    """
    import subprocess

    from yazses.tray.launch import settings_command

    try:
        subprocess.Popen(
            # Not `["yazses", "settings"]`: the installer build puts no `yazses` on
            # PATH, so that spelling made this button impossible on the one install
            # whose users have no terminal to fall back to.
            settings_command(page=page),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except Exception:
        log.exception("tray settings launch failed")
        return False
