"""`doctor` must not pass a typing path the daemon will not take, or that cannot type."""

from __future__ import annotations

import pytest

from yazses.system import doctor
from yazses.system.setup import SetupPlan, needs_provisioning


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """Pin the session, the installed tools, the portal and the saved consent."""

    def build(*tools, desktop="GNOME", portal=False, ydotool=False, runs=True):
        from yazses.inject import auto
        from yazses.inject import portal as portal_mod

        monkeypatch.setenv("XDG_CURRENT_DESKTOP", desktop)
        monkeypatch.setattr(
            doctor.shutil, "which", lambda n: f"/usr/bin/{n}" if n in tools else None
        )
        monkeypatch.setattr(doctor, "_binary_runs", lambda cmd: runs)
        monkeypatch.setattr(auto, "ydotool_ready", lambda: ydotool)
        monkeypatch.setattr(portal_mod, "portal_available", lambda: portal)
        monkeypatch.setattr(portal_mod, "read_token", lambda: "")

    return build


def _injection(wayland, configured="auto", consent="ask"):
    rows = doctor._injection_readiness(wayland, not wayland, configured, consent)
    (row,) = [r for r in rows if r[0] == "Injection"]
    return row[1], row[2]


def test_an_unallowed_portal_is_not_a_working_backend(machine):
    machine(portal=True)
    status, detail = _injection(True)
    assert status == "FAIL" and "--allow-portal" in detail


def test_an_allowed_portal_is(machine):
    machine(portal=True)
    assert _injection(True, consent="allow")[0] == "OK"


def test_a_denied_portal_is_not_offered(machine):
    machine(portal=True)
    status, detail = _injection(True, consent="deny")
    assert status == "FAIL" and "--allow-portal" not in detail


@pytest.mark.parametrize("tools,runs", [(("xclip",), True), (("xclip", "xdotool"), False)])
def test_x11_without_a_working_xdotool_fails(machine, tools, runs):
    machine(*tools, runs=runs)
    assert _injection(False)[0] == "FAIL"


@pytest.mark.parametrize(
    "wayland,tools,expected",
    [
        (False, ("xclip", "xdotool"), "OK"),
        (False, ("xclip",), "FAIL"),
        (False, ("wl-copy", "xdotool"), "FAIL"),
        (True, ("xclip", "wtype"), "FAIL"),
        (True, ("wl-copy",), "FAIL"),
        (True, ("wl-copy", "wtype"), "FAIL"),  # GNOME blocks wtype
    ],
)
def test_forced_clipboard_needs_both_halves(machine, wayland, tools, expected):
    machine(*tools)
    assert _injection(wayland, "clipboard")[0] == expected


def test_forced_ydotool_without_its_daemon_fails(machine):
    machine("ydotool", "wtype", desktop="sway")
    status, detail = _injection(True, "ydotool")
    assert status == "FAIL" and "ydotool" in detail


def test_a_finished_wayland_machine_needs_no_setup():
    plan = SetupPlan(session="wayland", setup_ydotoold=True)
    assert not needs_provisioning(plan, ydotool_ready=lambda: True)
    assert needs_provisioning(plan, ydotool_ready=lambda: False)
    assert needs_provisioning(
        SetupPlan(add_to_input_group=True), ydotool_ready=lambda: True
    )


@pytest.mark.parametrize("configured", ["clipboard", "portal"])
def test_no_desktop_session_gives_no_verdict(machine, configured):
    machine("wl-copy")
    rows = doctor._injection_readiness(False, False, configured)
    assert not [r for r in rows if r[0] == "Injection"]
