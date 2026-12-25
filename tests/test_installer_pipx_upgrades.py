"""The pipx installers must upgrade an existing install, not only report success.

``pipx install`` exits 0 and changes nothing when the package is already there, so
``pipx install X || pipx upgrade X`` never reached the upgrade.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts")


def _fake(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _env(tmp_path: Path, upgrade_exit: int = 0) -> tuple[dict[str, str], Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "pipx.log"
    # `install` behaves as real pipx does for an installed package: exit 0, no change.
    _fake(bin_dir, "pipx",
          f'echo "$1" >> "{log}"\n[ "$1" = upgrade ] && exit {upgrade_exit}\nexit 0')
    for name in ("sudo", "systemctl", "yazses", "getent", "id"):
        _fake(bin_dir, name, "exit 0")
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               HOME=str(tmp_path), USER="nobody")
    return env, log


@pytest.mark.parametrize("upgrade_exit", [0, 1])
def test_install_pipx_script_upgrades_an_existing_install(
    tmp_path: Path, upgrade_exit: int
) -> None:
    # A failed upgrade (offline) must not abort the rest of the setup.
    env, log = _env(tmp_path, upgrade_exit)
    subprocess.run(["bash", str(ROOT / "install-pipx.sh")], env=env, check=True,
                   capture_output=True)
    assert "upgrade" in log.read_text(encoding="utf-8").split()


@pytest.mark.parametrize("script", ["scripts/build-deb.sh", "debian/postinst"])
@pytest.mark.parametrize("upgrade_exit", [0, 1])
def test_deb_postinst_upgrades_an_existing_install(
    tmp_path: Path, script: str, upgrade_exit: int
) -> None:
    text = (ROOT / script).read_text(encoding="utf-8")
    command = re.search(r'"(if pipx install [^"]*)"', text)
    assert command, f"{script} no longer has the pipx install command"
    env, log = _env(tmp_path, upgrade_exit)
    # A failed upgrade (offline) warns and must not leave dpkg half-configured.
    subprocess.run(["bash", "-c", command.group(1)], env=env, check=True,
                   capture_output=True)
    assert log.read_text(encoding="utf-8").split() == ["install", "upgrade"]


def test_deb_postinst_without_a_user_name_does_not_call_su(tmp_path: Path) -> None:
    # A system service (unattended upgrade) may set neither SUDO_USER nor USER.
    text = (ROOT / "scripts/build-deb.sh").read_text(encoding="utf-8")
    body = text.split("DEBIAN/postinst\" <<'EOF'\n", 1)[1].split("\nEOF\n", 1)[0]
    env, log = _env(tmp_path)
    _fake(tmp_path / "bin", "su", "exit 1")
    del env["USER"]
    env.pop("SUDO_USER", None)
    subprocess.run(["bash", "-c", body, "postinst", "configure"], env=env, check=True,
                   capture_output=True)
    assert not log.exists()
