"""Answering a held command or number, and what the gate must not hold."""

from __future__ import annotations

import inspect

import pytest

from yazses.cmdsafety.classify import assess_command
from yazses.core.daemon import Daemon


@pytest.mark.parametrize(
    "command",
    [
        "reboot",
        "Reboot.",
        "reboot now",
        "sudo reboot",
        "sudo shutdown -h now",
        "shutdown /s /t 0",
        "shutdown +5",
        "systemctl poweroff",
        "make build && halt",
        "init 0",
    ],
)
def test_a_power_command_is_held(command: str) -> None:
    assert assess_command(command).level == "dangerous", command


@pytest.mark.parametrize(
    "text",
    [
        "we need to reboot the router",
        "Reboot the router and try again.",
        "the shutdown was planned",
        "let us halt the discussion here",
        "Shutdown is scheduled for Friday.",
    ],
)
def test_prose_about_power_is_not_held(text: str) -> None:
    assert assess_command(text).level == "safe", text


def test_a_released_number_is_not_check_digited_again() -> None:
    source = inspect.getsource(Daemon._on_hold_end)
    assert "checkdigit.enabled and not released" in source
    assert "reask.enabled and not released" in source


def test_a_cancel_is_claimed_before_the_revise_branch() -> None:
    source = inspect.getsource(Daemon._on_hold_end)
    claimed = source.index('answer == "cancel"')
    # The timeline branch backspaces too, so the claim comes before both.
    assert claimed < source.index("t_cmd = parse_timeline_command(text)")
    assert claimed < source.index(
        "if is_dictation and self._config.revise.enabled and parse_revise(text):"
    )


def test_a_check_digit_hold_is_answered_with_the_command_gate_off(mocker) -> None:
    from dataclasses import replace

    from yazses.config import CheckdigitConfig, Config
    from yazses.platform import get_platform

    cfg = replace(Config(), checkdigit=CheckdigitConfig(enabled=True))
    d = Daemon(config=cfg, platform=get_platform())
    d._notify_cmdsafety = mocker.MagicMock()
    d._cmdsafety.hold("4539148803436468")
    assert d._cmdsafety_gate("confirm", {}) == "4539148803436468"
    # Gate off: it answers holds and never starts one of its own.
    assert d._cmdsafety_gate("rm -rf build", {}) == "rm -rf build"
    assert d._cmdsafety.pending is None
