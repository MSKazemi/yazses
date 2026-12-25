"""A note-to-self must reach the scratch pad."""
import pytest

from yazses.config import Config
from yazses.recall.scratch import parse_scratch
from yazses.spokencmd.registry import build_handlers
from yazses.spokencmd.router import route


@pytest.mark.parametrize(
    "heard",
    [
        "Note to self, buy milk",
        "Note to self: buy milk",
        "Note to self. buy milk",
        "note to self buy milk",
    ],
)
def test_punctuated_trigger_is_a_note(heard):
    assert parse_scratch(heard) == "buy milk"


def test_a_leading_dot_in_the_note_survives():
    assert parse_scratch("jot down .env is missing") == ".env is missing"


@pytest.mark.parametrize("heard", ["note to selfish people", "note to self-care more"])
def test_longer_words_are_not_the_trigger(heard):
    assert parse_scratch(heard) is None


def _route(heard, scratch):
    config = Config()
    config.voicetimer.enabled = True
    config.recall.scratch = scratch
    return route(heard, build_handlers(config))


def test_a_note_with_a_duration_is_not_a_timer():
    heard = "Remind me that the build takes 20 minutes."
    assert _route(heard, scratch=True) is None
    assert _route(heard, scratch=False).action == ("timer_set", 1200)


def test_a_timer_still_works_with_notes_on():
    assert _route("remind me in 5 minutes", scratch=True).action == ("timer_set", 300)
