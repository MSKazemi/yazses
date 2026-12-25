"""Removing the .deb stops each user's service and takes postinst's links with it."""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Debian maintainer script")


def _built_prerm() -> str:
    text = (ROOT / "scripts/build-deb.sh").read_text(encoding="utf-8")
    start = text.index("DEBIAN/prerm\" <<'EOF'\n")
    return text[text.index("\n", start) + 1 : text.index("\nEOF\n", start)]


def _packaged_prerm() -> str:
    return (ROOT / "debian/prerm").read_text(encoding="utf-8")


def _run(script: str, action: str, tmp_path: Path) -> tuple[Path, str]:
    """Run *script* with /run/user and /usr/bin moved under *tmp_path*."""
    run_user, usr_bin, fakes = tmp_path / "run", tmp_path / "bin", tmp_path / "fakes"
    for d in (run_user / "1000", usr_bin, fakes):
        d.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "calls"
    (fakes / "runuser").write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n', encoding="utf-8")
    (fakes / "id").write_text("#!/bin/sh\necho someone\n", encoding="utf-8")
    for f in fakes.iterdir():
        f.chmod(0o755)
    (usr_bin / "yazses").symlink_to("/home/someone/.local/bin/yazses")
    (usr_bin / "yazses-daemon").write_text("a real file, not ours", encoding="utf-8")
    script = script.replace("/run/user", str(run_user)).replace("/usr/bin/", f"{usr_bin}/")
    sock = socket.socket(socket.AF_UNIX)
    cwd = os.getcwd()
    try:
        os.chdir(run_user / "1000")  # AF_UNIX paths are length-limited
        sock.bind("bus")
    finally:
        os.chdir(cwd)
    try:
        subprocess.run(
            [shutil.which("bash") or "bash", "-c", script, "prerm", action],
            check=True,
            env={**os.environ, "PATH": f"{fakes}:{os.environ['PATH']}"},
        )
    finally:
        sock.close()
    return usr_bin, log.read_text(encoding="utf-8") if log.exists() else ""


@pytest.mark.parametrize("script", [_built_prerm, _packaged_prerm])
def test_remove_reaches_the_users_bus_and_drops_the_links(script, tmp_path):
    usr_bin, calls = _run(script(), "remove", tmp_path)
    assert "-u someone" in calls and "XDG_RUNTIME_DIR=" in calls
    assert "disable --now yazses.service" in calls
    assert not (usr_bin / "yazses").is_symlink()
    assert (usr_bin / "yazses-daemon").exists()


@pytest.mark.parametrize("script", [_built_prerm, _packaged_prerm])
def test_upgrade_leaves_the_service_enabled(script, tmp_path):
    usr_bin, calls = _run(script(), "upgrade", tmp_path)
    assert calls == ""
    assert (usr_bin / "yazses").is_symlink()
