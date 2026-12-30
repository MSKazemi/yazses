"""The FreeBSD leg keeps the suite's temp files off the guest's UFS root (#987).

The guest kernel panicked in UFS soft updates under the suite's temp-file churn
(``flush_newblk_dep: Bad newblk``). The job therefore mounts a tmpfs and points
``TMPDIR`` at it before pytest. These tests run that shell block as written, with
a stand-in ``mount``, because no other check can see it work: the leg is advisory,
so a mistake here would not turn anything red.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

TEST_YML = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test.yml"
_START = "# --- tmpfs for pytest (#987) ---"
_END = "# --- end tmpfs (#987) ---"


def _guest_script() -> str:
    steps = yaml.safe_load(TEST_YML.read_text(encoding="utf-8"))["jobs"]["freebsd"]["steps"]
    return next(step for step in steps if step.get("id") == "vm")["with"]["run"]


def test_the_tmpfs_is_set_up_before_pytest_starts() -> None:
    script = _guest_script()
    assert script.index(_START) < script.index(_END) < script.index("python -m pytest tests/")


@pytest.mark.skipif(sys.platform == "win32", reason="runs the guest's POSIX sh block")
@pytest.mark.parametrize("mount_status", [0, 1])
def test_tmpdir_moves_only_when_the_mount_succeeds(tmp_path: Path, mount_status: int) -> None:
    script = _guest_script()
    block = script[script.index(_START) : script.index(_END)]
    mount_point = tmp_path / "mem"
    block = block.replace("/tmp/ymem", str(mount_point))
    harness = (
        "set -e\n"
        f'mount() {{ echo "mount $*"; return {mount_status}; }}\n'
        f"{block}\n"
        'echo "TMPDIR=${TMPDIR-unset}"\n'
    )

    out = subprocess.run(
        ["sh", "-c", harness], env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True
    )

    # A failed mount must not end the job: the suite then runs as it did before.
    assert out.returncode == 0, out.stderr
    assert "-t tmpfs" in out.stdout
    expected = str(mount_point) if mount_status == 0 else "unset"
    assert out.stdout.splitlines()[-1] == f"TMPDIR={expected}"
