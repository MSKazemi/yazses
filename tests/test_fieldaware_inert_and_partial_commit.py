"""Field-Aware Dictation says when it cannot work; a partial paced commit keeps the rest."""
from __future__ import annotations

import pathlib

import pytest

from tests.test_staged_bookkeeping import _staged_daemon
from yazses.config import Config
from yazses.core.daemon import Daemon
from yazses.inject import target
from yazses.platform import get_platform
from yazses.staged.buffer import untyped_chunks
from yazses.system import doctor

# The daemon and CLI here must not reach the real user directories.
pytestmark = pytest.mark.usefixtures("sandbox_paths")


def _atspi(monkeypatch, *, installed: bool, bus: bool | None = True):
    monkeypatch.setattr(target.AtspiFocusTracker, "available", staticmethod(lambda: installed))
    monkeypatch.setattr(target, "atspi_bus_reachable", lambda: bus)


@pytest.mark.parametrize(
    "installed, bus, expected",
    [(False, True, "AT-SPI"), (True, False, "accessibility bus")],
)
def test_the_blocker_names_what_is_missing(monkeypatch, installed, bus, expected):
    _atspi(monkeypatch, installed=installed, bus=bus)
    assert expected in target.field_role_blocker()


@pytest.mark.parametrize("bus", [True, None])
def test_no_blocker_when_the_role_can_be_read(monkeypatch, bus):
    _atspi(monkeypatch, installed=True, bus=bus)
    assert target.field_role_blocker() is None


def test_the_daemon_warns_once_without_a_notification(monkeypatch, caplog, mocker):
    _atspi(monkeypatch, installed=False)
    d = Daemon(config=Config(), platform=get_platform())
    d._notify_spoken = mocker.MagicMock()
    d._check_fieldaware()
    d._check_fieldaware()
    assert caplog.text.count("password fields are NOT refused") == 1
    d._notify_spoken.assert_not_called()


@pytest.mark.parametrize("installed, status", [(False, "WARN"), (True, "OK")])
def test_doctor_has_a_row_for_it(monkeypatch, installed, status):
    _atspi(monkeypatch, installed=installed)
    cfg = Config()
    cfg.fieldaware.enabled = True
    rows = doctor._config_summary(cfg, pathlib.Path("/nonexistent/config.toml"))
    assert [s for name, s, _ in rows if name == "Field-Aware Dictation"] == [status]


@pytest.mark.parametrize(
    "chunks, typed, rest",
    [
        (["one, two,", "three"], "one,", ["two,", "three"]),
        (["one,", "two"], "one,", ["two"]),
        (["one", "two, three"], "one two,", ["three"]),
        (["one,", "\n", "two"], "one,", ["two"]),
        (["one"], "one", []),
        (["one"], "other", None),
    ],
)
def test_untyped_chunks(chunks, typed, rest):
    assert untyped_chunks(chunks, typed) == rest


def _paced(mocker):
    d = _staged_daemon(mocker, "commit that")
    d._config.srpace.enabled = True
    mocker.patch("yazses.core.daemon.time.sleep")
    d._staged.stage("First clause, then another.")
    d._staged.stage("And a third.")
    return d


_REST = ["then another.", "And a third."]


def test_a_commit_that_fails_part_way_keeps_only_the_untyped_rest(mocker):
    d = _paced(mocker)
    d._injector.inject.side_effect = [None, RuntimeError("no ydotool")]
    d._on_hold_end()
    assert d._staged.chunks == _REST


def test_a_commit_refused_part_way_keeps_only_the_untyped_rest(mocker):
    d = _paced(mocker)
    mocker.patch.object(d, "_fieldaware_refuses", return_value=True)
    d._on_hold_end()
    assert d._injector.inject.call_count == 1
    assert d._staged.chunks == _REST
