"""macOS daemon lifecycle — PID file + detached spawn + launchd plist."""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import subprocess
import time
from pathlib import Path
from xml.sax.saxutils import escape

from yazses.platform.base import Paths
from yazses.system.relaunch import Mode, command_for
from yazses.system.single_instance import holder_pid

log = logging.getLogger(__name__)

_LABEL = "com.yazses.daemon"

#: The lock the daemon holds for its whole life (``core/daemon.py``), under ``data_dir``.
_LOCK_NAME = "daemon.lock"

#: How long to wait for a booted-out agent to disappear: 30 s, longer than launchd's
#: documented default ``ExitTimeOut`` of 20 s before it kills the job.
_UNLOAD_POLLS = 150
_UNLOAD_POLL_S = 0.2


def command_is_yazses(command: str) -> bool:
    """Whether a ``ps`` command line belongs to a YazSes process.

    Case-insensitive, and that is the whole point. The bundled app's executable is
    ``/Applications/YazSes.app/Contents/MacOS/YazSes`` -- capital Y and S -- so the
    earlier ``"yazses" in command`` test was False for every daemon the ``.app``
    ever started. ``doctor`` then answered "Daemon: not running" about a daemon that
    was running, which is what #562's log and report showed side by side. The check
    exists to reject a *recycled* PID (some unrelated process), not the real daemon.
    """
    return "yazses" in command.lower()


class MacosLifecycle:
    """LifecycleBackend for macOS."""

    def __init__(self, paths: Paths) -> None:
        self._paths = paths

    # ---- PID file ----------------------------------------------------------

    def write_pid(self) -> None:
        self._paths.pid_file.parent.mkdir(parents=True, exist_ok=True)
        self._paths.pid_file.write_text(str(os.getpid()), encoding="utf-8")

    def clear_pid(self) -> None:
        self._paths.pid_file.unlink(missing_ok=True)

    def read_pid(self) -> int | None:
        """The daemon's PID: from the instance lock if it is held, else the PID file.

        A PID file outlives a daemon that crashed or lost power, and its number is
        later some other process's; ``yazses restart`` sends SIGTERM to whatever this
        returns. So a lock that exists and is free answers None. Same rule as
        ``system/pid.py`` on Linux.
        """
        lock = self._paths.data_dir / _LOCK_NAME
        holder = holder_pid(lock)
        if holder is not None and holder > 0:
            return holder
        if holder is None and lock.exists():
            return None
        return self._read_pid_file()

    def _read_pid_file(self) -> int | None:
        try:
            return int(self._paths.pid_file.read_text(encoding="utf-8").strip())
        except (FileNotFoundError, ValueError):
            return None

    def is_running(self) -> bool:
        lock = self._paths.data_dir / _LOCK_NAME
        if holder_pid(lock) is not None:
            return True  # held: a daemon runs, whatever the PID file says
        if lock.exists():
            return False
        pid = self._read_pid_file()
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        # Best-effort recycle-PID guard via BSD ps (no /proc on macOS).
        # -ww: without it ps cuts the line at the terminal's width, and a long
        # interpreter path loses the "yazses" at the end of `python -m yazses.main`.
        try:
            result = subprocess.run(
                ["ps", "-ww", "-p", str(pid), "-o", "command="],
                capture_output=True,
                text=True,
                check=False,
                timeout=1.0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return True
        return command_is_yazses(result.stdout)

    # ---- Process spawn / stop ---------------------------------------------

    def start_daemon_detached(self) -> None:
        subprocess.Popen(
            command_for(Mode.DAEMON),
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop_daemon(self, pid: int) -> None:
        os.kill(pid, signal.SIGTERM)

    # ---- Autostart (launchd) ----------------------------------------------

    @property
    def _plist_path(self) -> Path:
        return Path.home() / "Library" / "LaunchAgents" / f"{_LABEL}.plist"

    @property
    def _disabled_copy(self) -> Path:
        """The plist :meth:`uninstall_autostart` removed; launchd may still hold it."""
        return self._paths.data_dir / "launch-agent-disabled.plist"

    def install_autostart(self) -> None:
        self._plist_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir = self._paths.log_dir
        log_dir.mkdir(parents=True, exist_ok=True)
        plist = render_launch_agent(
            command_for(Mode.DAEMON),
            stdout=log_dir / "stdout.log",
            stderr=log_dir / "stderr.log",
        )
        uid = os.getuid()
        # launchd keeps the definition it bootstrapped and refuses a second bootstrap,
        # so a changed plist takes effect now only after a bootout. An unchanged one is
        # left alone: bootout would stop a daemon that launchd is running.
        loaded = self._is_loaded()
        previous = None
        if loaded:
            previous = _read(self._plist_path)
            if previous is None:  # disabled earlier in this login session
                previous = _read(self._disabled_copy)
        if loaded and previous == plist:
            self._write_plist(plist)
            return
        try:
            before = self._plist_path.read_bytes()
        except FileNotFoundError:
            before = None
        # Written before the bootout, which can end this process.
        self._write_plist(plist)
        if loaded:
            # launchd sets this to the job's label, and children inherit it. A bootout
            # from inside the job kills the caller before it can bootstrap again.
            if os.environ.get("XPC_SERVICE_NAME") == _LABEL:
                log.info("Login item changed; launchd will load it at the next login.")
                return
            try:
                self._unload(uid)
            except RuntimeError:
                # The old job stayed, so the old file stays with it and the next
                # attempt still sees a difference.
                if before is None:
                    self._plist_path.unlink(missing_ok=True)
                else:
                    _replace_file(self._plist_path, before)
                raise
        result = subprocess.run(
            ["launchctl", "bootstrap", f"gui/{uid}", str(self._plist_path)],
            check=False,
            capture_output=True,
            text=True,
        )
        # A non-zero bootstrap can also mean something else loaded the agent meanwhile,
        # so ask launchd before calling it a failure. Callers report the exception; a
        # silent return here made `yazses autostart enable` claim success for an agent
        # launchd had refused.
        if result.returncode != 0 and not self._is_loaded():
            raise RuntimeError(
                f"launchctl bootstrap failed: {_reason(result)} "
                f"(the login item was written to {self._plist_path} but is not loaded)"
            )

    def _write_plist(self, plist: str) -> None:
        _replace_file(self._plist_path, plist.encode("utf-8"))
        # The file speaks for itself again. A copy left behind would, once the file
        # is deleted by hand, vouch for a job that was since reloaded with another.
        self._disabled_copy.unlink(missing_ok=True)

    def _unload(self, uid: int) -> None:
        """Boot the agent out and wait until launchd no longer lists it.

        The exit status of ``bootout`` is not used to decide: the job can still be
        stopping when the command returns, so only ``print`` says it is gone.
        """
        result = subprocess.run(
            ["launchctl", "bootout", f"gui/{uid}/{_LABEL}"],
            check=False,
            capture_output=True,
            text=True,
        )
        for _ in range(_UNLOAD_POLLS):
            if not self._is_loaded():
                return
            time.sleep(_UNLOAD_POLL_S)
        reason = f": {_reason(result)}" if result.returncode != 0 else ""
        raise RuntimeError(
            f"launchctl bootout did not unload the running login item{reason} "
            f"({self._plist_path} was not changed)"
        )

    def _is_loaded(self) -> bool:
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{_LABEL}"],
            capture_output=True,
            text=True,
            check=False,
        )
        return result.returncode == 0

    def uninstall_autostart(self) -> None:
        """Remove the login item and leave the running daemon alone.

        No ``launchctl bootout``: it stops the job, and so a daemon that launchd
        started. Without the plist there is nothing to load at the next login. The
        job stays loaded until logout, still restarting the daemon if it crashes.
        """
        previous = _read(self._plist_path)
        if previous is not None:
            # Lets a re-enable see that the loaded job needs no reload. Without the
            # copy it reloads, which is safe, so a failed write is not an error.
            with contextlib.suppress(OSError):
                self._disabled_copy.parent.mkdir(parents=True, exist_ok=True)
                self._disabled_copy.write_text(previous, encoding="utf-8")
        self._plist_path.unlink(missing_ok=True)

    def is_autostart_installed(self) -> bool:
        return self._plist_path.exists() and self._is_loaded()


def _replace_file(path: Path, data: bytes) -> None:
    """Write *data* so that *path* is never left truncated."""
    target = Path(os.path.realpath(path))  # keep a symlinked plist a symlink
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, target)


def _read(path: Path) -> str | None:
    """The text of *path*, or None when there is no such file."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None


def _reason(result: subprocess.CompletedProcess[str]) -> str:
    """The last line ``launchctl`` printed, else its exit status."""
    lines = (result.stderr or result.stdout or "").strip().splitlines()
    return lines[-1] if lines else f"exit status {result.returncode}"


def render_launch_agent(argv: list[str], *, stdout: Path, stderr: Path) -> str:
    """The launchd plist that runs *argv* at login. Pure, so it tests without a Mac.

    ``argv`` comes from :func:`~yazses.system.relaunch.command_for`, not from
    ``[sys.executable, "-m", "yazses.main"]``. In the .app / .dmg bundle
    ``sys.executable`` is the bundle itself, which is not an interpreter: it read
    ``-m`` as a CLI option and exited 2 with "No such option: -m", so the login
    agent ``doctor`` reported as loaded never started a daemon. Every other
    platform's autostart already goes through ``command_for``.
    """
    arguments = "\n".join(f"        <string>{escape(a)}</string>" for a in argv)
    return _PLIST_TEMPLATE.format(
        label=_LABEL,
        arguments=arguments,
        stdout=escape(str(stdout)),
        stderr=escape(str(stderr)),
    )


_PLIST_TEMPLATE = """\
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>{label}</string>
    <key>ProgramArguments</key>
    <array>
{arguments}
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key>
    <dict>
        <key>Crashed</key><true/>
    </dict>
    <key>ProcessType</key><string>Background</string>
    <key>StandardOutPath</key><string>{stdout}</string>
    <key>StandardErrorPath</key><string>{stderr}</string>
</dict>
</plist>
"""
