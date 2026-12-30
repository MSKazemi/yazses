"""Tray action controller — turns menu clicks into daemon calls.

Sits between the Qt widget and the daemon so the widget stays dumb and this stays
testable: the IPC client and the process launcher are injected, so every action can be
asserted without a running daemon or a real subprocess.

Mic actions (pin / unpin / re-calibrate) go over IPC so they take effect *live* on the
running daemon (no restart). Restart shells out to the ``yazses`` CLI, which already
knows how to cleanly restart via systemd / detached process. Stop uses the existing
``shutdown`` IPC method, preceded by the stop note that tells the tray the stop was
deliberate. Launching the settings window shells out the same way, as a
detached ``yazses settings`` process — the tray never blocks waiting on it.

Help/About open a URL through an injected opener. The update check is the one action that
*blocks* (it reaches PyPI, or shells ``snap info``), so it is exposed as a plain call the
caller is expected to run on a worker thread — the Qt tray marshals the result back.
"""
from __future__ import annotations

import logging
import subprocess
from collections.abc import Callable
from pathlib import Path

from yazses.system.browser import open_url
from yazses.system.stop_request import clear_stop_request, request_stop

log = logging.getLogger(__name__)


class TrayController:
    """Execute tray menu actions against the daemon. All side effects injected."""

    def __init__(
        self,
        client,
        launcher: Callable[..., object] = subprocess.Popen,
        opener: Callable[[str], bool] = open_url,
        *,
        data_dir: Path | None = None,
        running: Callable[[], bool] | None = None,
    ) -> None:
        self._client = client
        self._launch = launcher
        self._open = opener
        # Where the stop note goes (system/stop_request.py). None writes no note, which
        # is right for a controller that is not driving a real daemon, such as a test.
        self._data_dir = data_dir
        # Whether the daemon process is alive, for `start_daemon`. None asks the platform.
        self._running = running
        # Handles for children we started and deliberately do not wait on. Kept so
        # they can be reaped; see `reap`.
        self._children: list = []

    def _spawn(self, argv: list[str], **options: object) -> None:
        """Start a detached child and remember it so it can be reaped later."""
        self._keep(self._launch(argv, **options))

    def _keep(self, handle: object) -> object:
        if hasattr(handle, "poll"):
            self._children.append(handle)
        return handle

    def reap(self) -> int:
        """Collect finished children. Returns how many were reaped. Never raises.

        The tray must not block on the settings window -- that would freeze the icon
        for as long as the window is open -- but not waiting at all leaves a zombie.
        Observed on a live machine: `yazses-settings` sat defunct under the tray for
        **67 minutes**, because `subprocess` only reaps opportunistically when the
        next `Popen` is created. Open Settings once and close it and the PID leaks
        until the tray happens to spawn something else; open it repeatedly and they
        accumulate.

        Called from the tray's existing per-tick update, so it costs one `poll()` per
        live child per tick and nothing when there are none.
        """
        alive, reaped = [], 0
        for handle in self._children:
            try:
                if handle.poll() is None:
                    alive.append(handle)
                else:
                    reaped += 1
            except Exception:  # pragma: no cover - a handle that cannot be polled
                log.debug("could not poll a spawned child", exc_info=True)
        self._children = alive
        return reaped

    # ---- reads ----
    def status(self) -> dict:
        """Current daemon status, or ``{}`` when unreachable."""
        try:
            return dict(self._client.call("status", consume_notifications=False))
        except Exception as exc:
            log.debug("tray status call failed: %s", exc)
            return {}

    def list_devices(self):
        """Local input-device list (no daemon needed)."""
        from yazses.audio.devices import list_input_devices

        try:
            return list_input_devices()
        except Exception as exc:  # pragma: no cover - hardware/backend dependent
            log.debug("tray device list failed: %s", exc)
            return []

    # ---- mic actions (live, over IPC) ----
    def pin(self, device: str) -> dict:
        """Pin capture to ``device`` (a name substring). Empty string = OS default."""
        return self._call("pin_mic", device=device)

    def unpin(self) -> dict:
        """Follow the OS default input device again."""
        return self.pin("")

    def recalibrate(self) -> dict:
        """Re-measure the active mic and write a fitting vad_threshold."""
        return self._call("recalibrate_mic")

    # ---- daemon control ----
    def start_daemon(self) -> dict:
        """Start a daemon that is not running; a live one is left alone (`tray/fix.py`)."""
        from yazses.tray.fix import start_daemon

        return start_daemon(self._spawn, self._running)

    def restart(self, report: Callable[[str, str], object] | None = None) -> bool:
        """Restart the daemon via the CLI (handles systemd / detached cleanly).

        Returns whether the launch was handed off, so the caller can tell the user
        rather than reporting a restart that never began. A restart that begins and then
        fails is passed to *report* as ``(title, body)``, from a worker thread.
        """
        try:
            from yazses.system.service_escape import detached_argv
            from yazses.tray.fix import launch_restart
            from yazses.tray.launch import settings_command

            # The tray lives inside the daemon's unit, and a restart stops that unit: left
            # there, the restart is killed between its stop and its start.
            launch_restart(
                lambda argv, **options: self._keep(self._launch(argv, **options)),
                detached_argv(settings_command("restart")),
                report,
            )
            return True
        except Exception:
            log.exception("tray restart failed")
            return False

    def launch_settings(self, page: str = "") -> bool:
        """Open the graphical settings window, detached (never blocks the tray).

        *page* is the page to open on; "" is the window's own first page.

        Returns whether the launch was handed off. A menu click that silently does
        nothing is indistinguishable from a frozen tray, so the caller reports it.
        """
        try:
            from yazses.system.service_escape import detached_argv
            from yazses.tray.launch import settings_command

            # Outside the unit, so Apply's restart does not close the window that is about
            # to report whether the daemon came back.
            self._spawn(detached_argv(settings_command(page=page)))
            return True
        except Exception:
            log.exception("tray settings launch failed")
            return False

    def stop_daemon(self) -> dict:
        """Stop the daemon for good: leave the stop note, then ask it to shut down.

        The note is what keeps the tray from relaunching the daemon it just saw go
        (tray/app.py). It is written first, because the tray can poll in between. Writing
        it never raises and never blocks the shutdown: an unwritable data dir still gets
        `shutdown`. If `shutdown` is refused, the note is taken back so the tray's normal
        recovery applies to whatever is still running.
        """
        noted = self._leave_stop_note()
        result = self._call("shutdown")
        if noted and not result.get("ok"):
            self._take_back_stop_note()
        return result

    def _leave_stop_note(self) -> bool:
        if self._data_dir is None:
            return False
        try:
            request_stop(self._data_dir)
            return True
        except Exception:
            log.warning("Could not leave the stop note in %s", self._data_dir, exc_info=True)
            return False

    def _take_back_stop_note(self) -> None:
        if self._data_dir is None:
            return
        try:
            clear_stop_request(self._data_dir)
        except Exception:
            log.warning("Could not remove the stop note", exc_info=True)

    # ---- Meeting Mode (live, over IPC) ------------------------------------
    def start_meeting(self) -> dict:
        """Begin a hands-free meeting recording.

        Returns the daemon's own answer, including its ``reason`` when it refuses and
        its ``warning`` when speaker labels are requested but the diarization models are
        missing. Both are passed through untouched: the tray guesses at what is possible
        so it can grey out a doomed click, but only the daemon knows, and paraphrasing
        its refusal here is how the two come to disagree.
        """
        from yazses.tray.meeting import START, call_meeting

        return call_meeting(START, client=self._client)

    def stop_meeting(self) -> dict:
        """End the running meeting and kick off its transcription post-pass.

        Returns as soon as capture has stopped — the diarization and note-writing run on
        a daemon thread afterwards, which is why ``meeting_finalizing`` exists and why
        the menu stays greyed out for a while after this returns ok.
        """
        from yazses.tray.meeting import STOP, call_meeting

        return call_meeting(STOP, client=self._client)

    # ---- Camera switch (#924) ---------------------------------------------
    def set_camera(self, on: bool) -> dict:
        """Switch every camera feature ON or OFF; the daemon's answer, or why there is none.

        Through ``call_camera`` rather than ``_call``: a switch that outlasts the wait is
        "still switching", not an unreachable daemon.
        """
        from yazses.tray.camera import OFF, ON, call_camera

        return call_camera(ON if on else OFF, client=self._client)

    def use_camera(self, target: str) -> dict:
        """Move every camera feature to *target* until the next restart (not saved)."""
        from yazses.tray.camera import USE, call_camera

        return call_camera(USE, client=self._client, target=target)

    def list_cameras(self):
        """The cameras for the menu, read from the system listing without opening any.

        None where the system has no such listing (or it cannot be read): finding out
        would mean opening cameras, which building a menu must not do.
        """
        from yazses.perception import devices

        try:
            return devices.list_without_opening()
        except Exception as exc:  # pragma: no cover - the listing already skips bad rows
            log.debug("tray camera list failed: %s", exc)
            return None

    # ---- help / about / updates -------------------------------------------
    def open_url(self, url: str) -> bool:
        """Open a docs/issues URL in the browser. Returns whether it was handed off."""
        try:
            return bool(self._open(url))
        except Exception:
            log.exception("tray url launch failed: %s", url)
            return False

    def check_updates(self):
        """Look up whether a newer YazSes is published, for the running install method.

        Blocking: this reaches PyPI (or shells ``snap info``), so callers must run it off
        the GUI thread. A failure comes back as a ``latest=None`` status rather than an
        exception, so the tray always has something to show. Shared with the macOS and
        Windows trays, which have no controller of their own.
        """
        from yazses.tray.updates import check_updates

        status = check_updates()
        if not (status.available and status.command):
            return status
        # Resolved here, before the dialog shows it, so the command the tray displays
        # is the one `install_update` runs (`run_upgrade_checked` resolves it again,
        # idempotently) -- the same as `yazses update` and the Settings window.
        try:
            from yazses.system.updater import resolve_upgrade_command

            return resolve_upgrade_command(status)
        except Exception:
            log.exception("tray could not resolve the upgrade command")
            return status

    def install_update(self, status):
        """Run the upgrade for ``status`` and verify it (blocking).

        Returns an ``UpgradeOutcome``, not an exit code: the package managers exit 0
        without doing anything when the install is pinned, so only a re-read of the
        installed version can tell the user the truth.
        """
        from yazses.system.updater import UpgradeOutcome, run_upgrade_checked

        try:
            return run_upgrade_checked(status)
        except Exception:
            log.exception("tray update install failed")
            return UpgradeOutcome(
                code=1,
                before=getattr(status, "current", ""),
                after=None,
                expected=getattr(status, "latest", None),
                method=getattr(status, "method", ""),
                command=getattr(status, "command", None),
            )

    def _call(self, method: str, **params) -> dict:
        try:
            result = self._client.call(method, **params)
            return dict(result) if isinstance(result, dict) else {"ok": True}
        except Exception as exc:
            log.warning("tray %s call failed: %s", method, exc)
            return {"ok": False, "error": str(exc)}
