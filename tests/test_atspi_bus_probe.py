"""The a11y bus probe leaves no shared connection behind and looks where libatspi looks."""
from __future__ import annotations

import sys
from unittest.mock import MagicMock

import pytest

from yazses.inject import target


@pytest.fixture
def gio(monkeypatch):
    """A stub PyGObject, so no real session bus is ever contacted."""
    repository = MagicMock()
    bus = repository.Gio.DBusConnection.new_for_address_sync.return_value
    bus.call_sync.return_value.unpack.return_value = ("unix:path=/a11y",)
    monkeypatch.setitem(sys.modules, "gi", MagicMock(repository=repository))
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    return repository.Gio


def test_the_probe_closes_a_private_connection(gio):
    assert target.atspi_bus_reachable({}) is True
    bus = gio.DBusConnection.new_for_address_sync.return_value
    gio.bus_get_sync.assert_not_called()
    bus.set_exit_on_close.assert_called_once_with(False)
    bus.close_sync.assert_called_once()


def test_a_failed_call_still_closes_the_connection(gio):
    bus = gio.DBusConnection.new_for_address_sync.return_value
    bus.call_sync.side_effect = RuntimeError("no org.a11y.Bus")
    assert target.atspi_bus_reachable({}) is False
    bus.close_sync.assert_called_once()


@pytest.mark.parametrize("prop, expected", [("unix:path=/x", True), ("", False), (None, None)])
def test_x11_reads_the_root_property_before_giving_up(monkeypatch, gio, prop, expected):
    gio.DBusConnection.new_for_address_sync.side_effect = RuntimeError("no session bus")
    monkeypatch.setattr(target, "_x11_a11y_address", lambda name: prop)
    assert target.atspi_bus_reachable({"DISPLAY": ":0"}) is expected


def test_wayland_does_not_read_the_x_property(monkeypatch, gio):
    gio.DBusConnection.new_for_address_sync.side_effect = RuntimeError("no session bus")
    read = MagicMock()
    monkeypatch.setattr(target, "_x11_a11y_address", read)
    env = {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}
    assert target.atspi_bus_reachable(env) is False
    read.assert_not_called()
