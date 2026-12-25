"""Turning Glance-Type on says when this session can have no gaze target (#418)."""
from __future__ import annotations

import pytest

from yazses.config import Config
from yazses.gaze import target_semantics
from yazses.system.features import PRESET_SLUG, enable_caveat


def _on(monkeypatch, session: str, **kwargs) -> None:
    plan = target_semantics.plan_gaze_target(session, **kwargs)
    monkeypatch.setattr(target_semantics, "describe_gaze_target", lambda: plan)


@pytest.mark.parametrize("session", ["wayland_gnome", "wayland_kde", "wayland_other"])
def test_wayland_gets_the_reason_and_the_remedy(monkeypatch, session):
    _on(monkeypatch, session)
    advice = enable_caveat("gaze", Config()) or ""
    assert "cannot pick a window" in advice
    assert target_semantics.WAYLAND_REASON in advice
    assert "X11" in advice


def test_x11_without_xdotool_names_the_tool(monkeypatch):
    _on(monkeypatch, "x11", xdotool_available=False)
    assert "xdotool" in (enable_caveat("gaze", Config()) or "")


@pytest.mark.parametrize("session", ["x11", "headless"])
def test_quiet_where_it_works_or_cannot_be_known(monkeypatch, session):
    _on(monkeypatch, session, xdotool_available=True)
    assert enable_caveat("gaze", Config()) is None


def test_the_preset_says_it_only_while_its_gaze_role_is_on(monkeypatch):
    _on(monkeypatch, "wayland_gnome")
    cfg = Config()
    assert "preset" in (enable_caveat(PRESET_SLUG, cfg) or "")
    cfg.handsfree.gaze = False
    assert enable_caveat(PRESET_SLUG, cfg) is None
