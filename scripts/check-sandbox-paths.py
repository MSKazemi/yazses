#!/usr/bin/env python3
"""Exit non-zero unless every path YazSes resolves lies inside a sandbox root.

    python scripts/check-sandbox-paths.py "$SANDBOX_ROOT"

Checking the environment variables is not enough. platformdirs accepts
``$XDG_RUNTIME_DIR`` only if it is an absolute, non-symlink directory owned by this
user with mode exactly 0700, below parents that nobody else can write to (unless
sticky). Otherwise it warns once and uses the real ``/run/user/<uid>``, where the
running daemon's ``daemon.sock`` is. A plain ``mkdir`` under umask 002 is enough.

This only resolves paths: it creates, opens and connects to nothing.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_NAMES = (
    "config_dir", "state_dir", "cache_dir", "log_dir", "data_dir",
    "config_file", "pid_file", "ipc_socket",
)


def problems(root: Path) -> list[str]:
    """One line per way the current process could reach outside *root*."""
    from yazses.platform.factory import get_paths

    root = root.resolve()
    paths = get_paths()
    found = []
    for name in _NAMES:
        resolved = Path(getattr(paths, name)).resolve()
        if root not in resolved.parents:
            found.append(f"{name} resolves to {resolved}, outside {root}")
    # A runtime directory that does not exist yet passes the check above, and is
    # rejected later if whatever creates it does not use mode 0700.
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and sys.platform not in ("win32", "darwin") and not Path(runtime).is_dir():
        found.append(f"XDG_RUNTIME_DIR={runtime} does not exist; create it with mode 0700")
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 1 or not argv[0]:
        print("usage: check-sandbox-paths.py SANDBOX_ROOT", file=sys.stderr)
        return 2
    found = problems(Path(argv[0]))
    for line in found:
        print(f"sandbox check: FAIL {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
