"""Local ThinkGear health diagnostics, and what a shareable result may hold (#831).

``check-source`` says what a run saw of the protocol, ``monitor`` says which gate holds
events, ``doctor`` says it opens nothing, and a field-test result holds counts and
durations only (TG-17). Everything runs on hand-framed fake serial bytes
(``tests/thinkgear_gate_trace.py``) and generated signals: no device, recording or network.
"""

from __future__ import annotations

import dataclasses
import json
import os
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from tests.thinkgear_gate_trace import (
    FakeClock,
    Trace,
    TraceSerial,
    bad_checksum_raw,
    blink_counts,
    build_trace,
    quality,
    trace_source,
)
from yazses.biosignal import cli_impl, fieldtest, source_gates
from yazses.biosignal.calibration import CalibrationProfile, default_profile_path, save_profile
from yazses.biosignal.cli_impl import (
    OK,
    calibration_spec,
    run_check_source,
    run_doctor,
    run_field_test,
    run_field_test_pool,
    run_monitor,
)
from yazses.biosignal.integrity import IntegrityGuard
from yazses.biosignal.sources import SyntheticSource
from yazses.biosignal.thinkgear import ThinkGearSource
from yazses.biosignal.thinkgear_health import (
    HealthReason,
    PacketReport,
    ProtocolHealth,
    ThinkGearHealth,
)
from yazses.biosignal.types import ChannelInfo, EventKind, SampleBlock, SignalKind
from yazses.config import BiosignalConfig, Config

#: A port name that must never reach a health summary or a shareable result.
PORT = "/dev/rfcomm-private7"
SPEC = f"thinkgear:{PORT}"


def _cfg(source: str = SPEC, **over: Any) -> Config:
    cfg = Config()
    over.setdefault("double_blink", True)
    cfg.biosignal = dataclasses.replace(BiosignalConfig(), enabled=True, source=source, **over)
    return cfg


def _port_source(trace: Any) -> ThinkGearSource:
    clock = FakeClock()
    return ThinkGearSource(PORT, serial_factory=lambda: TraceSerial(trace, clock), clock=clock)


def _contact_trace(duration: float = 8.0) -> Any:
    """Good contact, except one "no skin contact" report at 3 s."""
    return build_trace(blink_counts((), duration),
                       contact=lambda second: 200 if second == 3 else 0)


def _gone() -> ThinkGearSource:
    def refuse() -> Any:
        raise OSError("no such port")

    return ThinkGearSource(PORT, serial_factory=refuse)


# ---------------------------------------------------------------- the tally (pure)


def _health(machine: ThinkGearHealth) -> ProtocolHealth:
    return ProtocolHealth(machine.tally)


def test_every_reason_has_a_category_and_only_trusted_has_none() -> None:
    for reason in HealthReason:
        assert bool(reason.category()) is (reason is not HealthReason.TRUSTED), reason
    assert HealthReason.UNKNOWN_CONTACT.category() == "contact unknown"
    assert HealthReason.CONTACT_STALE.category() == "contact stale"
    assert HealthReason.NO_CONTACT.category() == "contact contaminated"
    assert HealthReason.CORRUPT_PACKET.category() == "corrupt framing"
    assert HealthReason.TRANSPORT_STALLED.category() == "stream integrity failure"


def test_tally_counts_reports_in_three_bins_and_holds_the_read() -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(
        1.0, [PacketReport(0, 0), PacketReport(0, 26), PacketReport(0, 200)], 0, 0)
    t = machine.tally
    assert (t.zero_reports, t.contaminated_reports, t.no_contact_reports) == (1, 1, 1)
    assert (t.reads, t.trusted_reads) == (1, 0)
    assert t.held_reads == {"no_contact": 1} and t.trust_breaks == {"no_contact": 1}
    assert _health(machine).result == "never_trusted"


def test_a_stream_without_contact_reports_is_unqualified() -> None:
    machine = ThinkGearHealth()
    for i in range(5):
        machine.observe_batch(float(i), [PacketReport(512, None)], 0, 0)
    health = _health(machine)
    assert health.result == "no_contact_report"
    assert health.tally.longest_report_gap_s == pytest.approx(4.0)
    text = "\n".join(health.lines())
    assert "none seen" in text and "UNQUALIFIED" in text


def test_trusted_reads_are_counted_and_the_result_stays_protocol_only() -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(0.0, [PacketReport(0, 0), PacketReport(512, None)], 0, 0)
    machine.observe_batch(1.0, [PacketReport(0, 0), PacketReport(512, None)], 0, 0)
    assert machine.observe_batch(2.0, [PacketReport(512, 0)], 0, 0).trusted
    health = _health(machine)
    assert health.result == "trusted_reads_seen"
    assert (health.tally.reads, health.tally.trusted_reads) == (3, 1)
    text = "\n".join(health.lines())
    assert "latest verdict: trusted" in text and "covers the protocol only" in text
    assert "not evidence of a usable waveform" in text


def test_a_report_going_stale_on_an_idle_read_is_recorded() -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(0.0, [PacketReport(1, 0)], 0, 0)
    machine.observe_idle(4.0)
    assert machine.tally.trust_breaks == {"contact_stale": 1}
    assert machine.tally.last_reason == "contact_stale" and not machine.tally.last_trusted
    assert machine.tally.longest_report_gap_s == pytest.approx(4.0)
    assert machine.tally.reads == 1                      # an empty read is not a read


def test_a_clock_that_goes_back_or_is_not_finite_adds_no_gap() -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(10.0, [PacketReport(1, 0)], 0, 0)
    machine.observe_batch(2.0, [PacketReport(1, 0)], 0, 0)
    machine.observe_idle(float("nan"))
    assert machine.tally.longest_report_gap_s == 0.0


def test_rejected_packets_make_the_lost_sample_count_unknown() -> None:
    machine = ThinkGearHealth()
    assert ProtocolHealth(machine.tally).as_dict()["lost_samples"] == "none detected"
    machine.observe_batch(0.0, [], 2, 5)
    health = ProtocolHealth(machine.tally, bad_checksum=2)
    out = health.as_dict()
    assert (out["rejected_packets"], out["skipped_bytes"]) == (2, 5)
    assert out["lost_samples"] == "unknown"
    assert "lost samples: unknown" in "\n".join(health.lines())


def test_stop_keeps_the_tally_and_a_new_session_clears_it() -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(0.0, [PacketReport(1, 0)], 0, 0)
    machine.invalidate()
    assert machine.tally.reads == 1
    machine.reset()
    assert machine.tally.reads == 0
    assert ProtocolHealth(machine.tally).result == "not_observed"


def test_the_summary_has_a_fixed_schema_of_counts_and_codes() -> None:
    out = ProtocolHealth(ThinkGearHealth().tally).as_dict()
    assert set(out) == {
        "reads", "trusted_reads", "raw_samples", "zero_reports", "contaminated_reports",
        "no_contact_reports", "rejected_packets", "skipped_bytes", "longest_report_gap_s",
        "held_reads", "trust_breaks", "last_trusted", "last_reason", "transport_lost",
        "packets_ok", "bad_checksum", "bad_length", "malformed", "lost_samples",
        "rate_t0_note", "result",
    }
    # The same caveat the text output ends with: fixed words, nothing from the run.
    assert "not a measurement of throughput" in out["rate_t0_note"]
    assert "rate_arrival" in out["rate_t0_note"]


# ------------------------------------------------- which reason a clean read is held for


@pytest.mark.parametrize(("rejected", "skipped", "now"), [
    (1, 0, 0.0),              # a rejected packet
    (0, 7, 0.0),              # skipped framing bytes
    (0, 0, float("nan")),     # an unusable clock
])
def test_a_clean_read_with_no_contact_report_ever_says_contact_is_unknown(
        rejected: int, skipped: int, now: float) -> None:
    machine = ThinkGearHealth()
    early = machine.observe_batch(now, [PacketReport(10, None)], rejected, skipped)
    later = machine.observe_batch(1.0, [PacketReport(10, None)], 0, 0)
    assert early.reason is not HealthReason.UNKNOWN_CONTACT
    assert later.reason is HealthReason.UNKNOWN_CONTACT
    # Only the reason moves: still the same fault epoch, still held.
    assert (later.state, later.trusted, later.epoch) == (early.state, False, early.epoch)
    assert machine.tally.last_reason == "unknown_contact"
    assert machine.tally.trust_breaks == {early.reason.value: 1}


@pytest.mark.parametrize(("early", "expected"), [
    (([PacketReport(0, 200)], 0), HealthReason.NO_CONTACT),
    (([PacketReport(0, 26)], 0), HealthReason.CONTACT_CONTAMINATED),
    (([PacketReport(0, 0)], 1), HealthReason.CORRUPT_PACKET),       # a report was seen
])
def test_once_a_contact_report_was_seen_the_fault_keeps_its_reason(
        early: tuple[list[PacketReport], int], expected: HealthReason) -> None:
    machine = ThinkGearHealth()
    machine.observe_batch(0.0, early[0], early[1], 0)
    later = machine.observe_batch(0.1, [PacketReport(10, None)], 0, 0)
    assert later.reason is expected and not later.trusted


# ------------------------------------------------------------ a port lost mid-run


def test_a_normal_stop_is_not_a_lost_transport_and_a_failed_read_is() -> None:
    clock = FakeClock()
    trace = build_trace(blink_counts((), 3.0))
    fake = TraceSerial(trace, clock)
    src = ThinkGearSource(PORT, serial_factory=lambda: fake, clock=clock)
    src.start()
    for _ in range(25):
        src.read()
    src.stop()
    stopped = src.protocol_health()
    assert stopped.result == "trusted_reads_seen"
    assert stopped.as_dict()["transport_lost"] is False
    src.start()
    fake.fail_read = True
    src.read()
    lost = src.protocol_health()                       # lost before the first byte
    assert lost.result == "transport_lost" and lost.tally.reads == 0
    assert "TRANSPORT LOST" in "\n".join(lost.lines())
    fake.fail_read = False
    src.start()                                        # a new session starts clean
    assert src.protocol_health().result == "not_observed"


def test_a_port_that_never_opened_was_not_lost_during_the_run() -> None:
    src = _gone()
    src.start()
    assert src.protocol_health().as_dict()["transport_lost"] is False
    assert src.protocol_health().result == "not_observed"


@pytest.mark.parametrize("as_json", [False, True])
def test_check_source_says_the_port_was_lost_during_the_run(
        as_json: bool, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    # 1.9 s of trace, long enough to be trusted; then the port fails inside a 2 s run.
    source = _port_source(build_trace(blink_counts((), 1.9)))
    code = _check(monkeypatch, source, seconds=2.0, as_json=as_json)
    out = capsys.readouterr().out
    # Unchanged on purpose: the exit code is the conformance verdict, and no clause judges
    # the silence after the last block.
    assert code == OK
    if as_json:
        health = json.loads(out)["source_health"]
        assert health["trusted_reads"] > 0
        assert health["transport_lost"] is True and health["result"] == "transport_lost"
        assert health["last_trusted"] is False and health["last_reason"] == "transport_lost"
        assert "private7" not in json.dumps(health)
    else:
        block = out[out.index("ThinkGear protocol health"):]
        assert "latest verdict: not trusted (transport_lost" in block
        assert "latest verdict: trusted" not in block
        assert "Result: TRANSPORT LOST" in block
        assert "trusted reads were seen" not in block
        assert "private7" not in block


def test_a_sources_summary_is_a_snapshot_without_its_port() -> None:
    src = _port_source(_contact_trace(3.0))
    src.start()
    src.read()
    snapshot = src.protocol_health()
    while src.available:
        src.read()
    src.stop()
    assert snapshot.tally.reads == 1
    assert src.protocol_health().tally.reads > 1
    final = src.protocol_health()
    text = json.dumps(final.as_dict()) + "\n".join(final.lines())
    assert "private7" not in text and "/dev/" not in text


# ---------------------------------------------------------------- check-source


def _check(monkeypatch: pytest.MonkeyPatch, source: Any, **kw: Any) -> int:
    monkeypatch.setattr(cli_impl, "_open", lambda spec, realtime=False: source)
    return run_check_source(_cfg(), source=SPEC, **kw)


def test_check_source_json_adds_the_health_summary_and_keeps_the_verdict(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    code = _check(monkeypatch, _port_source(_contact_trace()), seconds=5.0, as_json=True)
    out = json.loads(capsys.readouterr().out)
    assert code == (OK if out["passed"] else cli_impl.FAILED)
    health = out["source_health"]
    assert health["result"] == "trusted_reads_seen"
    assert health["no_contact_reports"] == 1 and health["zero_reports"] >= 4
    assert health["trust_breaks"] == {"no_contact": 1}
    assert 0 < health["trusted_reads"] < health["reads"]
    assert health["packets_ok"] > health["raw_samples"] > 0
    assert health["transport_lost"] is False           # the run ended and stopped the port
    assert "rate_arrival" in health["rate_t0_note"]
    assert "private7" not in json.dumps(health)


def test_check_source_text_labels_it_as_protocol_health_only(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _check(monkeypatch, _port_source(_contact_trace()), seconds=5.0)
    out = capsys.readouterr().out
    block = out[out.index("ThinkGear protocol health"):]
    assert "no skin contact 1" in block
    assert "not evidence of a usable waveform" in block
    assert "rate_arrival is" in block
    assert "private7" not in block


def test_check_source_on_an_absent_port_says_nothing_was_observed(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    _check(monkeypatch, _gone(), seconds=0.2)
    assert "NOT OBSERVED" in capsys.readouterr().out


def test_check_source_on_another_source_has_no_health_block(
        capsys: pytest.CaptureFixture[str]) -> None:
    run_check_source(_cfg("synthetic:eog"), seconds=0.3, as_json=True)
    assert "source_health" not in json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------- monitor and doctor


def test_monitor_names_the_kind_of_problem_and_calls_the_rate_declared(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    trace = build_trace(blink_counts((), 12.0),
                        inject=((4.45, quality(200)), (7.5, bad_checksum_raw())))
    monkeypatch.setattr(cli_impl, "_open", lambda spec, realtime=False: _port_source(trace))
    run_monitor(_cfg(), tmp_path, seconds=0.0, interval=60.0)
    out = capsys.readouterr().out
    assert "declared fs 512 Hz, not a measurement" in out
    assert "reports no skin contact) [contact contaminated]" in out
    assert "is unknown) [corrupt framing]" in out
    assert "[rearm in progress]" in out


class _Flat:
    """A finite two-channel stream with a correct clock and a dead-flat waveform."""

    fs = 250.0
    channels = (ChannelInfo("ch1", SignalKind.EMG), ChannelInfo("ch2", SignalKind.EMG))
    available = True
    last_error = ""

    def __init__(self) -> None:
        self.k = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def read(self) -> SampleBlock:
        if self.k >= 40:
            raise EOFError
        t0 = 0.2 * self.k
        self.k += 1
        return SampleBlock(np.zeros((2, 50)), self.fs, self.channels, t0)


def test_monitor_says_when_the_waveform_itself_holds_events(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_open", lambda spec, realtime=False: _Flat())
    run_monitor(_cfg("fakeflat:"), tmp_path, seconds=0.0, interval=60.0)
    out = capsys.readouterr().out
    assert "Events HELD: waveform quality failure" in out
    assert "stream-integrity gate is closed" not in out
    # The warm-up comes first and is not itself called a failure.
    assert out.index("Events HELD: waveform warm-up") < out.index("waveform quality failure")
    assert "no longer holding events" not in out


class _Replay:
    """One EEG channel handed out as the given consecutive pieces, with a correct clock."""

    fs = 250.0
    channels = (ChannelInfo("Fp1", SignalKind.EEG),)
    available = True
    last_error = ""

    def __init__(self, pieces: list[np.ndarray]) -> None:
        self.pieces = list(pieces)
        self.n = 0

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def read(self) -> SampleBlock:
        if not self.pieces:
            raise EOFError
        data = self.pieces.pop(0)
        t0 = self.n / self.fs
        self.n += len(data)
        return SampleBlock(data[None, :], self.fs, self.channels, t0)


def _clean_eeg(seconds: float) -> np.ndarray:
    src = SyntheticSource("eeg", fs=_Replay.fs, seed=2, duration=seconds, mains_uv=0.0)
    src.start()
    rows: list[np.ndarray] = []
    while True:
        try:
            block = src.read()
        except EOFError:
            return np.concatenate(rows)
        if block is not None:
            rows.append(block.data[0])


def _pieces(data: np.ndarray, size: int = 25) -> list[np.ndarray]:
    return [data[i:i + size] for i in range(0, len(data), size)]


def _monitor(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: Any,
             capsys: pytest.CaptureFixture[str], spec: str = "synthetic:eeg") -> str:
    monkeypatch.setattr(cli_impl, "_open", lambda _spec, realtime=False: source)
    run_monitor(_cfg(spec), tmp_path, seconds=0.0, interval=60.0)
    return capsys.readouterr().out


@pytest.mark.parametrize("first", [
    25,       # live-sized reads: the warm-up and the settling checks each show
    1000,     # one backlog read that spans the whole warm-up and ends good
])
def test_monitor_does_not_call_a_clean_warm_up_a_failure(
        first: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    data = _clean_eeg(8.0)
    source = _Replay([data[:first], *_pieces(data[first:])])
    out = _monitor(monkeypatch, tmp_path, source, capsys)
    assert "quality failure" not in out
    assert out.count("Events HELD: waveform warm-up") == 1
    assert out.count("Waveform quality: no longer holding events.") == 1


@pytest.mark.parametrize("kind", ["eeg", "eog", "emg"])
def test_monitor_demo_signals_never_report_a_waveform_failure(
        kind: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    out = _monitor(monkeypatch, tmp_path, SyntheticSource(kind, duration=12.0), capsys,
                   spec=f"synthetic:{kind}")
    assert "Events HELD: waveform warm-up" in out
    assert "quality failure" not in out


def test_monitor_does_not_call_a_clean_thinkgear_start_a_waveform_failure(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    source = _port_source(build_trace(blink_counts((), 8.0)))
    out = _monitor(monkeypatch, tmp_path, source, capsys, spec=SPEC)
    assert "Events HELD: waveform warm-up" in out
    assert "quality failure" not in out
    assert "Waveform quality: no longer holding events." in out


def test_monitor_calls_a_signal_that_goes_flat_after_warm_up_a_failure(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    data = np.concatenate([_clean_eeg(6.0), np.zeros(int(8 * _Replay.fs))])
    out = _monitor(monkeypatch, tmp_path, _Replay(_pieces(data)), capsys)
    assert out.count("Events HELD: waveform warm-up") == 1
    cleared = out.index("Waveform quality: no longer holding events.")
    assert out.index("Events HELD: waveform quality failure") > cleared


# ---------------------------------------------------------------- reads with no samples


def _monitor_on_one_clock(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                          reads: list[bytes],
                          capsys: pytest.CaptureFixture[str]) -> str:
    """Monitor a fake port whose clock also times the stream guard, so a stall is flagged."""
    clock = FakeClock()
    trace = Trace(reads=reads, dt=[0.1] * len(reads), duration=0.1 * len(reads))
    source = ThinkGearSource(PORT, serial_factory=lambda: TraceSerial(trace, clock),
                             clock=clock)
    monkeypatch.setattr(source_gates, "guard_source",
                        lambda src, _spec: IntegrityGuard(src, clock=clock))
    return _monitor(monkeypatch, tmp_path, source, capsys, spec=SPEC)


@pytest.mark.parametrize("junk", [
    bad_checksum_raw() * 40,          # frames that fail their checksum
    bytes(range(1, 120)) * 2,         # no sync pair at all, as at a wrong baud rate
])
def test_monitor_reports_corrupt_framing_when_no_packet_makes_a_block(
        junk: bytes, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    out = _monitor_on_one_clock(monkeypatch, tmp_path, [junk] * 80, capsys)
    assert "0 blocks" in out
    health = [line for line in out.splitlines() if "Source health:" in line]
    assert len(health) == 1                       # on change only, not once per read
    assert "[corrupt framing]" in health[0]
    assert "private7" not in health[0]
    assert "stream has stalled: no usable samples are arriving" in out
    assert "no data is arriving" not in out


def test_monitor_says_nothing_about_source_health_before_any_byte(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    out = _monitor_on_one_clock(monkeypatch, tmp_path, [b""] * 80, capsys)
    assert "Source health:" not in out
    assert "stream has stalled" in out


@pytest.mark.parametrize(("seconds", "reason", "category"), [
    (5.0, "contact_stale", "contact stale"),                 # trusted, then silent past 3 s
    (0.8, "transport_stalled", "stream integrity failure"),  # rearming, then silent
])
def test_monitor_shows_the_current_verdict_while_the_link_is_silent(
        seconds: float, reason: str, category: str, monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    head = build_trace(blink_counts((), seconds))
    out = _monitor_on_one_clock(monkeypatch, tmp_path, head.reads + [b""] * 40, capsys)
    health = [line for line in out.splitlines() if "Source health:" in line]
    if reason == "contact_stale":
        assert "Source health: trusted" in health[-2]
    assert f"events HELD ({reason}: " in health[-1]
    assert health[-1].endswith(f"[{category}]")
    assert sum(reason in line for line in health) == 1       # once, not once per empty read


def test_silence_moves_the_current_verdict_but_not_a_blocks_own() -> None:
    clock = FakeClock()
    fake = TraceSerial(build_trace(blink_counts((), 5.0)), clock)
    src = ThinkGearSource(PORT, serial_factory=lambda: fake, clock=clock)
    src.start()
    block = None
    while fake.chunks:
        block = src.read()
    assert block is not None
    own = src.health_for(block)
    assert own is not None and own.trusted and src.last_health is own
    fake.fail_read = False
    fake.chunks.append(b"")                                  # nothing to read, TTL not up
    clock.t += 1.0
    src.read()
    assert src.last_health is own
    fake.chunks.append(b"")
    clock.t += 3.0
    assert src.read() is None
    now = src.last_health
    assert now is not None and not now.trusted
    assert (now.reason, now.epoch) == (HealthReason.CONTACT_STALE, own.epoch + 1)
    assert (now.raw_samples, now.zero_quality_reports, now.continuous_good_samples) == (0, 0, 0)
    assert src.health_for(block) is own                      # gating reads this, unchanged


def test_doctor_says_it_does_not_open_the_source_and_does_not(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    def never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("doctor must not open the configured source")

    monkeypatch.setattr(cli_impl, "_brainflow_state", lambda: (False, ""))
    monkeypatch.setattr(cli_impl, "_serial_ports", lambda: [])
    monkeypatch.setattr(cli_impl, "_open", never)
    monkeypatch.setattr("yazses.biosignal.thinkgear._open_serial", never)
    assert run_doctor(_cfg(), tmp_path) == OK
    out = capsys.readouterr().out
    assert "your source is not opened" in out
    assert "this check does not open the device" in out


# ---------------------------------------------------------------- TG-17

_TOP = {"schema", "verdict", "reasons", "budget_per_hour", "min_phase_s", "trigger_kinds",
        "aborted", "sessions", "workday", "phases", "caveat"}
_WORKDAY = {"phases_used", "phases_unmeasured", "weights", "usable_s", "activations",
            "per_hour", "lower_per_hour", "upper_per_hour", "raw_per_hour",
            "raw_upper_per_hour", "extra_hours_needed", "weights_note"}
_PHASE = {"name", "label", "expects_intent", "status", "planned_s", "signal_s", "usable_s",
          "degraded_s", "excluded_s", "quality_fraction", "counts", "refused_events",
          "phantom_activations", "phantom_per_hour", "phantom_lower_per_hour",
          "phantom_upper_per_hour", "phantom_exact_upper_per_hour", "cues_total",
          "cues_scored", "cues_voided", "hits", "hit_rate", "hit_ci", "hit_grade",
          "median_latency_s", "latencies_s", "extra_activations", "workday_weight"}


def test_tg17_the_shareable_result_is_exactly_counts_and_durations(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    """An exact allowlist: a new field has to be looked at here before it can be shared."""
    trace = _contact_trace(14.0)
    monkeypatch.setattr(cli_impl, "_open", lambda spec, realtime=False: _port_source(trace))
    out_file = tmp_path / "ft.json"
    run_field_test(_cfg(), tmp_path / "private-data", as_json=True, out=str(out_file))
    printed = json.loads(capsys.readouterr().out)
    saved = json.loads(out_file.read_text(encoding="utf-8"))
    assert saved == printed
    assert set(saved) == _TOP
    assert set(saved["workday"]) == _WORKDAY
    assert saved["phases"]
    for phase in saved["phases"]:
        assert set(phase) == _PHASE, phase["name"]
        # One number per scored hit, measured from its cue: never a clock time per event.
        assert len(phase["latencies_s"]) <= phase["hits"]
        for key in ("planned_s", "signal_s", "usable_s", "degraded_s", "excluded_s"):
            assert isinstance(phase[key], int), key
    text = json.dumps(saved)
    for forbidden in ("/dev/", "private7", "private-data", "thinkgear:", "Fp1", "poor_signal",
                      "source_health", "calibration_file", tmp_path.name):
        assert forbidden not in text, forbidden
    if os.name == "posix":
        assert stat.S_IMODE(out_file.stat().st_mode) == 0o600


# The trace above is too short to reach a gesture phase. Here a shortened protocol is run to
# the end, so hits, latencies and phantom counts exist and can be looked at.

#: A port path carrying a made-up participant name and a made-up MAC address.
_ID_PORT = "/dev/serial/by-id/janedoe-AA:BB:CC:DD:EE:FF"
_CUE_WINDOW_S = 3.0
#: Blink pairs: one while sitting still (a phantom), then one just after each of the three
#: cues of the gesture phase, which starts about 33.1 s into the stream.
_PAIRS = (15.0, 38.6, 46.9, 55.3)
_IDENTIFYING = ("janedoe", "AA:BB", "EE:FF", "/dev/", "by-id", "thinkgear:", "Fp1",
                "poor_signal", "source_health", "calibration_file", "baseline_rms",
                "43.21987", "2026-01-02T03:04:05")


def _short_protocol(*_a: Any, **_k: Any) -> tuple[fieldtest.Phase, ...]:
    return (
        fieldtest.Phase("rest", "Sit still", "Sit still.", 30.0, False, workday_weight=1.0),
        fieldtest.Phase("gesture_double_blink", "Blink twice", "Blink twice.", 30.0, True,
                        expected=(EventKind.DOUBLE_BLINK,), cues=3,
                        response_window_s=_CUE_WINDOW_S, lead_in_s=5.0),
    )


def _populated_result(monkeypatch: pytest.MonkeyPatch, data_dir: Path, out_file: Path,
                      capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    """One finished field test on a fake ThinkGear port, with identifying things around it."""
    blinks = [t for pair in _PAIRS for t in (pair, pair + 0.4)]
    trace = build_trace(blink_counts(blinks, 70.0))
    clock = FakeClock()
    source = ThinkGearSource(_ID_PORT, serial_factory=lambda: TraceSerial(trace, clock),
                             clock=clock)
    profile = data_dir / "janedoe-profile.json"
    data_dir.mkdir()
    save_profile(CalibrationProfile(
        created_at="2026-01-02T03:04:05+00:00", board_id="thinkgear", channels=("Fp1",),
        channel_kinds=("eeg",), fs=512.0, baseline_rms=43.21987, noise_floor=5.0,
        phases=("relax",)), profile)
    with monkeypatch.context() as m:
        m.setattr(cli_impl, "_open", lambda spec, realtime=False: source)
        # The stream guard's arrival-rate check has to run on the trace's own clock.
        m.setattr(source_gates, "guard_source",
                  lambda src, _spec: IntegrityGuard(src, clock=clock, check_arrival_rate=True))
        m.setattr(fieldtest, "default_protocol", _short_protocol)
        cfg = _cfg(f"thinkgear:{_ID_PORT}", calibration_file=str(profile))
        assert run_field_test(cfg, data_dir, as_json=True, out=str(out_file)) == OK
    printed = json.loads(capsys.readouterr().out)
    assert json.loads(out_file.read_text(encoding="utf-8")) == printed
    return printed


def _lists(value: Any) -> list[list[Any]]:
    if isinstance(value, dict):
        return [found for item in value.values() for found in _lists(item)]
    if isinstance(value, list):
        return [value, *(found for item in value for found in _lists(item))]
    return []


def _assert_aggregate_only(result: dict[str, Any], text: str, sessions: int) -> None:
    assert set(result) == _TOP and set(result["workday"]) == _WORKDAY
    for phase in result["phases"]:
        assert set(phase) == _PHASE, phase["name"]
    rest, gesture = result["phases"]
    # Populated, so the assertions below are about something.
    assert rest["phantom_activations"] == sessions and rest["counts"]
    assert gesture["hits"] == 3 * sessions
    assert len(gesture["latencies_s"]) == gesture["hits"]
    assert gesture["median_latency_s"] is not None
    # A latency is measured from its cue, so it stays inside the response window; a time
    # per event in the stream (15 s to 56 s here) would not.
    for latency in [*gesture["latencies_s"], gesture["median_latency_s"]]:
        assert 0.0 <= latency <= _CUE_WINDOW_S
    # No list is long enough to be signal: 70 s of it is 35 840 samples.
    assert max(len(found) for found in _lists(result)) <= 3 * sessions + 5
    for forbidden in _IDENTIFYING:
        assert forbidden not in text, forbidden


@pytest.mark.timeout(120)
def test_tg17_a_populated_result_and_its_pool_hold_aggregates_only(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    first = tmp_path / "janedoe-monday.json"
    result = _populated_result(monkeypatch, tmp_path / "janedoe-data", first, capsys)
    _assert_aggregate_only(result, first.read_text(encoding="utf-8"), sessions=1)

    second = tmp_path / "janedoe-tuesday.json"
    second.write_bytes(first.read_bytes())
    files = [str(first), str(second)]
    assert run_field_test_pool(files, as_json=True) == OK
    pooled = capsys.readouterr().out              # stderr is local: it names the files given
    assert json.loads(pooled)["sessions"] == 2
    _assert_aggregate_only(json.loads(pooled), pooled, sessions=2)
    assert run_field_test_pool(files) == OK
    shown = capsys.readouterr().out
    for forbidden in _IDENTIFYING:
        assert forbidden not in shown, forbidden


# ---------------------------------------------------------------- --source and calibration


@pytest.mark.parametrize(("configured", "spec", "expected"), [
    ("brainflow:38", "", "brainflow:38"),
    ("brainflow:38", "brainflow:0:/dev/ttyUSB0", "brainflow:0:/dev/ttyUSB0"),
    ("brainflow:38", "myo:AA", "myo:AA"),
    ("brainflow:38", "synthetic:emg", "synthetic:emg"),
    ("brainflow:38", "file:session.csv", "brainflow:38"),
    ("", "file:session.csv", ""),
    ("", SPEC, SPEC),
])
def test_calibration_follows_the_source_being_read(configured: str, spec: str,
                                                   expected: str) -> None:
    assert calibration_spec(_cfg(configured).biosignal, spec) == expected


def _emg(_spec: str = "", realtime: bool = False) -> SyntheticSource:
    return SyntheticSource("emg", seed=3, duration=2.0, mains_uv=0.0)


def _save_synthetic_profile(data_dir: Path) -> None:
    src = _emg()
    save_profile(CalibrationProfile(
        created_at=datetime.now(UTC).isoformat(), board_id="synthetic",
        channels=tuple(c.name for c in src.channels),
        channel_kinds=tuple(c.kind.value for c in src.channels), fs=float(src.fs),
        baseline_rms=10.0, noise_floor=5.0, mvc_rms=400.0, light_rms=80.0,
        phases=("relax", "squeeze_hard")), default_profile_path(data_dir))


@pytest.mark.parametrize(("configured", "override", "usable"), [
    # The profile is for the source being read, which is not the configured one.
    ("brainflow:38", "synthetic:emg", True),
    # The profile fits the configured source, and another board is being read.
    ("synthetic:emg", "bitalino:/dev/fake", False),
])
@pytest.mark.parametrize("command", ["monitor", "field-test"])
def test_source_override_is_judged_against_its_own_calibration(
        command: str, configured: str, override: str, usable: bool,
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    _save_synthetic_profile(tmp_path)
    monkeypatch.setattr(cli_impl, "_open", _emg)

    class Stop:
        def __init__(self, *_a: Any, **_k: Any) -> None:
            raise ValueError("stop before the session runs")

    monkeypatch.setattr(fieldtest, "FieldTestSession", Stop)
    cfg = _cfg(configured, double_blink=False)
    if command == "monitor":
        run_monitor(cfg, tmp_path, source=override, seconds=0.0, interval=60.0)
        assert ("off until you calibrate" not in capsys.readouterr().out) is usable
    else:
        run_field_test(cfg, tmp_path, source=override, as_json=True)   # narration on stderr
        assert ("not cued" not in capsys.readouterr().err) is usable


# ---------------------------------------------- how a refused block is filed (#831)


class _StreamIntegrityClosed:
    """An inner gate whose stream-integrity verdict is closed for every block."""

    overall = "BAD"
    suppress_events = True
    bad_during_update = True
    integrity_reason = "stream integrity: gap (synthetic)"

    def update(self, block: Any) -> "_StreamIntegrityClosed":
        return self


def _vetoed(trace: Any, inner: Any = None) -> list[tuple[str, str]]:
    """(health reason, integrity reason) for every block the source-health gate vetoed,
    in order, read through the gate the pipeline uses. ``inner`` replaces the stream
    integrity gate when a test needs it closed."""
    guard = source_gates.guard_source(trace_source(trace), SPEC)
    guard.start()
    if inner is None:
        gate = source_gates.compose_quality_gate(guard, None, SPEC)
    else:
        gate = source_gates.SourceHealthGate(guard, inner)
    out: list[tuple[str, str]] = []
    while True:
        block = guard.read()
        if block is None:
            if not guard.available:
                break
            continue
        report = gate.update(block)
        if report.source_vetoed:
            code = report.source_health.reason.value if report.source_health else "none"
            out.append((code, report.integrity_reason))
    return out


def _no_contact_then_corrupt() -> Any:
    """No contact report all session; one corrupt packet at 1 s, then clean reads."""
    return build_trace(blink_counts((), 6.0), contact=lambda second: None,
                       inject=((1.0, bad_checksum_raw()),))


def test_a_refusal_after_a_corrupt_read_with_no_contact_report_is_filed_as_quality() -> None:
    """The integrity gate is open, so the held clean reads are contact refusals."""
    from yazses.biosignal import pipeline as pipeline_mod

    vetoes = _vetoed(_no_contact_then_corrupt())
    corrupt = [i for i, (code, _) in enumerate(vetoes) if code == "corrupt_packet"]
    assert corrupt, "the corrupt read was never held"
    later = vetoes[corrupt[0] + 1:]
    assert later and all(code == "unknown_contact" for code, _ in later)
    assert not any(why.startswith(pipeline_mod._STREAM_REASON) for _, why in later)
    assert vetoes[corrupt[0]][1].startswith(pipeline_mod._STREAM_REASON)   # the read itself


def test_the_same_refusal_is_filed_as_stream_when_the_integrity_gate_is_also_closed() -> None:
    from yazses.biosignal import pipeline as pipeline_mod

    vetoes = _vetoed(_no_contact_then_corrupt(), inner=_StreamIntegrityClosed())
    corrupt = [i for i, (code, _) in enumerate(vetoes) if code == "corrupt_packet"]
    assert corrupt, "the corrupt read was never held"
    later = vetoes[corrupt[0] + 1:]
    assert later and all(code == "unknown_contact" for code, _ in later)
    assert all(why.startswith(pipeline_mod._STREAM_REASON) for _, why in later)
