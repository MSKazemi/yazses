"""A reinstall built from the uv receipt keeps where each requirement came from."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from yazses.system import deps


def _argv(tmp_path: Path, *entries: str) -> list[str]:
    receipt = tmp_path / "uv-receipt.toml"
    receipt.write_text(f"[tool]\nrequirements = [{', '.join(entries)}]\n", encoding="utf-8")
    parsed = deps._read_receipt(receipt)
    assert parsed is not None
    target, _extras, withs = parsed
    return deps._merged_install_argv(target, withs, ["onnx-asr"], environment={"sys_platform": "win32"})


@pytest.mark.parametrize("key", ["directory", "path"])
def test_a_local_source_is_not_replaced_by_the_index(tmp_path, key):
    source = tmp_path / "src"
    argv = _argv(tmp_path, f'{{ name = "yazses", {key} = {json.dumps(str(source))} }}')
    assert argv[-1] == f"yazses @ {source.as_uri()}"


def test_an_editable_source_stays_editable(tmp_path):
    argv = _argv(
        tmp_path,
        '{ name = "yazses", extras = ["desktop"], editable = "/co/yazses" }',
        '{ name = "helper", editable = "/co/helper" }',
    )
    assert argv[-2:] == ["--editable", "/co/yazses[desktop]"]
    assert argv[argv.index("--with-editable") + 1] == "/co/helper"


def test_a_git_source_keeps_its_branch_and_not_the_resolved_commit(tmp_path):
    argv = _argv(tmp_path, '{ name = "yazses", git = "https://example.invalid/r?branch=dev#abc123" }')
    assert argv[-1] == "yazses @ git+https://example.invalid/r@dev"


def test_a_url_source_is_kept(tmp_path):
    argv = _argv(tmp_path, '{ name = "yazses", url = "https://example.invalid/y.tar.gz" }')
    assert argv[-1] == "yazses @ https://example.invalid/y.tar.gz"
