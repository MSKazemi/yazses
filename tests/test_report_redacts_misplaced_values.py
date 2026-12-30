"""A value outside any `[section]` table is redacted like one inside it."""
from __future__ import annotations

import json

import pytest

from yazses.system import report


@pytest.mark.parametrize(
    "source",
    [
        'initial_prompt = "Jane Roe, Acme Corp"\n',
        '[[snippets]]\nsig = "Jane Roe, Acme Corp"\n',
        'stt = "Jane Roe, Acme Corp"\n',
    ],
)
def test_the_bundle_does_not_carry_the_value(tmp_path, source):
    config = tmp_path / "config.toml"
    config.write_text(source, encoding="utf-8")
    bundle = report.collect(
        config_file=config, log_file=tmp_path / "no.log", data_dir=tmp_path, status=None
    )
    assert "Jane Roe" not in json.dumps(bundle)
