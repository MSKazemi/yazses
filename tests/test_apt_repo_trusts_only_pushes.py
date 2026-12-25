"""`apt-repo.yml` signs and publishes another run's .debs, so it must choose the run.

`workflow_run` matches a workflow by name and fires for runs a fork pull request started.
Without these conditions such a run's `deb-package-*` artifacts reach the signing key.
"""

from __future__ import annotations

from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml", reason="PyYAML ships with the docs group")

_APT = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "apt-repo.yml"


def _job() -> dict:
    return yaml.safe_load(_APT.read_text(encoding="utf-8"))["jobs"]["update-apt-repo"]


def test_an_automatic_run_needs_a_successful_tag_run_of_this_repository() -> None:
    condition = " ".join(_job()["if"].split())
    assert (
        "(github.event.workflow_run.conclusion == 'success' && "
        "(github.event.workflow_run.event == 'push' || "
        "(github.event.workflow_run.event == 'workflow_dispatch' && "
        "startsWith(github.event.workflow_run.head_branch, 'v'))) && "
        "github.event.workflow_run.head_repository.full_name == github.repository)"
    ) in condition


def test_the_auto_detected_run_is_filtered_the_same_way() -> None:
    run = next(s["run"] for s in _job()["steps"] if s.get("id") == "run_id")
    assert '(.event=="push" or .event=="workflow_dispatch")' in run
    assert '(.head_branch|startswith("v"))' in run
    assert ".head_repository.full_name==env.GITHUB_REPOSITORY" in run
