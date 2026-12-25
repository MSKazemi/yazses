"""The APT publish commit names what it published, with no unbound-variable error.

Runs the real script against a local bare remote; every packaging tool is a fake.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "update-apt-repo.sh"

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the APT publish runs on Linux"
)


def test_commit_subject_names_the_published_package(tmp_path: Path) -> None:
    git = shutil.which("git")
    assert git
    bindir = tmp_path / "bin"
    bindir.mkdir()

    def fake(name: str, body: str) -> None:
        path = bindir / name
        path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    # `remote set-url` is swallowed so that origin stays the local bare repository.
    fake("git", f'[[ "$1 $2" == "remote set-url" ]] && exit 0\nexec "{git}" "$@"')
    fake("sudo", "exit 0")
    fake("dpkg-deb", "echo 'yazses 9.9.9 all'")
    fake("dpkg-scanpackages", "echo packages")
    fake("apt-ftparchive", "echo release")
    fake("gpg", 'while (($#)); do [[ $1 == -o ]] && echo signed > "$2"; shift; done; echo key')

    env = dict(
        os.environ,
        PATH=f"{bindir}{os.pathsep}{os.environ['PATH']}",
        HOME=str(tmp_path),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GITHUB_TOKEN="fake",
        GITHUB_REPOSITORY="example/example",
    )

    def run(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, check=True)

    origin, work = tmp_path / "origin.git", tmp_path / "work"
    run(git, "init", "-q", "--bare", str(origin), cwd=tmp_path)
    run(git, "init", "-q", str(work), cwd=tmp_path)
    run(git, "remote", "add", "origin", str(origin), cwd=work)
    deb = tmp_path / "yazses_9.9.9_amd64.deb"
    deb.write_bytes(b"deb")

    result = run("bash", str(SCRIPT), str(deb), "KEY", cwd=work)

    assert "unbound variable" not in result.stderr
    subject = run(git, "log", "-1", "--format=%s", "gh-pages", cwd=origin).stdout.strip()
    assert subject == "apt: publish yazses_9.9.9_all"
