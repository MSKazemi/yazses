"""Runtime backstop: no test may touch the desktop or the files of whoever runs it.

`tests/conftest.py` installs this once per process (so once per xdist worker), at
import, before any test or fixture runs. It is a `sys.addaudithook`, so it sees the
effect itself and not the function a test remembered to mock. Refused:

* writing, creating, renaming or removing anything in YazSes's real directories, in the
  real runtime directory, or among the user's autostart and service files;
* `sqlite3.connect` on a database there, and writing `/dev/uinput`;
* removing or renaming a directory that holds any of those (`rmtree`, `rename`);
* binding, connecting or sending to an AF_UNIX socket there (the daemon's socket, the
  session bus, Wayland, ydotool) or on the X server;
* starting a program that types, writes or reads the clipboard, notifies, or changes
  the running desktop or services, unless it is a stub in a temporary directory;
* signalling the daemon that was running when the session started.

Resolving a path and reading a file are never refused. The errors are `OSError`
subclasses, so code under test behaves as on a machine where the thing is unavailable;
every refusal is also reported as a warning on the test that caused it.

Not covered: what a child process does, and native code (Qt, PortAudio) that does not
go through Python. `YAZSES_TEST_HOST_GUARD=0` turns it off, for bisecting only.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote, urlsplit

REFUSED = "the test suite may not touch the real user's"

_WIN = sys.platform == "win32"
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

#: Programs that have no harmless use from a test.
_ALWAYS = frozenset(
    "notify-send wl-copy wl-paste xclip xsel pbcopy pbpaste clip ydotool xdotool wtype "
    "wmctrl osascript xdg-open open gio pkill killall sudo pkexec dbus-send spd-say "
    "say espeak espeak-ng paplay pw-play aplay canberra-gtk-play".split()
)
#: Programs refused only with one of these arguments.
_WITH_ARGUMENT = {
    "systemctl": "start stop restart try-restart reload enable disable kill mask unmask "
    "daemon-reload set-environment unset-environment import-environment",
    "launchctl": "load unload bootstrap bootout kickstart kill enable disable",
    "gsettings": "set reset reset-recursively",
    "dconf": "write reset load",
    "gdbus": "call emit",
    "busctl": "call emit set-property",
    "pactl": "set-default-source set-default-sink set-source-volume set-sink-volume "
    "set-source-mute set-sink-mute load-module unload-module",
    "wpctl": "set-default set-volume set-mute set-profile",
    "schtasks": "/create /delete /run /end /change",
    "reg": "add delete import",
    "taskkill": "/im",
}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _both(path: str) -> set[str]:
    return {_norm(path), os.path.normcase(os.path.realpath(path))}


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _real_roots() -> frozenset[str]:
    """The directories to protect, from the environment as it is **now**."""
    from platformdirs import PlatformDirs

    dirs = PlatformDirs(appname="yazses", appauthor=False, ensure_exists=False)
    found = [
        dirs.user_config_dir, dirs.user_data_dir, dirs.user_cache_dir,
        dirs.user_log_dir, dirs.user_state_dir, dirs.user_runtime_dir,
    ]
    home = str(Path.home())
    if _WIN:
        for variable in ("APPDATA", "LOCALAPPDATA"):
            if base := os.environ.get(variable):
                found.append(os.path.join(base, "yazses"))
        if base := os.environ.get("APPDATA"):
            found.append(os.path.join(base, "Microsoft", "Windows", "Start Menu"))
    else:
        uid = os.getuid()
        found += [f"/run/user/{uid}", f"/var/run/user/{uid}"]
        found += [value for value in [os.environ.get("XDG_RUNTIME_DIR")] if value]
        # The defaults too: a run with XDG_* overridden still has a real home.
        for tail in (
            ".config/yazses", ".local/share/yazses", ".local/state/yazses",
            ".cache/yazses", ".config/systemd/user", ".config/autostart",
            ".local/share/applications", ".local/share/icons", "Library/LaunchAgents",
        ):
            found.append(os.path.join(home, tail))
    return frozenset(p for raw in found if raw for p in _both(raw))


def _daemon_pids(roots: frozenset[str]) -> frozenset[int]:
    pids = set()
    for root in roots:
        for name in ("daemon.pid", "daemon.lock"):
            try:
                with open(os.path.join(root, name), "rb") as handle:
                    pids.add(int(handle.read(32).strip(b" \t\r\n\0")))
            except (OSError, ValueError):
                pass  # no pid file, or one that is not a number: no live daemon to name
    return frozenset(p for p in pids if p > 1 and p != os.getpid())


class HostGuard:
    def __init__(self) -> None:
        self.enabled = False
        self.refusals: list[str] = []
        self.roots: frozenset[str] = frozenset()
        self.temp: frozenset[str] = frozenset()
        self._pids: frozenset[int] = frozenset()
        self._installed = False

    def install(self) -> None:
        if self._installed:
            return
        self._installed = True
        self.roots = _real_roots()
        self.temp = frozenset(_both(tempfile.gettempdir()))
        if not _WIN:
            self.temp |= _both("/tmp")
        # `XDG_RUNTIME_DIR=/tmp` is not user state: guarding it would refuse `tmp_path`.
        self.roots -= self.temp
        self._pids = _daemon_pids(self.roots)
        self.enabled = os.environ.get("YAZSES_TEST_HOST_GUARD") != "0"
        sys.addaudithook(self._hook)

    def drain(self) -> list[str]:
        refused, self.refusals = self.refusals, []
        return refused

    # -- judgements (pure: nothing below performs the effect) -----------------

    def protected(self, path: object, follow: bool = False) -> str | None:
        """*path* as text if it is real user state, else None. An fd is never judged.

        *follow* is for calls that act on what a final symlink points at.
        """
        if not isinstance(path, (str, bytes, os.PathLike)):
            return None
        text = os.fsdecode(path)
        if not text or text == ":memory:":
            return None
        if text == "/dev/uinput":
            return text
        # Resolve the parent only: removing a symlink does not touch its target.
        head, tail = os.path.split(os.path.abspath(text))
        full = os.path.normcase(os.path.join(os.path.realpath(head), tail))
        candidates = [_norm(text), full]
        if follow:
            candidates.append(os.path.normcase(os.path.realpath(text)))
        for candidate in candidates:
            for root in self.roots:
                if not _within(candidate, root):
                    continue
                # TMPDIR itself may sit inside a protected directory.
                if any(t != root and _within(t, root) and _within(candidate, t)
                       for t in self.temp):
                    continue
                return text
        return None

    def holds_protected(self, path: object) -> str | None:
        """*path* as text if it is a parent of real user state, else None.

        `rmtree` removes by names relative to open directories, which are not judged,
        so the tree has to be refused at its top. Nothing inside temp is refused here.
        """
        if not isinstance(path, (str, bytes, os.PathLike)):
            return None
        text = os.fsdecode(path)
        head, tail = os.path.split(os.path.abspath(text))
        full = os.path.normcase(os.path.join(os.path.realpath(head), tail))
        if any(_within(full, t) for t in self.temp):
            return None
        if any(root != full and _within(root, full) for root in self.roots):
            return text
        return None

    def socket_target(self, address: object) -> str | None:
        if not isinstance(address, (str, bytes)):
            return None  # an internet address is `_net_guard`'s business
        text = os.fsdecode(address)
        if text.startswith("\0"):
            return repr(text) if "X11-unix" in text or "dbus" in text else None
        if _norm(text).startswith(_norm("/tmp/.X11-unix") + os.sep):
            return text
        if _norm(text) == _norm("/tmp/.ydotool_socket"):  # ydotoold's default
            return text
        return self.protected(text)

    def program(self, executable: object, argv: object, env: object = None) -> str | None:
        """The command line if starting it would reach the desktop, else None."""
        if isinstance(argv, (str, bytes)):
            words = os.fsdecode(argv).replace('"', " ").split()
        else:
            words = [os.fsdecode(a) for a in (argv or [])]
        if not words:
            words = [os.fsdecode(executable)] if executable else []
        if len(words) >= 3 and words[1] == "-c" and os.path.basename(words[0]) in ("sh", "bash"):
            words = words[2].split()
        if not words:
            return None
        name = os.path.basename(words[0]).lower().removesuffix(".exe")
        rest = [w.lower() for w in words[1:]]
        if rest in (["--help"], ["--version"]):
            return None
        if name not in _ALWAYS and not set(rest) & set(_WITH_ARGUMENT.get(name, "").split()):
            return None
        path = env.get("PATH") if hasattr(env, "get") else None
        found = words[0] if os.path.dirname(words[0]) else shutil.which(words[0], path=path)
        if found and os.path.exists(found):
            real = os.path.normcase(os.path.realpath(found))
            if any(_within(real, t) for t in self.temp):
                return None  # a test's own stub
        return " ".join(words[:4])

    # -- the hook -------------------------------------------------------------

    def _refuse(self, what: str, target: str, error: type[OSError] = PermissionError) -> None:
        message = f"{REFUSED} {what}: {target}"
        if "__pycache__" not in target:
            self.refusals.append(message)
        raise error(message)

    @staticmethod
    def _exists(path: object) -> bool:
        return isinstance(path, (str, bytes, os.PathLike)) and os.path.lexists(path)

    def _files(self, *paths: object, follow: bool = False) -> None:
        for path in paths:
            if (target := self.protected(path, follow)) is not None:
                self._refuse("files", target)

    def _trees(self, path: object) -> None:
        if (target := self.holds_protected(path)) is not None:
            self._refuse("files", target)

    @staticmethod
    def _database(database: object) -> object:
        """The file behind a `file:` URI; anything else unchanged."""
        if not isinstance(database, str) or not database.startswith("file:"):
            return database
        path = unquote(urlsplit(database).path)
        if _WIN and path[:1] == "/" and path[2:3] == ":":
            path = path[1:]  # `file:///C:/...`
        return path

    def _hook(self, event: str, args: tuple) -> None:
        if not self.enabled:
            return
        # A call that cannot change anything (removing what is not there, `mkdir` of
        # what is) is let through for the OS to answer: tidy-up code does both.
        if event == "open":
            flags = args[2]
            if isinstance(flags, int) and flags & _WRITE_FLAGS:
                if flags & os.O_CREAT or self._exists(args[0]):
                    self._files(args[0], follow=True)
        elif event in (
            "os.remove", "os.rmdir", "os.mkdir", "os.chmod", "os.utime", "shutil.rmtree",
        ):
            path, dir_fd = args[0], args[-1]
            # A name relative to an open directory cannot be placed; the walk that
            # opened it was judged by its absolute path.
            if dir_fd in (None, -1) or (
                isinstance(path, (str, bytes, os.PathLike)) and os.path.isabs(path)
            ):
                if self._exists(path) != (event == "os.mkdir"):
                    self._files(path, follow=event in ("os.chmod", "os.utime"))
                    if event == "shutil.rmtree":
                        self._trees(path)
        elif event in ("os.rename", "shutil.move"):
            if self._exists(args[0]):
                self._files(*args[:2])
                # A name relative to an open directory cannot be placed (see above).
                src_fd = args[2] if event == "os.rename" else None
                if src_fd in (None, -1) or os.path.isabs(args[0]):
                    self._trees(args[0])
        elif event in ("os.link", "os.symlink"):
            self._files(args[1])
        elif event == "os.truncate":
            self._files(args[0], follow=True)
        elif event == "sqlite3.connect":
            self._files(self._database(args[0]), follow=True)
        elif event == "_winapi.CopyFile2":  # `shutil.copy2` on Windows: no `open`
            self._files(args[1], follow=True)
        # Windows' `xdg-open`, and `webbrowser`, which on Linux may run a browser by name.
        elif event in ("os.startfile", "os.startfile/2", "webbrowser.open"):
            self._refuse("desktop", str(args[0]), FileNotFoundError)
        elif event in ("socket.connect", "socket.bind", "socket.sendto", "socket.sendmsg"):
            if (target := self.socket_target(args[1])) is not None:
                self._refuse("sockets", target)
        elif event == "subprocess.Popen":
            if (line := self.program(args[0], args[1], args[3])) is not None:
                self._refuse("desktop", line, FileNotFoundError)
        elif event == "os.posix_spawn":
            if (line := self.program(args[0], args[1], args[2])) is not None:
                self._refuse("desktop", line, FileNotFoundError)
        elif event == "os.system":
            command = os.fsdecode(args[0])
            if (line := self.program(None, command)) is not None:
                self._refuse("desktop", line, FileNotFoundError)
        elif event == "os.kill":
            pid, signum = args[0], args[1]
            # Signal 0 only asks on POSIX; on Windows it terminates.
            if pid in self._pids and (signum != 0 or _WIN):
                self._refuse("running daemon", f"pid {pid}")


GUARD = HostGuard()
