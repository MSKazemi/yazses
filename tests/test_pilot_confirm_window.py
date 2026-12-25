"""A held click is never carried out in a different window from the one it was held in."""

import pytest

from yazses.grounding.contracts import SemanticCandidate, SemanticSourceKind
from yazses.pilot.service import PilotService


class Reader:
    def __init__(self):
        self.window = "w1"
        self.performed = []

    def read(self):
        return (SemanticCandidate(
            source=SemanticSourceKind.ACCESSIBILITY, entity_id="n0", role="push button",
            captured_at_s=0.0, confidence=1.0, label="Delete", actions=("click",)),)

    def window_key(self):
        return self.window

    def perform(self, entity_id, action):
        self.performed.append((entity_id, action))
        return True


@pytest.mark.parametrize("window, verdict", [("w1", "confirmed"), ("w2", "refused"),
                                             ("", "refused")])
def test_confirm_checks_the_window(window, verdict):
    reader = Reader()
    pilot = PilotService(reader, confirm_words=["confirm"], cancel_words=["cancel"])
    assert pilot.command("click delete").verdict == "confirm"
    reader.window = window
    assert pilot.answer("confirm").verdict == verdict
    assert bool(reader.performed) is (verdict == "confirmed")


def test_atspi_window_key_follows_the_active_window_not_its_title():
    from tests.test_atspi_accessibility import ACTIVE, SHOWING, Node, _backend, _desktop, _module

    first = Node("Draft", role="frame", states=(SHOWING, ACTIVE))
    second = Node("Draft", role="frame", states=(SHOWING,))
    backend = _backend(_module(_desktop(Node("app", kids=[first, second]))))
    backend.snapshot()
    key = backend.window_key()
    first.name = "Draft *"
    backend.snapshot()
    assert key and backend.window_key() == key
    first._states, second._states = (SHOWING,), (SHOWING, ACTIVE)
    backend.snapshot()
    assert backend.window_key() not in ("", key)
