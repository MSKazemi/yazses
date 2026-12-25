"""`scripts/check-sandbox-paths.py` judges the paths YazSes resolves, not the variables.

A scratch ``XDG_RUNTIME_DIR`` with the wrong mode looks sandboxed in the environment
while platformdirs uses the real ``/run/user/<uid>``. The script only resolves paths,
so the failing cases here touch nothing.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-sandbox-paths.py"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="XDG paths are Linux's")


def _check(root: Path, runtime: Path) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, HOME=str(root / "home"), XDG_RUNTIME_DIR=str(runtime))
    for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
        env[f"XDG_{kind}_HOME"] = str(root / kind.lower())
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(root)], env=env, capture_output=True, text=True
    )


def _runtime(root: Path, mode: int) -> Path:
    runtime = root / "run"
    runtime.mkdir()
    runtime.chmod(mode)  # explicit: mkdir's mode is filtered by the umask
    return runtime


def test_a_private_runtime_directory_passes(tmp_path):
    result = _check(tmp_path, _runtime(tmp_path, 0o700))
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("mode", [0o755, 0o775])
def test_a_runtime_directory_platformdirs_rejects_fails(tmp_path, mode):
    result = _check(tmp_path, _runtime(tmp_path, mode))
    assert result.returncode == 1
    assert "ipc_socket resolves to" in result.stderr


def test_a_runtime_directory_that_does_not_exist_yet_fails(tmp_path):
    result = _check(tmp_path, tmp_path / "run")
    assert result.returncode == 1
    assert "does not exist" in result.stderr
