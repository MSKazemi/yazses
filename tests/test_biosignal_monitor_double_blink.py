"""`yazses biosignal monitor` prints a double-blink rate, not only the all-events total.

The ``Measured:`` line counts every activation, single blinks included, so the double-blink
false-trigger rate has to come from the ``double_blink`` kind. ``kind_rate_line`` is the pure
formatter; ``double_blink_rate_line`` reads one ledger and prints the line monitor shows.
No source, no device: the ledger runs on a fake clock.
"""
from __future__ import annotations

from yazses.biosignal.cli_impl import double_blink_rate_line
from yazses.biosignal.fprate import ActivationLedger, kind_rate_line
from yazses.biosignal.types import BioEvent, EventKind

LABEL = "Double-blink rate"


class FakeClock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


# --------------------------------------------------------------------------- the formatter


def test_rate_line_gives_count_span_and_rate_per_active_hour() -> None:
    # 3 double blinks in 42 min of active time = 4.29 per hour, shown to one decimal.
    assert kind_rate_line(LABEL, 3, 42 * 60.0) == f"{LABEL}: 3 in 42 min, 4.3/h"


def test_rate_line_with_zero_events_and_time_prints_zero_rate() -> None:
    assert kind_rate_line(LABEL, 0, 42 * 60.0) == f"{LABEL}: 0 in 42 min, 0/h"


def test_rate_line_with_zero_events_and_zero_time_says_no_time_recorded() -> None:
    assert kind_rate_line(LABEL, 0, 0.0) == f"{LABEL}: no active session time recorded yet"


def test_rate_line_with_events_but_zero_time_does_not_print_a_rate() -> None:
    line = kind_rate_line(LABEL, 2, 0.0)
    assert line == f"{LABEL}: 2 counted, no active session time recorded"
    assert "/h" not in line


# --------------------------------------------------------------------------- the ledger


def _ledger() -> tuple[FakeClock, ActivationLedger]:
    clock = FakeClock()
    return clock, ActivationLedger(clock)


def test_ledger_line_counts_only_double_blinks_not_single_blinks() -> None:
    clock, ledger = _ledger()
    ledger.start()
    for _ in range(5):
        ledger.record(BioEvent(kind=EventKind.BLINK, t=0.0))
    for _ in range(2):
        ledger.record(BioEvent(kind=EventKind.DOUBLE_BLINK, t=0.0))
    clock.advance(60.0)
    assert double_blink_rate_line(ledger) == f"{LABEL}: 2 in 60 s, 120/h"


def test_ledger_line_with_zero_double_blinks_over_time() -> None:
    clock, ledger = _ledger()
    ledger.start()
    ledger.record(BioEvent(kind=EventKind.BLINK, t=0.0))
    clock.advance(120.0)
    assert double_blink_rate_line(ledger) == f"{LABEL}: 0 in 2 min, 0/h"


def test_ledger_line_with_zero_events_and_zero_time() -> None:
    _clock, ledger = _ledger()
    assert double_blink_rate_line(ledger) == f"{LABEL}: no active session time recorded yet"


def test_ledger_line_with_double_blinks_and_no_time_has_no_rate() -> None:
    _clock, ledger = _ledger()
    ledger.record(BioEvent(kind=EventKind.DOUBLE_BLINK, t=0.0))
    line = double_blink_rate_line(ledger)
    assert line == f"{LABEL}: 1 counted, no active session time recorded"
    assert "/h" not in line
