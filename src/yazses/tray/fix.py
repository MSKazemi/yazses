"""The tray's one-click fix for a daemon that has a problem: start, restart, recalibrate.

*Whether* to offer one, and which, is decided in ``tray/menu.py::fix_entry``, which asks
the same function as the window's Overview page (``settingsui/overview.py::health``). This
module only carries the click out, the way that page does.

Split like ``meeting.py`` and ``camera.py``: Qt-free and importable on its own, so the
three trays (Qt, rumps, pystray) share it. Never raise (a menu click has no handler above
it), and pass the daemon's refusal through in its own words.
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
import threading
from collections.abc import Callable
from typing import IO

log = logging.getLogger(__name__)

# `overview.Health.action` values.
START = "start"
RESTART = "restart"
RECALIBRATE = "recalibrate"

_COMMANDS: dict[str, tuple[str, ...]] = {
    # `--no-autostart`: a button that says "Start" must not also add a login item.
    START: ("start", "--no-autostart"),
    RESTART: ("restart",),
}


def command(action: str) -> list[str]:
    """The argv for *action* (``start`` or ``restart``) on this install."""
    from yazses.system.relaunch import Mode, command_for
    from yazses.system.service_escape import detached_argv

    # Outside the daemon's systemd unit: the tray lives in it, and stopping the unit
    # would kill the command part way through.
    return detached_argv(command_for(Mode.CLI, *_COMMANDS[action]))


def _launch(argv: list[str], **kwargs: object) -> object:
    """Start *argv* in its own session, with no terminal and no console window."""
    options: dict = {
        "start_new_session": True,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        # No console flashing up on Windows; 0 is the only value accepted elsewhere.
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    options.update(kwargs)
    return subprocess.Popen(argv, **options)


def _daemon_running() -> bool:
    from yazses.platform import get_platform

    return bool(get_platform().lifecycle.is_running())


def start_daemon(
    launcher: Callable[..., object] | None = None,
    running: Callable[[], bool] | None = None,
) -> dict:
    """Start YazSes unless it is already running. Never raises.

    ``yazses start`` *restarts* a daemon that is already running, without the guard
    ``restart`` has for a meeting still being written, so a live one is left alone, and
    nothing is started when that cannot be checked.
    """
    try:
        if (running or _daemon_running)():
            return {"ok": True, "already_running": True}
        # No terminal to answer a question on: a prompt would hang the start.
        (launcher or _launch)(command(START), stdin=subprocess.DEVNULL)
        return {"ok": True}
    except Exception as exc:
        log.warning("tray could not start the daemon", exc_info=True)
        return {"ok": False, "reason": f"Could not start YazSes: {exc}"}


#: How `yazses restart` begins the messages that say why it failed (cli.py). Its stderr
#: can open with unrelated prerequisite warnings, which must not push the reason out of a
#: balloon that only holds a few lines.
_FAILURE_OPENINGS = (
    "A meeting is still being written up",
    "YazSes could not restart",
    "YazSes did not start",
    "YazSes failed to start",
)
_REASON_LIMIT = 400

#: Shown in place of "Restarting…" / "Stopping…" when a meeting is recording. The trays
#: say it at the click: the daemon closes a tray it launched as it shuts down, so nothing
#: reported afterwards is sure to be seen.
MEETING_ENDS = (
    "The recording meeting ends without notes. The recording is kept: run "
    "`yazses meeting list`, then `yazses meeting recover <id>`."
)


def restart_failure(code: int, errors: str) -> tuple[str, str]:
    """The ``(title, body)`` for a ``yazses restart`` that exited *code*. Pure."""
    lines = [line.strip() for line in errors.splitlines() if line.strip()]
    starts = [i for i, line in enumerate(lines) if line.startswith(_FAILURE_OPENINGS)]
    # Unrecognised output (a traceback, say) says what went wrong on its last lines.
    reason = "\n".join(lines[starts[-1]:] if starts else lines[-3:])[:_REASON_LIMIT]
    if not reason:
        reason = f"Exit code {code}. Run `yazses restart` in a terminal to see why."
    return "YazSes", f"YazSes did not restart.\n{reason}"


def _watch_restart(
    process: subprocess.Popen, errors: IO[bytes], report: Callable[[str, str], object]
) -> None:
    """Wait for the restart and report a non-zero exit. Never raises."""
    try:
        with errors:
            code = process.wait()  # also reaps it
            if code == 0:
                return
            size = errors.seek(0, 2)
            errors.seek(max(0, size - 16384))
            title, body = restart_failure(code, errors.read().decode("utf-8", "replace"))
        log.warning("`yazses restart` from the tray exited %s: %s", code, body)
        report(title, body)
    except Exception:
        log.warning("tray could not report how the restart went", exc_info=True)


def launch_restart(
    launcher: Callable[..., object],
    argv: list[str],
    report: Callable[[str, str], object] | None = None,
) -> None:
    """Start the restart; with *report*, say so later if it fails. Never waits.

    *report* is called from a worker thread. Stderr goes to a temporary file, not a
    pipe: nothing has to drain it, and the restart can still write to it if this tray is
    closed part way through. Raises what *launcher* raises.
    """
    if report is None:
        launcher(argv)
        return
    errors = tempfile.TemporaryFile()
    try:
        process = launcher(argv, stderr=errors)
    except BaseException:
        errors.close()
        raise
    if not hasattr(process, "wait"):
        errors.close()
        return
    threading.Thread(
        target=_watch_restart, args=(process, errors, report),
        name="tray-restart", daemon=True,
    ).start()


def restart_daemon(
    launcher: Callable[..., object] | None = None,
    report: Callable[[str, str], object] | None = None,
) -> dict:
    """Hand off ``yazses restart``; *report* hears of a failed one. Never raises."""
    try:
        launch_restart(launcher or _launch, command(RESTART), report)
        return {"ok": True}
    except Exception as exc:
        log.warning("tray could not restart the daemon", exc_info=True)
        return {"ok": False, "reason": f"Could not restart YazSes: {exc}"}


def call_recalibrate(client=None) -> dict:
    """Ask the daemon to recalibrate the microphone. Never raises."""
    try:
        if client is None:
            from yazses.platform import get_platform

            platform = get_platform()
            client = platform.ipc_client_factory(platform.paths.ipc_socket)
        result = client.call("recalibrate_mic")
    except Exception as exc:
        log.warning("tray recalibrate call failed: %s", exc)
        return {"ok": False, "reason": f"Could not reach YazSes: {exc}"}
    return dict(result) if isinstance(result, dict) else {"ok": False}


def describe(action: str, result: dict) -> tuple[str, str]:
    """The ``(title, body)`` notification for *result*. Pure."""
    if not result.get("ok"):
        reason = result.get("reason") or result.get("error") or "That did not work."
        return "YazSes", str(reason)
    if action == RECALIBRATE:
        # The daemon measures the room first and the voice second (`_recalibrate_mic`).
        body = "Re-calibrating: stay quiet first, then speak when asked."
    elif action == RESTART:
        body = "Restarting YazSes…"
    elif result.get("already_running"):
        body = "YazSes is already running."
    else:
        body = "Starting YazSes…"
    return "YazSes", body


def run_fix_action(
    action: str,
    *,
    client=None,
    launcher: Callable[..., object] | None = None,
    running: Callable[[], bool] | None = None,
    report: Callable[[str, str], object] | None = None,
    meeting_active: bool = False,
) -> tuple[str, str]:
    """Do *action* and return the ``(title, body)`` to show. Never raises.

    *report* receives a second ``(title, body)``, later and from a worker thread, if a
    restart that was handed off then fails.
    """
    if action == START:
        result = start_daemon(launcher, running)
    elif action == RESTART:
        result = restart_daemon(launcher, report)
    elif action == RECALIBRATE:
        result = call_recalibrate(client)
    else:  # pragma: no cover - caller bug
        result = {"ok": False, "reason": f"{action!r} is not a fix."}
    if action == RESTART and result.get("ok") and meeting_active:
        return "YazSes", MEETING_ENDS
    return describe(action, result)
