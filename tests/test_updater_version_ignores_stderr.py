"""A warning on stderr is not a version number."""
from __future__ import annotations

from types import SimpleNamespace

from yazses.system.updater import installed_version


def test_a_stderr_warning_does_not_become_the_installed_version():
    def runner(*_args, **_kwargs):
        return SimpleNamespace(
            returncode=0,
            stdout="yazses 2.19.0\n",
            stderr="DeprecationWarning: something is deprecated\n",
        )

    assert installed_version(runner=runner) == "2.19.0"
