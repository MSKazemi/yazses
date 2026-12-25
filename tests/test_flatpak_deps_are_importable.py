"""The Flatpak's pinned wheels must import together, not merely install.

The generator resolved for ``x86_64-manylinux2014``. Current onnxruntime wheels
are ``manylinux_2_27``, so the resolver walked back to 1.16.3 while numpy stayed
at 2.x. The build passed and the VAD import failed.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github" / "workflows" / "flatpak.yml"
GENERATED = REPO / "packaging" / "flatpak" / "python3-yazses.json"

_spec = importlib.util.spec_from_file_location(
    "check_flatpak_deps", REPO / "scripts" / "check-flatpak-deps.py"
)
assert _spec and _spec.loader
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)


@pytest.mark.parametrize(
    ("numpy", "ort", "ok"),
    [
        ("2.4.6", "1.16.3", False),
        ("2.0.0", "1.18.1", False),
        ("2.4.6", "1.19.0", True),
        ("2.4.6", "1.28.0", True),
        ("1.26.4", "1.16.3", True),
    ],
)
def test_numpy_2_needs_onnxruntime_1_19(numpy: str, ort: str, ok: bool) -> None:
    assert (check.problems({"numpy": numpy, "onnxruntime": ort}) == []) is ok


def test_a_list_without_either_package_is_not_a_pass() -> None:
    assert check.problems({})


def test_the_command_fails_on_the_bad_pair(tmp_path: pathlib.Path) -> None:
    urls = [
        "https://example.invalid/numpy-2.4.6-cp311-cp311-manylinux_2_28_x86_64.whl",
        "https://example.invalid/onnxruntime-1.16.3-cp311-cp311-manylinux2014_x86_64.whl",
    ]
    path = tmp_path / "deps.json"
    path.write_text(json.dumps({"sources": [{"url": u} for u in urls]}), encoding="utf-8")
    assert check.main([str(path)]) == 1


def test_the_committed_list_imports() -> None:
    versions = check.wheel_versions(json.loads(GENERATED.read_text(encoding="utf-8")))
    # The one known-bad file, which only the Flatpak workflow can regenerate
    # (it resolves from PyPI). Any other bad pair fails.
    if (versions.get("numpy"), versions.get("onnxruntime")) == ("2.4.6", "1.16.3"):
        pytest.xfail("python3-yazses.json awaits regeneration by the Flatpak workflow")
    assert check.problems(versions) == []


def test_the_generator_resolves_for_a_glibc_that_current_wheels_use() -> None:
    """onnxruntime needs 2.27; the KDE 6.7 runtime (freedesktop 23.08) has 2.38."""
    text = WORKFLOW.read_text(encoding="utf-8")
    target = re.search(r"--python-platform x86_64-manylinux_2_(\d+)", text)
    assert target, "the generate job must name a manylinux_2_N platform"
    assert 27 <= int(target.group(1)) <= 38


def test_the_generate_job_runs_the_check() -> None:
    assert "scripts/check-flatpak-deps.py" in WORKFLOW.read_text(encoding="utf-8")
