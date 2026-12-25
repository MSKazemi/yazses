"""A Tier 2 guess must not execute, repeat or spell what the user did not say."""
from __future__ import annotations

import inspect

import pytest

from yazses.commands import slm_router
from yazses.commands.slm_schema import InvalidRouterOutput, validate


def _answer(action: str, intent: str, args: dict) -> dict:
    return {"intent": intent, "action": action, "args": args, "confidence": 0.99}


@pytest.mark.parametrize(
    "cmd,transcript",
    [
        ("rm", "set the alarm for later"),
        ("rm build/*", "rm build"),
        ("echo hi > notes", "echo hi notes"),
        ("ls; reboot", "ls then reboot"),
        ("rm ~", "please rm that"),
        ("rm .", "please rm that"),
    ],
)
def test_a_guessed_command_cannot_be_spelled_by_the_model(cmd: str, transcript: str) -> None:
    with pytest.raises(InvalidRouterOutput):
        validate(_answer("run_command", "terminal", {"cmd": cmd}), transcript)


@pytest.mark.parametrize(
    "cmd,transcript",
    [
        ("git status", "could you do git status"),
        ("cat a.txt | wc", "do cat a.txt | wc"),
        ("git status", "运行git status命令"),
    ],
)
def test_a_spoken_command_survives(cmd: str, transcript: str) -> None:
    got = validate(_answer("run_command", "terminal", {"cmd": cmd}), transcript)
    assert got.args == {"cmd": cmd}


def test_an_invented_repeat_count_is_refused() -> None:
    with pytest.raises(InvalidRouterOutput):
        validate(_answer("delete_lines", "edit", {"n": 99}), "get rid of those lines")


@pytest.mark.parametrize(
    "n,transcript",
    [(1, "drop that line"), (3, "drop three lines"), (21, "drop twenty one lines"),
     (12, "drop 12 lines"), (3, "删掉3行"), (12, "删掉十二行")],
)
def test_a_spoken_repeat_count_is_kept(n: int, transcript: str) -> None:
    got = validate(_answer("delete_lines", "edit", {"n": n}), transcript)
    assert got.args == {"n": str(n)}


def test_a_name_inside_unspaced_text_is_kept() -> None:
    got = validate(
        _answer("go_to_function", "navigate", {"name": "parse_config"}),
        "跳到函数parse_config那里",
    )
    assert got.args == {"name": "parse_config"}


def test_learned_examples_are_capped_keeping_the_newest() -> None:
    lines = [f"example {i} " + "x" * 90 for i in range(100)]
    kept = slm_router._newest_that_fit(lines)
    assert kept == lines[-len(kept):]
    assert 0 < sum(len(line) + 1 for line in kept) <= slm_router._MAX_EXAMPLE_CHARS


def test_the_router_marks_its_answers_as_guesses() -> None:
    router = slm_router.SLMRouter("")
    got = router._parse_response(
        '{"intent": "terminal", "action": "run_last", "args": {}, "confidence": 0.99}',
        "I said that would run again",
    )
    assert got is not None and got.guessed


def test_the_daemon_types_a_guessed_terminal_command_outside_command_mode() -> None:
    from yazses.core.daemon import Daemon

    source = inspect.getsource(Daemon._on_hold_end)
    gate = source.index("intent.guessed and intent.intent == IntentType.TERMINAL")
    assert "intent = None" in source[gate:gate + 900]
