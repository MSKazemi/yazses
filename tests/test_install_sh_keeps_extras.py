"""Re-running install.sh must not drop what `uv tool install --force` would replace."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).resolve().parent.parent / "install.sh"

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="install.sh is Linux only")


def _run(tmp_path: Path, receipt: str | None, **extra_env: str) -> tuple[list[str], str]:
    """Run install.sh against a fake `uv`; return its install argv and the output."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool_dir = tmp_path / "tools"
    log = tmp_path / "uv.log"
    if receipt is not None:
        env_bin = tool_dir / "yazses" / "bin"
        env_bin.mkdir(parents=True)
        (tool_dir / "yazses" / "uv-receipt.toml").write_text(receipt, encoding="utf-8")
        # Without the yazses package: the receipt alone must be enough.
        (env_bin / "python").symlink_to(sys.executable)
    fakes = {
        "uv": f'if [ "$2" = dir ]; then echo "{tool_dir}"; else printf "%s\\n" "$@" > "{log}"; fi',
        "yazses": "exit 0",
        "git": "exit 0",
        "cc": "exit 0",
        # Tripwires are not needed here, but the preflight must never reach the real ones.
        "sudo": "exit 0",
        "apt-get": "exit 0",
    }
    for name, body in fakes.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               HOME=str(tmp_path), **extra_env)
    result = subprocess.run(["bash", str(INSTALL_SH)], env=env, check=True,
                            capture_output=True, text=True, timeout=60)
    return log.read_text(encoding="utf-8").splitlines(), result.stdout + result.stderr


_RECEIPT = """
[tool]
requirements = [
    { name = "yazses", extras = ["gaze"], git = "https://example.invalid/y.git" },
    { name = "pyside6", specifier = ">=6.11.1,<6.12" },
    { name = "onnx-asr", extras = ["cpu", "hub"], specifier = ">=0.12" },
]
"""


def test_a_rerun_keeps_the_recorded_packages_and_extras(tmp_path: Path) -> None:
    argv, _ = _run(tmp_path, _RECEIPT)

    assert "onnx-asr[cpu,hub]>=0.12" in argv
    assert argv[-1].startswith("yazses[gaze] @ git+")
    assert sum("pyside6" in a.lower() for a in argv) == 1


def test_a_fresh_install_is_unchanged(tmp_path: Path) -> None:
    argv, _ = _run(tmp_path, None)

    assert argv.count("--with") == 1
    assert argv[-1] == "yazses"


def test_an_unreadable_receipt_warns_and_still_installs(tmp_path: Path) -> None:
    argv, output = _run(tmp_path, "not toml [[[")

    assert argv[-1] == "yazses"
    assert "Could not read the existing install" in output


def test_keeping_can_be_turned_off(tmp_path: Path) -> None:
    argv, _ = _run(tmp_path, _RECEIPT, YAZSES_KEEP_EXTRAS="0")

    assert argv.count("--with") == 1
    assert argv[-1] == "yazses"
