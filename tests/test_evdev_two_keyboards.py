"""The hotkey held on two keyboards is one hold, and a raising callback is survived."""

from types import SimpleNamespace

import pytest

pytest.importorskip("evdev", reason="evdev is a Linux-only dependency")

from evdev import ecodes

from yazses.hotkeys import evdev_hold
from yazses.hotkeys.evdev_hold import EvdevHoldListener

_KEY = ecodes.KEY_RIGHTCTRL


def _device(fd):
    return SimpleNamespace(
        fd=fd,
        path=f"/dev/input/event{fd}",
        name=f"kbd{fd}",
        capabilities=lambda: {ecodes.EV_KEY: [_KEY]},
        active_keys=lambda: [_KEY],
        close=lambda: None,
    )


def _listener(calls, **kwargs):
    lis = EvdevHoldListener(
        200,
        on_hold_start=lambda leaked: calls.append("start"),
        on_hold_end=lambda: calls.append("end"),
        key_code=_KEY,
        **kwargs,
    )
    for fd in (7, 8):
        lis._add(_device(fd))
    return lis


@pytest.mark.parametrize("first_up, last_up", [(7, 8), (8, 7)])
def test_the_hold_ends_when_the_last_keyboard_lets_go(first_up, last_up):
    calls: list[str] = []
    lis = _listener(calls)
    lis._handle_key(7, 1, 0.0)
    lis._handle_key(8, 1, 0.1)
    lis._handle_key(first_up, 0, 0.2)
    assert calls == ["start"]
    lis._handle_key(last_up, 0, 0.3)
    assert calls == ["start", "end"]


def test_a_tap_on_one_keyboard_does_not_cancel_a_pending_space_hold():
    calls: list[str] = []
    lis = _listener(calls, produces_char=True)
    lis._handle_key(7, 1, 0.0)
    lis._handle_key(8, 1, 0.05)
    lis._handle_key(8, 0, 0.1)
    lis._handle_key(7, 2, 0.5)
    assert calls == ["start"]


def test_removing_one_of_two_holding_keyboards_keeps_the_hold():
    calls: list[str] = []
    lis = _listener(calls)
    lis._handle_key(7, 1, 0.0)
    lis._handle_key(8, 1, 0.1)
    lis._drop(7)
    assert calls == ["start"]
    lis._drop(8)
    assert calls == ["start", "end"]


def test_a_lost_release_waits_for_the_other_keyboard():
    calls: list[str] = []
    lis = _listener(calls)
    lis._handle_key(7, 1, 0.0)
    lis._handle_key(8, 1, 0.1)
    lis._keyboards[7].active_keys = lambda: []
    lis._resync(7, lis._keyboards[7])
    assert calls == ["start"]
    lis._handle_key(8, 0, 0.2)
    assert calls == ["start", "end"]


def test_a_release_from_another_device_ends_a_grabbed_keyboards_hold():
    calls: list[str] = []
    lis = _listener(calls)
    lis._handle_key(7, 1, 0.0)
    lis._keyboards[7].active_keys = lambda: []  # released, but the event went elsewhere
    lis._handle_key(8, 0, 0.2)
    assert calls == ["start", "end"]


def test_a_readable_device_with_nothing_left_to_read_is_kept(mocker):
    lis = _listener([])
    devices = list(lis._keyboards.values())
    lis._keyboards.clear()

    def nothing():
        raise BlockingIOError

    for dev in devices:
        dev.read = nothing
    mocker.patch.object(lis, "_find_keyboards", return_value=devices)
    mocker.patch.object(lis, "_rescan")

    passes: list[int] = []

    def select(fds, *_args):
        passes.append(1)
        lis._stopping = len(passes) == 2
        return (fds[:1] if len(passes) == 1 else []), [], []

    mocker.patch.object(evdev_hold.select, "select", side_effect=select)
    drop = mocker.patch.object(lis, "_drop")
    lis.run()
    drop.assert_not_called()


def test_a_raising_callback_is_logged_and_the_next_hold_still_works(caplog):
    calls: list[str] = []

    def boom(*_args):
        calls.append("boom")
        raise RuntimeError("boom")

    lis = EvdevHoldListener(200, on_hold_start=boom, on_hold_end=boom, key_code=_KEY)
    for _ in range(2):
        lis._handle_key(7, 1, 0.0)
        lis._handle_key(7, 0, 0.1)
    assert calls == ["boom"] * 4
    assert "Hotkey callback raised" in caplog.text


def test_the_loop_tells_the_devices_apart(mocker):
    calls: list[str] = []
    lis = _listener(calls)
    devices = list(lis._keyboards.values())
    lis._keyboards.clear()

    def key(value):
        return SimpleNamespace(type=ecodes.EV_KEY, code=_KEY, value=value)

    batches = {7: [[key(1)], [key(0)]], 8: [[key(1)], []]}
    for dev in devices:
        dev.read = lambda fd=dev.fd: batches[fd].pop(0)
    mocker.patch.object(lis, "_find_keyboards", return_value=devices)
    mocker.patch.object(lis, "_rescan")

    def select(fds, *_args):
        lis._stopping = len(batches[7]) == 1  # second pass is the last
        return fds, [], []

    mocker.patch.object(evdev_hold.select, "select", side_effect=select)
    lis.run()
    assert calls == ["start"]
