"""A key-up lost to a kernel buffer overflow (``SYN_DROPPED``) must not leave a hold open."""

from types import SimpleNamespace

import pytest

pytest.importorskip("evdev", reason="evdev is a Linux-only dependency")

from evdev import ecodes

from yazses.hotkeys import evdev_hold
from yazses.hotkeys.evdev_hold import EvdevHoldListener

_KEY = ecodes.KEY_RIGHTCTRL


def _run(mocker, still_held):
    """Press, then a SYN_DROPPED in place of whatever followed; return the calls."""
    calls: list[str] = []
    lis = EvdevHoldListener(
        200,
        on_hold_start=lambda leaked: calls.append("start"),
        on_hold_end=lambda: calls.append("end"),
        key_code=_KEY,
    )
    batch = [
        SimpleNamespace(type=ecodes.EV_KEY, code=_KEY, value=1),
        SimpleNamespace(type=ecodes.EV_SYN, code=ecodes.SYN_DROPPED, value=0),
    ]
    dev = SimpleNamespace(
        fd=7,
        path="/dev/input/event0",
        name="kbd",
        capabilities=lambda: {ecodes.EV_KEY: [_KEY]},
        active_keys=lambda: [_KEY] if still_held else [],
        read=lambda: batch,
        close=lambda: None,
    )
    mocker.patch.object(lis, "_find_keyboards", return_value=[dev])
    mocker.patch.object(lis, "_rescan")

    def select(fds, *_args):
        lis._stopping = True  # one pass of the loop
        return fds, [], []

    mocker.patch.object(evdev_hold.select, "select", side_effect=select)
    lis.run()
    return calls


def test_a_lost_release_ends_the_hold(mocker):
    assert _run(mocker, still_held=False) == ["start", "end"]


def test_a_key_still_down_keeps_the_hold(mocker):
    assert _run(mocker, still_held=True) == ["start"]
