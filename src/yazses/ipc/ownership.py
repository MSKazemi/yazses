"""Who may hold the Unix-domain socket's directory, and who may answer on the socket.

The socket carries what the user dictates. Without ``XDG_RUNTIME_DIR`` it lives under
``/tmp/runtime-<uid>``, a name any local account can create first, and ``platformdirs``
before its later releases (our floor is 4.10.0) does not look at who did.

Nothing here opens a connection: ``peer_problem`` reads a credential off the client's
``AF_UNIX`` socket. Only the socket's directory and the one above it are judged. Higher levels are not
ours, and inside a user namespace they are reported as owned by ``nobody``.
"""

from __future__ import annotations

import os
import socket
import stat
import struct
import sys
from pathlib import Path


def trusted_uids() -> frozenset[int]:
    """The current user and root.

    A process running as root also accepts the person it is acting for: ``sudo`` and
    ``su -m`` can leave ``HOME`` or ``XDG_RUNTIME_DIR`` pointing at that user's files.
    """
    euid = os.geteuid()
    uids = {0, euid}
    if euid == 0:
        sudo_uid = os.environ.get("SUDO_UID", "")
        if sudo_uid.isdecimal():
            uids.add(int(sudo_uid))
        try:
            uids.add(os.stat(os.path.expanduser("~")).st_uid)
        except OSError:
            pass  # no readable HOME: the other trusted uids still apply
    return frozenset(uids)


def socket_dir_problem(socket_path: Path, *, repair: bool = False) -> str | None:
    """Why the directories holding *socket_path* cannot be trusted, or None.

    A level that does not exist is no problem: nothing can be listening in it. A
    symlink is accepted only if a trusted user made it, and its target is judged too.
    With *repair*, a world-writable directory of our own is tightened instead.
    """
    if not hasattr(os, "geteuid"):  # Windows: named pipes, no directory
        return None
    trusted = trusted_uids()
    # Upper level first: in another user's 0700 directory the lower one cannot be read.
    for directory in (socket_path.parent.parent, socket_path.parent):
        try:
            st = os.lstat(directory)
            if stat.S_ISLNK(st.st_mode):
                if st.st_uid not in trusted:
                    return f"{directory} is a symlink made by another user (uid {st.st_uid})"
                st = os.stat(directory)
        except FileNotFoundError:
            continue
        except OSError as exc:
            return f"{directory} cannot be inspected ({exc.strerror})"
        if st.st_uid not in trusted:
            return f"{directory} belongs to another user (uid {st.st_uid})"
        if repair and st.st_uid == os.geteuid() and _open_to_all(st.st_mode):
            try:
                os.chmod(directory, stat.S_IMODE(st.st_mode) & ~0o022)
                st = os.stat(directory)
            except OSError:
                pass  # reported below
        if _open_to_all(st.st_mode):
            return f"{directory} is writable by every user (fix with: chmod go-w {directory})"
    return None


def _open_to_all(mode: int) -> bool:
    """World-writable without the sticky bit: anyone can swap the entries in it."""
    return bool(mode & stat.S_IWOTH) and not mode & stat.S_ISVTX


def peer_problem(conn: socket.socket) -> str | None:
    """Why the process answering on *conn* cannot be trusted, or None.

    Linux only (``SO_PEERCRED``). Elsewhere, and where the call fails, the directory
    check above is what protects the connection.
    """
    if not sys.platform.startswith("linux") or not hasattr(socket, "SO_PEERCRED"):
        return None
    try:
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _pid, uid, _gid = struct.unpack("3i", raw)
    except (OSError, struct.error):
        return None
    if uid in trusted_uids():
        return None
    return f"the process listening there belongs to another user (uid {uid})"
