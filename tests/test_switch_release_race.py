"""A release that arrives while a pause's end of the hold is still failing is not lost."""
from __future__ import annotations

import contextlib
import threading

from tests.test_biosignal_daemon_wiring import _armed
from yazses.handsfree.switchhold import SwitchHold


class SlowFailingEnd:
    """Blocks in its first call until told to, then raises; counts the calls."""

    def __init__(self, failures: int = 1) -> None:
        self.calls = 0
        self.failures = failures
        self.entered = threading.Event()
        self.proceed = threading.Event()
        self.on_call = lambda n: None

    def __call__(self) -> None:
        self.calls += 1
        if self.calls == 1:
            self.entered.set()
            assert self.proceed.wait(5.0)
        self.on_call(self.calls)
        if self.calls <= self.failures:
            raise RuntimeError("recorder busy")


@contextlib.contextmanager
def _in_thread(fn, end: SlowFailingEnd):
    """Run ``fn`` until it is inside ``end``; on exit let it finish and collect what it raised."""
    raised: list[BaseException] = []

    def run() -> None:
        try:
            fn()
        except RuntimeError as exc:
            raised.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    assert end.entered.wait(5.0)
    try:
        yield raised
    finally:
        end.proceed.set()
        thread.join(5.0)
        assert not thread.is_alive()


def _held(end: SlowFailingEnd) -> SwitchHold:
    hold = SwitchHold(paused=lambda: False)
    hold.start(lambda: None, end)
    return hold


def test_a_release_during_a_failing_end_retries_it():
    end = SlowFailingEnd()
    hold = _held(end)
    with _in_thread(hold.release, end) as raised:  # the pause
        assert hold.release() is False  # the muscle relaxes
    assert end.calls == 2 and raised == []
    assert hold.release() is False and end.calls == 2


def test_without_a_release_the_failed_hold_is_only_kept():
    end = SlowFailingEnd()
    hold = _held(end)
    with _in_thread(hold.release, end) as raised:
        pass
    assert end.calls == 1 and len(raised) == 1
    assert hold.release() is True and end.calls == 2


def test_a_retry_that_fails_too_keeps_the_hold():
    end = SlowFailingEnd(failures=2)
    hold = _held(end)
    with _in_thread(hold.release, end) as raised:
        hold.release()
    assert end.calls == 2 and len(raised) == 1
    assert hold.release() is True and end.calls == 3


def test_an_old_release_is_not_retried_over_a_newer_hold():
    end = SlowFailingEnd()
    hold = _held(end)
    newer: list[str] = []
    with _in_thread(hold.release, end) as raised:
        hold.release()
        started = hold.start(lambda: None, lambda: newer.append("ended"))
        assert started
    assert end.calls == 1 and len(raised) == 1 and newer == []
    assert hold.release() is True and newer == ["ended"]


def test_no_hold_opens_while_the_retry_runs():
    end = SlowFailingEnd()
    hold = _held(end)
    started: list[bool] = []
    end.on_call = lambda n: n == 2 and started.append(hold.start(lambda: None, lambda: None))
    with _in_thread(hold.release, end):
        hold.release()
    assert started == [False]
    assert hold.start(lambda: None, lambda: None) is True


def test_a_release_after_a_pause_during_a_slow_start_is_not_lost():
    calls: list[int] = []

    def end() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("recorder busy")

    hold = SwitchHold(paused=lambda: False)

    def begin() -> None:
        hold.release()  # the pause
        hold.release()  # the muscle relaxes

    hold.start(begin, end)
    assert len(calls) == 2 and hold.release() is False


def _squeezing(tmp_path, end: SlowFailingEnd):
    d, _, safety, _, turns = _armed(tmp_path)
    d._biosignal_mode_start("full_text")

    def on_end() -> None:
        end()
        turns.calls.append("end")

    d._on_hold_end = on_end
    safety.pause("paused by the user")
    return d, safety, turns


def test_a_squeeze_let_go_during_a_failing_pause_end_is_retried(tmp_path):
    end = SlowFailingEnd()
    d, _, turns = _squeezing(tmp_path, end)
    with _in_thread(d._biosignal_check_gate, end) as raised:
        d._biosignal_mode_end()
    assert turns.calls == ["dictate", "end"] and end.calls == 2 and raised == []
    d._biosignal_mode_end()
    assert end.calls == 2


def test_an_old_squeeze_release_is_not_retried_over_a_newer_turn(tmp_path):
    end = SlowFailingEnd()
    d, safety, turns = _squeezing(tmp_path, end)
    with _in_thread(d._biosignal_check_gate, end) as raised:
        d._biosignal_mode_end()
        assert safety.resume().ok
        d._biosignal_mode_start("full_text")
    assert turns.calls == ["dictate", "dictate"] and end.calls == 1 and len(raised) == 1
    assert d._biosignal_mode == "full_text"


def test_no_turn_opens_while_the_biosignal_retry_runs(tmp_path):
    end = SlowFailingEnd()
    d, safety, turns = _squeezing(tmp_path, end)

    def squeeze_again(n: int) -> None:
        if n == 2:
            assert safety.resume().ok
            d._biosignal_mode_start("full_text")

    end.on_call = squeeze_again
    with _in_thread(d._biosignal_check_gate, end):
        d._biosignal_mode_end()
    assert turns.calls == ["dictate", "end"] and d._biosignal_latched is True


def test_a_squeeze_let_go_while_a_deferred_pause_end_fails_is_retried(tmp_path):
    d, _, safety, _, turns = _armed(tmp_path)
    end = SlowFailingEnd()

    def start(_leaked: int) -> None:
        safety.pause("paused by the user")
        d._biosignal_check_gate()  # deferred: the start has not returned

    def on_end() -> None:
        end()
        turns.calls.append("end")

    d._on_hold_start, d._on_hold_end = start, on_end
    with _in_thread(lambda: d._biosignal_mode_start("full_text"), end) as raised:
        d._biosignal_mode_end()
    assert turns.calls == ["end"] and end.calls == 2 and raised == []


