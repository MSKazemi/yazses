"""The FreeBSD leg's host-side diagnostics (#987) must stay harmless.

They run after the VM step has failed, on a host whose VM data directory holds a
private SSH key next to the one file worth reading. So: failure-only, nothing
uploaded, only the serial log read, and no missing command may turn into an error of
its own. The shell is taken from the workflow and run for real against a fake HOME,
with a PATH that holds text tools only, so no ssh, sudo or process tool is reached.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys

import pytest
import yaml

WORKFLOW = pathlib.Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test.yml"
TEXT_TOOLS = ("tr", "cut", "sed", "tail", "wc", "date")


def _steps() -> tuple[dict, dict]:
    """The VM step and the diagnostics step of the `freebsd` job."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["freebsd"]["steps"]
    (vm,) = [s for s in steps if str(s.get("uses", "")).startswith("vmactions/freebsd-vm@")]
    (diagnostics,) = [s for s in steps if "#987" in str(s.get("name", ""))]
    assert steps.index(diagnostics) > steps.index(vm)
    return vm, diagnostics


def test_runs_only_when_the_vm_step_failed() -> None:
    vm, diagnostics = _steps()
    assert diagnostics["if"] == f"failure() && steps.{vm['id']}.outcome == 'failure'"
    assert "uses" not in diagnostics, "no action, so nothing can be uploaded from here"


def _run(tmp_path: pathlib.Path, tools: tuple[str, ...]) -> str:
    bash = shutil.which("bash")
    if sys.platform == "win32" or bash is None:
        pytest.skip("needs a POSIX bash")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in tools:
        found = shutil.which(tool)
        if found is None:
            pytest.skip(f"needs {tool}")
        (bin_dir / tool).symlink_to(found)
    script = tmp_path / "diagnostics.sh"
    script.write_text(_steps()[1]["run"], encoding="utf-8")
    # The flags GitHub uses for `shell: bash`.
    done = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        env={"HOME": str(tmp_path / "home"), "PATH": str(bin_dir)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def test_every_command_may_be_missing(tmp_path: pathlib.Path) -> None:
    out = _run(tmp_path, tools=())
    assert "no serial log found" in out
    assert "ssh probe exit status: 127" in out, "the script must reach its last line"


def test_reads_the_serial_log_and_nothing_else(tmp_path: pathlib.Path) -> None:
    data = tmp_path / "home/work/_actions/vmactions/freebsd-vm/0000/output/freebsd/v0"
    data.mkdir(parents=True)
    (data / "freebsd-0-host.id_rsa").write_text("PRIVATE-KEY-MARKER\n", encoding="utf-8")
    lines = [f"console line {n}" for n in range(200)] + [
        "::error::from the guest",
        "text ##[error]from the guest",
    ]
    (data / "freebsd-0.serial.log").write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")

    out = _run(tmp_path, tools=TEXT_TOOLS)

    assert "PRIVATE-KEY-MARKER" not in out
    assert "| console line 199" in out
    assert "| console line 0\n" not in out, "the tail must be bounded"
    assert "| ::error::from the guest" in out
    assert "\n::error::" not in out, "guest text must not start a workflow command"
    assert "| text ## [error]from the guest" in out
    assert "##[" not in out, "guest text must not carry the legacy workflow-command form"
