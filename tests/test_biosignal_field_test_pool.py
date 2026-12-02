"""The first-device reporting gaps of #889: ``field-test --cues``, the squeeze that cannot
fire, ``field-test-pool`` with the exact Poisson bound, and what ``monitor`` counts.

Everything runs on synthetic signal, hand-framed ThinkGear traces or hand-written result
files. Nothing opens hardware or the real data directory.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import typer.main
from typer.testing import CliRunner

import yazses.cli as cli
from tests.thinkgear_gate_trace import (
    FakeClock,
    TraceSerial,
    blink_counts,
    build_trace,
    trace_source,
)
from yazses.biosignal import cli_impl, fieldtest
from yazses.biosignal.calibration import CalibrationProfile, default_profile_path, save_profile
from yazses.biosignal.cli_impl import (
    OK,
    UNUSABLE,
    ProtocolTooShort,
    Switches,
    run_field_test,
    run_field_test_pool,
    run_monitor,
)
from yazses.biosignal.sources import SyntheticSource
from yazses.biosignal.thinkgear import ThinkGearSource
from yazses.biosignal.types import EventKind
from yazses.config import BiosignalConfig, Config

runner = CliRunner()
THINKGEAR = "thinkgear:/dev/fake-thinkgear"
BLINK_ONLY = Switches(emg=False, double_blink=True, jaw_clench=False)
EVERY = Switches(emg=True, double_blink=True, jaw_clench=True)


def _cfg(source: str, *, emg: bool = True, blink: bool = True, jaw: bool = False) -> Config:
    cfg = Config()
    cfg.biosignal = dataclasses.replace(BiosignalConfig(), enabled=True, source=source,
                                        emg=emg, double_blink=blink, jaw_clench=jaw)
    return cfg


# ---------------------------------------------------------------------------
# what the live ledger counts


def test_a_lone_blink_is_neither_an_event_nor_a_ledger_activation(tmp_path: Path) -> None:
    """#889 item 1: the double-blink switch never emits a single blink, so ``monitor``'s
    ``Measured:`` rate cannot include one."""
    src = SyntheticSource("eog", seed=3, duration=30.0, mains_uv=0.0)
    src.schedule_blink(16.0)                                   # on its own
    src.schedule_blink(22.0).schedule_blink(22.5)              # the deliberate pair
    pipeline, _parts, ledger = cli_impl._build_pipeline(
        Config().biosignal, src, BLINK_ONLY, tmp_path)
    kinds: list[EventKind] = []
    cli_impl._pump(src, pipeline, lambda _b, r: kinds.extend(e.kind for e in r.events))
    assert kinds == [EventKind.DOUBLE_BLINK]
    assert ledger.counts_by_kind() == {EventKind.DOUBLE_BLINK: (1, 0)}


# ---------------------------------------------------------------------------
# --cues


def test_cues_sets_the_count_and_lengthens_the_gesture_phase() -> None:
    (phase,) = [p for p in fieldtest.default_protocol(("double_blink",), cues=16)
                if p.expects_intent]
    assert phase.cues == 16 and len(phase.cue_offsets()) == 16
    assert phase.duration_s == pytest.approx(85.0)


def test_the_cli_option_matches_the_module_limits() -> None:
    group = typer.main.get_command(cli.app).commands["biosignal"]  # type: ignore[attr-defined]
    option = next(p for p in group.commands["field-test"].params if p.name == "cues")
    assert option.default == fieldtest.DEFAULT_CUES
    # Some Typer releases (the FreeBSD leg installs the newest) expose no `.type` here;
    # the bounds are then enforced by the callback, which the range tests below cover.
    kind = getattr(option, "type", None)
    if kind is not None:
        assert (kind.min, kind.max) == (fieldtest.MIN_CUES, fieldtest.MAX_CUES)


@pytest.mark.parametrize("switches", [BLINK_ONLY, EVERY], ids=["blink", "every"])
@pytest.mark.parametrize("cues", range(fieldtest.MIN_CUES, fieldtest.MAX_CUES + 1))
def test_every_cue_count_gives_a_session_at_the_default_and_the_named_minimum(
        cues: int, switches: Switches) -> None:
    """The shortest ``--minutes`` the refusal names must be one the session accepts."""
    with pytest.raises(ProtocolTooShort) as info:
        cli_impl._scaled_protocol(fieldtest, 0.01, switches, cues)
    minimum = info.value.minimum
    for minutes in (0.0, minimum):
        phases, _total, note = cli_impl._scaled_protocol(fieldtest, minutes, switches, cues)
        assert note == ""
        assert all(p.cues == cues for p in phases if p.expects_intent)
        fieldtest.FieldTestSession(None, lambda: None, protocol=phases)
    with pytest.raises(ProtocolTooShort):
        cli_impl._scaled_protocol(fieldtest, minimum - 0.01, switches, cues)


@pytest.mark.parametrize("cues", [0, 4, 101])
def test_run_field_test_refuses_cues_out_of_range_before_opening(
        cues: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    def _open(spec: str, realtime: bool = False) -> Any:
        raise AssertionError("the source must not be opened")

    monkeypatch.setattr(cli_impl, "_open", _open)
    assert run_field_test(_cfg("synthetic:eog"), tmp_path, cues=cues) == UNUSABLE
    assert "--cues must be between 5 and 100" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# the squeeze that cannot fire


def _capture_protocol(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Stop at the session constructor, keeping the protocol it was handed."""
    seen: list[Any] = []

    class Session:
        def __init__(self, source: Any, factory: Any, **kw: Any) -> None:
            seen.append(kw["protocol"])
            raise ValueError("stop here")

    monkeypatch.setattr(fieldtest, "FieldTestSession", Session)
    return seen


def _gestures(phases: Any) -> list[str]:
    return [p.name for p in phases if p.expects_intent]


def _thinkgear(_spec: str, realtime: bool = False) -> Any:
    return trace_source(build_trace(blink_counts((), 4.0)))


def _synthetic(spec: str, realtime: bool = False) -> Any:
    return SyntheticSource(spec.partition(":")[2], seed=3, duration=4.0, mains_uv=0.0)


@pytest.mark.parametrize(("spec", "opener", "why"), [
    (THINKGEAR, _thinkgear, "no muscle channel"),
    ("synthetic:eog", _synthetic, "no muscle channel"),
    ("synthetic:mixed", _synthetic, "without a usable calibration"),
])
def test_a_squeeze_that_cannot_fire_is_not_cued_and_says_why(
        spec: str, opener: Any, why: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    """``emg = true`` is the shipped default; its cues used to be guaranteed misses."""
    monkeypatch.setattr(cli_impl, "_open", opener)
    seen = _capture_protocol(monkeypatch)
    run_field_test(_cfg(spec), tmp_path, cues=16, as_json=True)
    assert len(seen) == 1
    assert _gestures(seen[0]) == ["gesture_double_blink"]
    assert [p.cues for p in seen[0] if p.expects_intent] == [16]
    err = capsys.readouterr().err
    assert "Muscle squeeze: not cued" in err and why in err


def test_a_calibrated_squeeze_is_still_cued(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    spec = "synthetic:emg"
    src = _synthetic(spec)
    save_profile(CalibrationProfile(
        created_at=datetime.now(UTC).isoformat(), board_id="synthetic",
        channels=tuple(c.name for c in src.channels),
        channel_kinds=tuple(c.kind.value for c in src.channels), fs=float(src.fs),
        baseline_rms=10.0, noise_floor=5.0, mvc_rms=400.0, light_rms=80.0,
        phases=("relax", "squeeze_hard")), default_profile_path(tmp_path))
    monkeypatch.setattr(cli_impl, "_open", _synthetic)
    seen = _capture_protocol(monkeypatch)
    run_field_test(_cfg(spec, blink=False), tmp_path, as_json=True)
    assert len(seen) == 1 and _gestures(seen[0]) == ["gesture_squeeze"]
    assert "not cued" not in capsys.readouterr().err


@pytest.mark.parametrize(("spec", "opener"), [
    (THINKGEAR, _thinkgear), ("synthetic:emg", _synthetic)])
def test_nothing_to_test_is_refused_rather_than_scored(
        spec: str, opener: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    """With no switch able to fire, zero phantoms would read as a quiet switch."""
    monkeypatch.setattr(cli_impl, "_open", opener)
    seen = _capture_protocol(monkeypatch)
    assert run_field_test(_cfg(spec, blink=False), tmp_path) == UNUSABLE
    assert seen == []
    assert "nothing to test" in capsys.readouterr().err


def test_monitor_does_not_ask_a_thinkgear_user_to_calibrate_a_squeeze(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_open", _thinkgear)
    run_monitor(_cfg(THINKGEAR), tmp_path)
    out = capsys.readouterr().out
    assert "Muscle squeeze: not available on this source" in out
    assert "off until you calibrate" not in out


# ---------------------------------------------------------------------------
# field-test-pool


def _result(*, phantoms: int = 0, usable_s: int = 120, hits: int = 8, scored: int = 8,
            trigger: str = "double_blink") -> dict[str, Any]:
    """A saved field-test result: one quiet phase and one gesture phase."""
    def phase(name: str, intent: bool, **kw: Any) -> dict[str, Any]:
        return {"name": name, "label": name, "expects_intent": intent, "planned_s": usable_s,
                "signal_s": usable_s, "usable_s": usable_s, "phantom_activations": 0, **kw}

    return {
        "schema": 1, "budget_per_hour": 6.0, "min_phase_s": 30.0, "trigger_kinds": [trigger],
        "phases": [
            phase("rest", False, phantom_activations=phantoms, workday_weight=1.0),
            phase("gesture_double_blink", True, cues_total=scored, cues_scored=scored,
                  hits=hits),
        ],
    }


def _write(path: Path, data: Any) -> str:
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return str(path)


def _phase(payload: dict[str, Any], name: str) -> dict[str, Any]:
    return next(p for p in payload["phases"] if p["name"] == name)


def test_one_result_shows_the_exact_bound_beside_the_approximation(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """The numbers from #889: no phantom in 120 s is 89.9 per hour exactly, not 89.1."""
    assert run_field_test_pool([_write(tmp_path / "a.json", _result())], as_json=True) == OK
    rest = _phase(json.loads(capsys.readouterr().out), "rest")
    assert rest["phantom_exact_upper_per_hour"] == pytest.approx(89.87, abs=0.01)
    assert rest["phantom_upper_per_hour"] == pytest.approx(89.06, abs=0.01)


def test_two_results_add_up_and_the_bounds_are_recomputed(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [_write(tmp_path / "a.json", _result()),
             _write(tmp_path / "b.json", _result(phantoms=1))]
    assert run_field_test_pool(files, as_json=True) == OK
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["sessions"] == 2
    rest = _phase(payload, "rest")
    assert (rest["usable_s"], rest["phantom_activations"]) == (240, 1)
    # one event: exact upper limit 4.744 events, over 240 s
    assert rest["phantom_exact_upper_per_hour"] == pytest.approx(4.7439 * 15.0, abs=0.01)
    gesture = _phase(payload, "gesture_double_blink")
    assert (gesture["hits"], gesture["cues_scored"]) == (16, 16)
    assert gesture["hit_ci"][0] >= 0.80                       # needs both sessions
    assert gesture["phantom_exact_upper_per_hour"] is None
    assert captured.err == ""


def test_the_pooled_output_is_itself_a_readable_result(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_field_test_pool([_write(tmp_path / "a.json", _result())], as_json=True) == OK
    payload = json.loads(capsys.readouterr().out)
    assert fieldtest.report_to_dict(fieldtest.report_from_dict(payload)) == payload


def test_the_text_output_names_the_exact_column_and_the_one_configuration_rule(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_field_test_pool([_write(tmp_path / "a.json", _result())]) == OK
    out = capsys.readouterr().out
    assert "exact 95% /h" in out and "89.9" in out
    assert "one configuration" in out


def test_the_same_file_twice_is_refused(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    name = _write(tmp_path / "a.json", _result())
    assert run_field_test_pool([name, str(tmp_path / "." / "a.json")]) == UNUSABLE
    captured = capsys.readouterr()
    assert "named twice" in captured.err and captured.out == ""


def test_identical_contents_are_pooled_with_a_warning(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [_write(tmp_path / n, _result()) for n in ("a.json", "copy.json")]
    assert run_field_test_pool(files, as_json=True) == OK
    captured = capsys.readouterr()
    assert "identical contents" in captured.err
    assert json.loads(captured.out)["sessions"] == 2


def test_results_counting_different_triggers_are_not_pooled(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [_write(tmp_path / "a.json", _result()),
             _write(tmp_path / "b.json", _result(trigger="jaw_clench"))]
    assert run_field_test_pool(files) == UNUSABLE
    assert "cannot be pooled" in capsys.readouterr().err


@pytest.mark.parametrize("content", [
    "not json",
    "[1, 2]",
    {"schema": 99},
    {"schema": 1},
    _result(phantoms=-1),
    _result(usable_s=-5),
    _result(hits=9, scored=8),
    json.dumps(_result()).replace('"usable_s": 120', '"usable_s": Infinity'),
    json.dumps(_result()).replace('"budget_per_hour": 6.0', '"budget_per_hour": NaN'),
], ids=["text", "list", "schema", "empty", "negative-count", "negative-time", "more-hits",
        "infinity", "nan-budget"])
def test_an_unusable_file_is_named_not_a_traceback(
        content: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    name = _write(tmp_path / "bad.json", content)
    assert run_field_test_pool([name]) == UNUSABLE
    assert "Cannot read" in capsys.readouterr().err


def test_a_missing_file_is_unusable(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert run_field_test_pool([str(tmp_path / "none.json")]) == UNUSABLE
    assert "Cannot read" in capsys.readouterr().err


def test_a_phase_with_no_exposure_never_gets_a_rate(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """``min_phase_s = 0`` in a file used to divide by zero hours."""
    data = _result()
    data["min_phase_s"] = 0
    data["phases"][0]["usable_s"] = 0
    assert run_field_test_pool([_write(tmp_path / "a.json", data)], as_json=True) == OK
    assert _phase(json.loads(capsys.readouterr().out), "rest")["status"] == "inconclusive"


def test_pool_command_parses_its_arguments(tmp_path: Path) -> None:
    name = _write(tmp_path / "a.json", _result())
    result = runner.invoke(cli.app, ["biosignal", "field-test-pool", name, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["sessions"] == 1
    assert runner.invoke(cli.app, ["biosignal", "field-test-pool"]).exit_code == 2


# ---------------------------------------------------------------------------
# a blink or jaw clench that cannot fire (#889 follow-up)

OFF_NAME = "thinkgear:/dev/fake-thinkgear:name=Fp1L"


def _thinkgear_off_name(_spec: str, realtime: bool = False) -> Any:
    clock = FakeClock()
    trace = build_trace(blink_counts((), 4.0))
    return ThinkGearSource("/dev/fake-thinkgear", channel_name="Fp1L",
                           serial_factory=lambda: TraceSerial(trace, clock), clock=clock)


def _calibrate_synthetic_emg(data_dir: Path) -> None:
    src = _synthetic("synthetic:emg")
    save_profile(CalibrationProfile(
        created_at=datetime.now(UTC).isoformat(), board_id="synthetic",
        channels=tuple(c.name for c in src.channels),
        channel_kinds=tuple(c.kind.value for c in src.channels), fs=float(src.fs),
        baseline_rms=10.0, noise_floor=5.0, mvc_rms=400.0, light_rms=80.0,
        phases=("relax", "squeeze_hard")), default_profile_path(data_dir))


@pytest.mark.parametrize(("spec", "cued", "refused"), [
    ("synthetic:emg", ["gesture_squeeze"], ("Double blink", "Jaw clench")),
    ("synthetic:eog", ["gesture_double_blink"], ("Jaw clench",)),
], ids=["emg-only", "eog-only"])
def test_a_blink_or_jaw_clench_that_cannot_fire_is_not_cued_and_says_why(
        spec: str, cued: list[str], refused: tuple[str, ...],
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    _calibrate_synthetic_emg(tmp_path)
    monkeypatch.setattr(cli_impl, "_open", _synthetic)
    seen = _capture_protocol(monkeypatch)
    run_field_test(_cfg(spec, jaw=True), tmp_path, as_json=True)
    assert len(seen) == 1 and _gestures(seen[0]) == cued
    err = capsys.readouterr().err
    for label in refused:
        assert f"{label}: not cued, its detector reads only" in err


@pytest.mark.parametrize(("spec", "opener", "emg"), [
    (OFF_NAME, _thinkgear_off_name, True),
    ("synthetic:emg", _synthetic, False),
], ids=["thinkgear-channel-name", "emg-only"])
def test_a_source_no_detector_reads_is_refused_with_the_reason(
        spec: str, opener: Any, emg: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    """No blink could ever fire, so a test would have reported a perfectly quiet switch."""
    monkeypatch.setattr(cli_impl, "_open", opener)
    seen = _capture_protocol(monkeypatch)
    assert run_field_test(_cfg(spec, emg=emg, jaw=True), tmp_path) == UNUSABLE
    assert seen == []
    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert "Double blink: not cued" in text and "Jaw clench: not cued" in text
    assert "nothing to test" in captured.err


def test_monitor_says_a_blink_and_jaw_clench_cannot_fire(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_open", _thinkgear_off_name)
    run_monitor(_cfg(OFF_NAME, jaw=True), tmp_path)
    out = capsys.readouterr().out
    assert "Double blink: cannot fire here" in out and "Jaw clench: cannot fire here" in out
    assert "Fp1L" in out


def test_monitor_says_nothing_of_the_kind_for_the_default_headset_channel(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_open", _thinkgear)
    run_monitor(_cfg(THINKGEAR, jaw=True), tmp_path)
    assert "cannot fire here" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# a setup on which no cued gesture can hold the microphone open

_SESSION = fieldtest.FieldTestSession


class _FinishedSession:
    """A field-test session that is over at once, with a real (empty) report."""

    finished = True

    def __init__(self, source: Any, factory: Any, **kw: Any) -> None:
        self._real = _SESSION(None, lambda: None, protocol=kw["protocol"])

    def result(self) -> Any:
        return self._real.result()


@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_the_default_double_blink_undo_makes_a_stuck_mic_zero_weak_evidence(
        as_json: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_open", _synthetic)
    monkeypatch.setattr(fieldtest, "FieldTestSession", _FinishedSession)
    assert run_field_test(_cfg("synthetic:eog", emg=False), tmp_path, as_json=as_json) == OK
    captured = capsys.readouterr()
    said = captured.err if as_json else captured.out
    assert "can open a microphone hold" in said and 'double_blink -> one-shot "undo"' in said
    assert "weak evidence" in said
    if as_json:
        assert json.loads(captured.out)["verdict"] == "inconclusive"


@pytest.mark.parametrize(("mode_map", "holds"), [
    ({"light": "full_text", "hard": "command"}, True),
    ({}, True),                                    # empty: the runner's default map
    ({"on": "command"}, True),
    ({"light": "full_text"}, False),               # no "hard": the plain detector only says on
    ({"light": "", "hard": ""}, False),
    ({"light": "dictate", "hard": "type"}, False),  # not modes: the daemon refuses them
])
def test_whether_a_cued_squeeze_can_hold_follows_the_mode_map(
        mode_map: dict[str, str], holds: bool) -> None:
    bio = dataclasses.replace(BiosignalConfig(), mode_map=mode_map)
    assert (cli_impl._weak_hold_evidence(bio, EVERY) == "") is holds


def test_a_cued_squeeze_with_a_mode_gives_no_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    _calibrate_synthetic_emg(tmp_path)
    monkeypatch.setattr(cli_impl, "_open", _synthetic)
    monkeypatch.setattr(fieldtest, "FieldTestSession", _FinishedSession)
    assert run_field_test(_cfg("synthetic:emg", blink=False), tmp_path) == OK
    assert "weak evidence" not in capsys.readouterr().out


# ---------------------------------------------------------------------------
# field-test-pool: files no session could have written, and mismatched inputs


def _edited(name: str, **changes: Any) -> dict[str, Any]:
    data = _result()
    _phase(data, name).update(changes)
    return data


def _repeated_phase() -> dict[str, Any]:
    data = _result()
    data["phases"].append(dict(data["phases"][0]))
    return data


@pytest.mark.parametrize(("data", "why"), [
    (_edited("gesture_double_blink", cues_total=7), "more scored cues than cues"),
    (_edited("rest", signal_s=119), "more usable than total signal"),
    (_edited("rest", counts={"double_blink": 2}), "phantom activations"),
    (_edited("rest", phantom_activations=1, counts={"blink": 1}), "phantom activations"),
    (_repeated_phase(), "duplicate phase name"),
], ids=["cues", "usable", "counts-without-phantom", "phantom-without-counts", "duplicate"])
def test_a_result_no_session_could_have_written_is_refused(
        data: dict[str, Any], why: str, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    assert run_field_test_pool([_write(tmp_path / "bad.json", data)]) == UNUSABLE
    captured = capsys.readouterr()
    assert "Cannot read" in captured.err and why in captured.err and captured.out == ""


def _real_session_payload() -> dict[str, Any]:
    """What a real session over a synthetic blink recording writes."""
    src = SyntheticSource("eog", seed=3, duration=90.0, mains_uv=0.0)
    for t in (16.0, 16.5, 56.0, 56.5, 61.0, 61.5):
        src.schedule_blink(t)
    pipeline, _parts, _ledger = cli_impl._build_pipeline(
        Config().biosignal, src, BLINK_ONLY, Path("."))
    phases = (
        fieldtest.Phase("rest", "rest", "", 40.0, False, workday_weight=1.0),
        fieldtest.Phase("gesture_double_blink", "blink", "", 45.0, True,
                        expected=(EventKind.DOUBLE_BLINK,), cues=8),
    )
    session = fieldtest.FieldTestSession(src, lambda: pipeline, protocol=phases)
    return fieldtest.report_to_dict(session.run())


def test_what_a_session_writes_still_pools_with_and_without_the_newer_fields(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    payload = _real_session_payload()
    assert _phase(payload, "rest")["phantom_activations"] > 0      # counts are exercised
    older = json.loads(json.dumps(payload))
    for phase in older["phases"]:
        del phase["phantom_exact_upper_per_hour"]
    files = [_write(tmp_path / "new.json", payload), _write(tmp_path / "old.json", older)]
    assert run_field_test_pool(files, as_json=True) == OK
    captured = capsys.readouterr()
    assert json.loads(captured.out)["sessions"] == 2
    assert "did not cue the same gestures" not in captured.err
    assert "pooled result" not in captured.err


def test_different_gesture_sets_are_pooled_with_a_warning(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    both = _result()
    both["phases"].append({**_phase(_result(), "gesture_double_blink"),
                           "name": "gesture_squeeze", "label": "gesture_squeeze"})
    files = [_write(tmp_path / "blink.json", _result()),
             _write(tmp_path / "both.json", both)]
    assert run_field_test_pool(files, as_json=True) == OK
    captured = capsys.readouterr()
    assert "did not cue the same gestures" in captured.err
    assert "gesture_squeeze" in captured.err and "blink.json" in captured.err
    assert json.loads(captured.out)["sessions"] == 2


def test_pooling_a_pooled_result_warns(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    files = [_write(tmp_path / "a.json", _result()),
             _write(tmp_path / "b.json", _result(phantoms=1))]
    assert run_field_test_pool(files, as_json=True) == OK
    pooled = _write(tmp_path / "pooled.json", capsys.readouterr().out)
    third = _write(tmp_path / "c.json", _result(usable_s=150))
    assert run_field_test_pool([pooled, third], as_json=True) == OK
    captured = capsys.readouterr()
    assert "pooled.json is itself a pooled result (2 sessions)" in captured.err
    assert json.loads(captured.out)["sessions"] == 3


# ---------------------------------------------------------------------------
# doctor, and the shortest --minutes the bench runbook quotes


@pytest.mark.parametrize(("spec", "expected"), [(THINKGEAR, False), ("myo:AA:BB", True)])
def test_doctor_mentions_squeeze_calibration_only_where_a_squeeze_can_apply(
        spec: str, expected: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(cli_impl, "_serial_ports", list)
    monkeypatch.setattr(cli_impl, "_brainflow_state", lambda: (False, ""))
    monkeypatch.setattr(cli_impl, "_self_check", lambda: (True, []))
    cli_impl.run_doctor(_cfg(spec), tmp_path)
    out = capsys.readouterr().out
    assert ("muscle-squeeze switch stays off without it" in out) is expected
    assert ("Muscle squeeze: not available on this source" in out) is not expected


def test_the_shortest_blink_only_test_is_five_and_a_half_minutes() -> None:
    with pytest.raises(ProtocolTooShort) as info:
        cli_impl._scaled_protocol(fieldtest, 5.0, BLINK_ONLY)
    assert info.value.minimum == pytest.approx(5.5)
