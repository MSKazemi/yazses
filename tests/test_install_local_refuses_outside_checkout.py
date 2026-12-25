"""install-local.sh must not tear down an install it cannot replace.

The .deb used to ship it as ``/usr/share/yazses/install.sh``, where it stopped the
service and uninstalled the uv tool before failing to build from ``/usr/share``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell scripts")


def test_refuses_before_touching_anything(tmp_path: Path) -> None:
    copy = tmp_path / "share" / "yazses" / "install.sh"
    copy.parent.mkdir(parents=True)
    shutil.copy(ROOT / "scripts" / "install-local.sh", copy)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    for name in ("systemctl", "uv"):
        fake = bin_dir / name
        fake.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n', encoding="utf-8")
        fake.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               HOME=str(tmp_path))

    result = subprocess.run(["bash", str(copy)], env=env, capture_output=True, text=True)

    assert result.returncode != 0
    assert "not a YazSes source checkout" in result.stdout
    assert not log.exists()
