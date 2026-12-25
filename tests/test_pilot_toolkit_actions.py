"""Voice Pilot against the actions GTK 4 and Qt really expose (ADR-v2-007, ADR-021).

Node profiles follow upstream source: a Qt radio button offers "Toggle" and "SetFocus",
a Qt menu button "ShowMenu" (6.8) or "Show Menu" (later) and "SetFocus", a GTK 4 check
box nothing but focus, and GTK 4 refuses every GrabFocus.
"""

from __future__ import annotations

import pytest

from yazses.grounding.contracts import SemanticCandidate, SemanticSourceKind
from yazses.pilot.plan import (
    ACT,
    ALREADY,
    CONFIRM,
    NO_MATCH,
    Element,
    decide,
    held_target,
    redecide_held,
    resolve_action_name,
)
from yazses.pilot.service import PilotService


def radio(checked: bool | None, label: str = "Large") -> Element:
    return Element(label=label, role="radio button", actions=("toggle", "setfocus", "focus"),
                   checked=checked)


def menu_button(show: str = "showmenu", role: str = "push button menu") -> Element:
    return Element(label="Options", role=role, actions=(show, "setfocus", "focus"))


class Reader:
    def __init__(self, *elements: Element, ok: bool = True) -> None:
        self.elements = elements
        self.ok = ok
        self.performed: list[str] = []

    def read(self):
        return tuple(
            SemanticCandidate(source=SemanticSourceKind.ACCESSIBILITY, entity_id=f"n{i}",
                              role=e.role, captured_at_s=0.0, confidence=1.0, label=e.label,
                              actions=e.actions, checked=e.checked)
            for i, e in enumerate(self.elements))

    def perform(self, entity_id: str, action: str) -> bool:
        self.performed.append(action)
        return self.ok


@pytest.mark.parametrize("verb", ["click", "press"])
def test_click_selects_an_unselected_qt_radio(verb):
    reader = Reader(radio(False))
    out = PilotService(reader).command(f"{verb} large")
    assert out.message == "Selected 'Large'."
    assert reader.performed == ["toggle"]


def test_click_never_toggles_a_selected_radio():
    reader = Reader(radio(True))
    out = PilotService(reader).command("click large")
    assert out.message == "'Large' is already selected; nothing was changed."
    assert reader.performed == []


def test_an_unread_radio_is_held_and_rechecked_at_confirm():
    decision = decide("click large", [radio(None)])
    assert (decision.verdict, decision.reason) == (CONFIRM, "state_unknown")
    held = held_target(decision, [radio(None)])
    assert held is not None
    assert redecide_held(held, [radio(True)]).verdict == ALREADY
    assert redecide_held(held, [radio(False)]).verdict == ACT


def test_a_destructive_radio_is_still_held():
    decision = decide("click delete everything", [radio(False, "Delete everything")])
    assert (decision.verdict, decision.reason) == (CONFIRM, "destructive")


@pytest.mark.parametrize("show", ["showmenu", "show menu"])
@pytest.mark.parametrize("role", ["push button menu", "button menu"])
def test_click_opens_a_qt_menu_button(show, role):
    decision = decide("click options", [menu_button(show, role)])
    assert (decision.verdict, decision.action_name) == (ACT, show)


@pytest.mark.parametrize("role", ["push button", "text", "list item", ""])
def test_a_context_menu_is_never_opened_by_click(role):
    assert resolve_action_name("activate", ("showmenu", "focus"), role) is None


def test_toggle_is_not_a_click_outside_radios():
    assert resolve_action_name("activate", ("toggle",), "check box") is None


@pytest.mark.parametrize("verb", ["check", "uncheck", "toggle"])
def test_a_gtk4_check_box_is_reported_as_unactionable(verb):
    box = Element(label="Remember me", role="check box", actions=("focus",), checked=False)
    decision = decide(f"{verb} remember me", [box])
    assert (decision.verdict, decision.reason) == (NO_MATCH, "no_action")
    reader = Reader(box)
    out = PilotService(reader).command(f"{verb} remember me")
    assert "is on screen, but it offers no action" in out.message
    assert "GTK 4" in out.message
    assert reader.performed == []


def test_a_refused_focus_says_why():
    reader = Reader(Element(label="Name", role="entry", actions=("focus",)), ok=False)
    out = PilotService(reader).command("focus name")
    assert out.verdict == "failed"
    assert "GTK 4" in out.message
    assert "did not respond" not in out.message
