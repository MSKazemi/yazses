"""Every spelling of a home path collapses to `~`, and nothing outside it moves (SEC-001).

`test_report_redacts_home_paths_end_to_end.py` proves the *fields* of the bundle are
routed through the redactor, using one POSIX `tmp_path` as home. What it cannot show is
that the guarantee is spelling-agnostic: `_HOME` is a literal-text pattern compiled from
`Path.home()`, and the three platforms spell home three different ways. The bundle is
meant to be pasted into a public issue from any of them, so the prefix has to disappear
in all three while the informative remainder -- the part that says *which* file the
daemon could not read -- survives.

The second half is the negative control, and it is the reason this is not just "grep for
the home string": a filter that also blanked `/opt` and `/var` would make the report
unreadable while hiding nobody. Those are not under home, and they must come out exactly
as they went in.

`_HOME` is pointed at a fake path per case rather than at the real `Path.home()`, so the
test never depends on -- or writes into -- the developer's own account. That is the same
reason the end-to-end file uses `tmp_path`, and the reason the fixtures here hold
`/Users/example`, `/home/example` and `C:\\Users\\example` and never a real username.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from yazses.system import report as report_mod

#: (platform, home as it appears in text, separator used by that platform)
_HOMES = [
    ("macos", "/Users/example", "/"),
    ("linux", "/home/example", "/"),
    ("windows", r"C:\Users\example", "\\"),
]

#: Paths that are absolute but not under home. They identify no account and are the
#: diagnostic half of a bug report, so redaction must leave every one of them alone.
_OUTSIDE_HOME = [
    "/opt/yazses/bin/yazses",
    "/var/log/syslog",
    "/usr/local/lib/python3.11/site-packages/yazses/cli.py",
    r"C:\Windows\System32\cmd.exe",
]


def _strings(node):
    """Every string anywhere in a parsed report: keys and values."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield str(key)
            yield from _strings(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _collect(monkeypatch, tmp_path: Path, home: str, sep: str) -> dict:
    """Build a bundle whose config and log both quote *home*.

    `_ACCOUNT` is disabled so this file measures the home rule alone: the real account
    name is host state, and whether it also matches `example` is another test's question.
    """
    monkeypatch.setattr(report_mod, "_HOME", re.compile(re.escape(home)))
    monkeypatch.setattr(report_mod, "_ACCOUNT", None)

    config = tmp_path / "config.toml"
    model = f"{home}{sep}models{sep}whisper-small"
    config.write_text(
        "\n".join(["[stt]", f"model = {json.dumps(model)}", ""]),
        encoding="utf-8",
    )
    log = tmp_path / "daemon.log"
    log.write_text(
        "\n".join([
            f"2026-01-01 10:00:00,000 INFO yazses.core.daemon: config at "
            f"{home}{sep}.config{sep}yazses{sep}config.toml",
            *_OUTSIDE_HOME,
            "",
        ]),
        encoding="utf-8",
    )
    return report_mod.collect(
        config_file=config, log_file=log, data_dir=tmp_path, status=None,
    )


@pytest.mark.parametrize(("platform", "home", "sep"), _HOMES, ids=[h[0] for h in _HOMES])
def test_the_home_prefix_is_gone_from_every_field(platform, home, sep, monkeypatch, tmp_path):
    report = _collect(monkeypatch, tmp_path, home, sep)

    leaked = [s for s in _strings(report) if home in s]
    assert leaked == [], f"the {platform} home prefix survived into {leaked}"


@pytest.mark.parametrize(("platform", "home", "sep"), _HOMES, ids=[h[0] for h in _HOMES])
def test_the_informative_remainder_survives(platform, home, sep, monkeypatch, tmp_path):
    """`~` alone says a file is under home; the rest says which one, and that is the bug."""
    report = _collect(monkeypatch, tmp_path, home, sep)

    expected_model = f"~{sep}models{sep}whisper-small"
    expected_log = f"~{sep}.config{sep}yazses{sep}config.toml"
    assert report["config"]["stt"]["model"] == expected_model
    assert any(expected_log in line for line in report["log_tail"]), report["log_tail"]


@pytest.mark.parametrize(("platform", "home", "sep"), _HOMES, ids=[h[0] for h in _HOMES])
def test_paths_outside_home_keep_their_form(platform, home, sep, monkeypatch, tmp_path):
    """The negative control: a filter that also rewrites these hides nothing useful."""
    report = _collect(monkeypatch, tmp_path, home, sep)

    tail = "\n".join(report["log_tail"])
    for path in _OUTSIDE_HOME:
        assert path in tail, f"{path!r} was rewritten on {platform}: {tail}"


@pytest.mark.parametrize(("platform", "home", "sep"), _HOMES, ids=[h[0] for h in _HOMES])
def test_a_pasted_bundle_carries_no_home_prefix(platform, home, sep, monkeypatch, tmp_path):
    """The report is JSON on a public issue, so the serialised form is the artifact.

    Searched as values, not raw text: JSON escapes a Windows backslash, so a substring
    search of the serialised output would pass on the platform whose path is longest.
    """
    report = _collect(monkeypatch, tmp_path, home, sep)

    pasted = json.loads(json.dumps(report))
    assert not any(home in s for s in _strings(pasted))
