"""A held hold-to-talk modifier must not be pressed back by xdotool (fake runner, no X11).

``xdotool --clearmodifiers`` presses the modifiers it found down again when it finishes,
even if the user let go meanwhile. Releasing them first leaves it nothing to restore.
"""
import subprocess

import pytest

from yazses.inject.clipboard import ClipboardInjector
from yazses.inject.xdotool import XdotoolInjector

# Shift, Ctrl, Alt, Super: left and right, as X keycodes.
_RELEASE = [
    "xdotool", "keyup", "--delay", "0",
    "50", "62", "37", "105", "64", "108", "133", "134",
]


@pytest.fixture
def calls(monkeypatch):
    seen: list[list[str]] = []

    def run(argv, *_a, **_k):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("yazses.inject.clipboard.time.sleep", lambda _s: None)
    return seen


@pytest.mark.parametrize(
    "send",
    [
        lambda: XdotoolInjector().inject("one\ntwo"),
        lambda: XdotoolInjector().inject_backspaces(3),
        lambda: XdotoolInjector().inject_key_sequence(["shift+Left"] * 3),
        lambda: ClipboardInjector().inject("hello"),
        lambda: ClipboardInjector().inject_backspaces(3),
        lambda: ClipboardInjector().inject_key_sequence(["Return"]),
    ],
)
def test_modifiers_are_released_right_before_every_xdotool_send(calls, send):
    send()
    sends = [i for i, c in enumerate(calls) if c[:2] in (["xdotool", "type"], ["xdotool", "key"])]
    assert sends
    for i in sends:
        assert calls[i - 1] == _RELEASE


def test_a_failing_release_does_not_stop_the_typing(monkeypatch):
    seen: list[str] = []

    def run(argv, *_a, **_k):
        seen.append(argv[1])
        if argv[1] == "keyup":
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)
    XdotoolInjector().inject("hello")
    assert seen == ["keyup", "type"]


def test_a_key_the_x11_grab_listens_on_is_not_released(calls, monkeypatch):
    """XGrabKey sees a synthetic key-up as the user letting go, which ends the recording."""
    monkeypatch.setattr("yazses.inject.xdotool.grabbed_keycodes", {108})
    XdotoolInjector().inject("hello")
    assert calls[0] == [code for code in _RELEASE if code != "108"]
