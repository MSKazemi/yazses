"""`install_autostart` must load the plist it wrote, or say that it did not.

launchd keeps the definition it bootstrapped and refuses a second bootstrap, so a
fake that only returns exit codes would miss a changed plist that never applied.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from yazses.platform.macos import lifecycle as lc


class _Launchd:
    """The parts of ``launchctl`` the lifecycle uses, with one job slot."""

    def __init__(self, plist, *, loaded=None, bootstrap=0, bootout=0, polls_to_exit=0):
        self.plist = plist
        self.loaded = loaded
        self.bootstrap = bootstrap
        self.bootout = bootout
        self.polls_to_exit = polls_to_exit
        self.stopping = False
        self.verbs: list[str] = []

    def run(self, cmd, **kwargs):
        verb = cmd[1]
        self.verbs.append(verb)
        code = 0
        if verb == "bootstrap":
            code = self.bootstrap or (5 if self.loaded is not None else 0)
            if code == 0:
                self.loaded = self.plist.read_text(encoding="utf-8")
        elif verb == "bootout":
            code = self.bootout
            self.stopping = code in (0, 36)
        elif verb == "print":
            if self.stopping:
                if self.polls_to_exit:
                    self.polls_to_exit -= 1
                else:
                    self.loaded, self.stopping = None, False
            code = 0 if self.loaded is not None else 113
        stderr = f"{verb} failed: {code}\n" if code else ""
        return SimpleNamespace(returncode=code, stdout="", stderr=stderr)


def _setup(tmp_path, monkeypatch, *, previous=None, **launchd):
    monkeypatch.setattr(lc.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(lc.os, "getuid", lambda: 501, raising=False)
    monkeypatch.setattr(lc.time, "sleep", lambda s: None)
    paths = SimpleNamespace(log_dir=tmp_path / "logs", data_dir=tmp_path / "data")
    lifecycle = lc.MacosLifecycle(paths)
    path = lifecycle._plist_path
    if previous is not None:
        path.parent.mkdir(parents=True)
        path.write_text(previous, encoding="utf-8")
    fake = _Launchd(path, **launchd)
    monkeypatch.setattr(lc.subprocess, "run", fake.run)
    return lifecycle, fake, path


def test_a_refused_bootstrap_raises_with_launchctls_reason(tmp_path, monkeypatch):
    lifecycle, _, _ = _setup(tmp_path, monkeypatch, bootstrap=5)

    with pytest.raises(RuntimeError, match="bootstrap failed: 5"):
        lifecycle.install_autostart()


def test_a_first_install_bootstraps_without_a_bootout(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch)

    lifecycle.install_autostart()

    assert fake.loaded == path.read_text(encoding="utf-8")
    assert "bootout" not in fake.verbs


@pytest.mark.parametrize(("bootout", "polls"), [(0, 0), (36, 3)])
def test_a_changed_plist_is_reloaded_once_the_old_job_is_gone(
    tmp_path, monkeypatch, bootout, polls
):
    lifecycle, fake, path = _setup(
        tmp_path,
        monkeypatch,
        previous="old",
        loaded="old",
        bootout=bootout,
        polls_to_exit=polls,
    )

    lifecycle.install_autostart()

    assert fake.loaded == path.read_text(encoding="utf-8") != "old"


def test_an_unchanged_loaded_agent_is_not_restarted(tmp_path, monkeypatch):
    lifecycle, fake, _ = _setup(tmp_path, monkeypatch)
    lifecycle.install_autostart()
    fake.verbs.clear()

    lifecycle.install_autostart()

    assert fake.verbs == ["print"]


def test_a_job_that_will_not_unload_is_reported_and_retried(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch, previous="old", loaded="old", bootout=5)

    with pytest.raises(RuntimeError, match="bootout failed: 5"):
        lifecycle.install_autostart()
    assert path.read_text(encoding="utf-8") == "old"

    fake.bootout = 0
    lifecycle.install_autostart()
    assert fake.loaded == path.read_text(encoding="utf-8") != "old"


def test_a_refused_reload_is_reported(tmp_path, monkeypatch):
    lifecycle, fake, _ = _setup(tmp_path, monkeypatch, previous="old", loaded="old", bootstrap=5)

    with pytest.raises(RuntimeError, match="is not loaded"):
        lifecycle.install_autostart()
    assert fake.loaded is None


def test_disable_removes_the_login_item_without_stopping_the_job(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch)
    lifecycle.install_autostart()
    fake.verbs.clear()

    lifecycle.uninstall_autostart()

    assert not path.exists()
    assert fake.verbs == []
    assert fake.loaded is not None


def test_enable_after_disable_leaves_the_loaded_job_running(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch)
    lifecycle.install_autostart()
    lifecycle.uninstall_autostart()
    lifecycle.uninstall_autostart()  # a second disable keeps what the first recorded
    fake.verbs.clear()

    lifecycle.install_autostart()

    assert fake.verbs == ["print"]
    assert path.read_text(encoding="utf-8") == fake.loaded


def test_enable_after_disable_reloads_a_changed_definition(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch, previous="old", loaded="old")
    lifecycle.uninstall_autostart()

    lifecycle.install_autostart()

    assert fake.loaded == path.read_text(encoding="utf-8") != "old"


def test_the_saved_copy_is_not_trusted_after_a_later_enable(tmp_path, monkeypatch):
    lifecycle, fake, path = _setup(tmp_path, monkeypatch)
    lifecycle.install_autostart()
    lifecycle.uninstall_autostart()
    lifecycle.install_autostart()
    fake.loaded = "another definition"  # reloaded since the copy was taken
    path.unlink()  # by hand, so nothing records what is loaded now

    lifecycle.install_autostart()

    assert fake.loaded == path.read_text(encoding="utf-8")
