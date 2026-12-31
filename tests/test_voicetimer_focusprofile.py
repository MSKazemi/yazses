"""Local Voice Timer (ADR-v2-093) + Focus-Class Auto-Profile (ADR-v2-094) — pure cores."""
from __future__ import annotations

import pytest

from yazses.focusprofile.resolve import classify_focus, resolve_profile
from yazses.voicetimer.parse import format_duration, parse_duration, parse_timer_command

# ---- voice timer -----------------------------------------------------------

def test_parse_duration():
    assert parse_duration("25 minutes") == 25 * 60
    assert parse_duration("2 hours 30 minutes") == 2 * 3600 + 30 * 60
    assert parse_duration("an hour") == 3600
    assert parse_duration("half an hour") == 1800
    assert parse_duration("nothing here") is None


def test_format_duration():
    assert format_duration(3600 + 1800) == "1 hour 30 minutes"
    assert format_duration(25 * 60) == "25 minutes"
    assert format_duration(45) == "45 seconds"
    assert format_duration(0) == "0 seconds"


def test_parse_timer_command():
    assert parse_timer_command("set a timer for 25 minutes") == ("set", 1500)
    assert parse_timer_command("remind me in an hour") == ("set", 3600)
    assert parse_timer_command("cancel the timer") == ("cancel", None)
    assert parse_timer_command("timer") is None            # no duration
    assert parse_timer_command("hello there") is None


# ---- focus-class profile ---------------------------------------------------

def test_classify_focus():
    assert classify_focus("Alacritty") == "terminal"
    assert classify_focus("nvim") == "editor"
    assert classify_focus("firefox") == "browser"
    assert classify_focus("Slack") == "chat"
    assert classify_focus("LibreOffice Writer") == "office"
    assert classify_focus("some-random-app") == "unknown"


def test_resolve_profile_defaults_and_rules():
    assert resolve_profile("bash", "kitty", None) == "shell"
    assert resolve_profile("main.py — nvim", "nvim", None) == "code"
    assert resolve_profile("", "unknownthing", None) is None
    # user rules override the class default
    rules = [("jupyter", "notebook")]
    assert resolve_profile("Untitled - Jupyter", "firefox", rules) == "notebook"


def test_features_registered_off_by_default():
    from yazses.config import Config
    from yazses.system.features import feature_status
    slugs = [f.slug for f in feature_status(Config())]
    assert "voicetimer" in slugs and "focusprofile" in slugs
    assert Config().voicetimer.enabled is False and Config().focusprofile.enabled is False


def test_parse_duration_reads_compound_numbers_and_halves():
    assert parse_duration("twenty five minutes") == 25 * 60
    assert parse_duration("twenty-five minutes") == 25 * 60
    assert parse_duration("one and a half hours") == 5400
    assert parse_duration("an hour and a half") == 5400
    assert parse_duration("ninety minutes") == 90 * 60
    assert parse_duration("1,000 seconds") == 1000
    assert parse_duration("a hundred and twenty minutes") is None


def test_parse_duration_ignores_unrelated_magnitudes_and_reads_three_quarters():
    assert parse_duration("pay five hundred dollars in 10 minutes") == 600
    assert parse_duration("three quarters of an hour") == 2700
    assert parse_duration("one thousand two hundred seconds") is None


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("set a five-minute timer", 300),
        ("timer 5min", 300),
        ("set a twenty-five-minute timer", 25 * 60),
        ("a one-and-a-half-hour timer", 5400),
        ("a three-quarter-hour break", 45 * 60),
        ("a half-hour timer", 1800),
    ],
)
def test_parse_timer_reads_hyphenated_and_joined_units(text, seconds):
    assert parse_timer_command(text) == ("set", seconds)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("Set a timer, for 5 minutes.", 300),
        ("Could you please set me a 5 minute timer?", 300),
        ("set a timer for 10 minutes, please", 600),
        ("I'd like you to set a timer for 2 hours", 7200),
        ("let's take a 5 minute break", 300),
        ("set 10 minutes on the timer", 600),
        ("remind me to pay five hundred dollars in 10 minutes", 600),
        ("in 10 minutes, remind me to stretch", 600),
        ("Timer, 5 minutes.", 300),
        ("break in 20 minutes", 1200),
        ("pomodoro timer 25 minutes", 1500),
        ("25 minute pomodoro timer please", 1500),
        ("Alright, set a timer for 5 minutes", 300),
        ("go ahead and set a timer for 5 minutes", 300),
        ("can you just set a timer for 5 minutes", 300),
        ("let me set a timer for 5 minutes", 300),
        ("let's do a 5 minute timer", 300),
        ("get me a 5 minute timer", 300),
        ("schedule a break in 30 minutes", 1800),
        ("in 5 minutes set an alarm", 300),
        ("one more 5 minute timer", 300),
    ],
)
def test_parse_timer_reads_a_command_that_opens_the_utterance(text, seconds):
    assert parse_timer_command(text) == ("set", seconds)


@pytest.mark.parametrize(
    "text",
    [
        "please cancel the timer",
        "can you stop the timer",
        "stop my 5 minute timer",
        "turn the timer off",
        "timer off",
        "the timer, cancel",
        "never mind, cancel the timer",
        "just cancel the timer",
        "I want to cancel the timer",
        "I need you to cancel the timer",
    ],
)
def test_parse_timer_reads_a_polite_or_trailing_cancel(text):
    assert parse_timer_command(text) == ("cancel", None)


@pytest.mark.parametrize(
    "text",
    [
        "change 5 minute break to 10 minute break",
        "replace timer 5 minutes with timer 10 minutes",
        "delete the 10 minute break",
        "make the 5 minute break 10 minutes",
        "change remind me in an hour to remind me in two hours",
        "change cancel the timer to stop the timer",
        "I took a 5 minute break",
        "the timer ran for 5 minutes",
        "10 minute breaks are too short",
        "a 5 minute break is enough",
        "break the 5 minute rule",
        "I forgot to cancel the timer",
        "stop using the timer",
        "take the 5 minute break out",
        "take a look at the timer for 5 minutes",
        "run the timer tests in 5 minutes",
        "I need to talk about the alarm in 5 minutes",
        "we need to fix the timer in 2 hours",
        "add a note about the break in 10 minutes",
    ],
)
def test_parse_timer_leaves_edits_and_sentences_alone(text):
    assert parse_timer_command(text) is None


@pytest.mark.parametrize("text", ["asec", "one hundred and 5min", "a five-hundred-minute timer"])
def test_parse_duration_still_refuses(text):
    assert parse_duration(text) is None


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("one and three quarter hour timer", 105 * 60),
        ("one-and-three-quarter-hours", 105 * 60),
        ("one and three quarters of an hour", 105 * 60),
        ("an hour and three quarters of an hour", 105 * 60),
        ("an hour and three quarters", 105 * 60),
        ("one and a quarter hours", 75 * 60),
        ("two and a half minutes", 150),
        ("a minute and three quarters", 105),
        ("1 and 3 quarters hours", 105 * 60),
        ("a three quarter hour", 45 * 60),
        ("one quarter hour", 15 * 60),
    ],
)
def test_parse_duration_reads_compound_fractions(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize(
    "text",
    [
        "two quarter hours",
        "one and two quarter hours",
        "an hour and a third",
        "an hour and two thirds",
        "one and a third hours",
        "1 1/2 hours",
        "1 and 3/4 hours",
    ],
)
def test_parse_duration_refuses_fractions_it_cannot_place(text):
    assert parse_duration(text) is None
