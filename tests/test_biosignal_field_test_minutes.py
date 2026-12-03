"""``field-test --minutes`` keeps the switch filter on every path (#888).

A short ``--minutes`` used to make scaling raise inside ``_scaled_protocol``; the fallback
returned ``None`` and the session ran the module's full default protocol: the standard
length, and gesture phases for switches that were off (squeeze, jaw clench). Now a length
the cues cannot fit is refused with the minimum, before any source is opened, and every
accepted length is the filtered protocol scaled.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from yazses.biosignal import cli_impl, fieldtest
from yazses.biosignal.calibration import CalibrationProfile, default_profile_path, save_profile
from yazses.biosignal.cli_impl import ProtocolTooShort, Switches, run_field_test
from yazses.biosignal.sources import SyntheticSource
from yazses.config import BiosignalConfig, Config

BLINK_ONLY = Switches(emg=False, double_blink=True, jaw_clench=False)


def _cfg() -> Config:
    cfg = Config()
    cfg.biosignal = dataclasses.replace(BiosignalConfig(), enabled=True,
                                        source="synthetic:eog", emg=False,
                                        double_blink=True, jaw_clench=False)
    return cfg


def _gestures(phases: Any) -> list[str]:
    return [p.name for p in phases if p.expects_intent]


def _minimum(switches: Switches = BLINK_ONLY) -> float:
    with pytest.raises(ProtocolTooShort) as info:
        cli_impl._scaled_protocol(fieldtest, 0.01, switches)
    return info.value.minimum


def test_the_minimum_is_where_the_gesture_phase_stops_counting() -> None:
    """The cues alone would fit from about 5.32 min (#888), but a session also refuses a
    phase under 30 s: the 45 s gesture phase of a 495 s protocol reaches that at 5.50."""
    expected = 30.0 / 45.0 * (450.0 + 45.0) / 60.0                     # 5.5 min
    minimum = _minimum()
    assert expected - 1e-9 <= minimum <= expected + 0.01
    assert minimum == pytest.approx(5.50)


@pytest.mark.parametrize("minutes", [1.5, 5.3, 5.35, 5.49])
def test_below_the_minimum_is_refused_naming_it(minutes: float) -> None:
    with pytest.raises(ProtocolTooShort) as info:
        cli_impl._scaled_protocol(fieldtest, minutes, BLINK_ONLY)
    assert f"--minutes {_minimum():.2f}" in str(info.value)


@pytest.mark.parametrize("minutes", ["minimum", 5.51, 10.0, 0.0])
def test_every_accepted_length_keeps_only_the_enabled_gestures(minutes: Any) -> None:
    value = _minimum() if minutes == "minimum" else float(minutes)
    phases, total, note = cli_impl._scaled_protocol(fieldtest, value, BLINK_ONLY)
    assert phases is not None
    assert _gestures(phases) == ["gesture_double_blink"]
    assert note == ""
    if value:
        assert total == pytest.approx(value * 60.0)


def test_the_minimum_depends_on_the_switches() -> None:
    every = Switches(emg=True, double_blink=True, jaw_clench=True)
    assert _minimum(every) > _minimum(BLINK_ONLY)


def _open_spy(opened: list[str]) -> Any:
    def _open(spec: str, realtime: bool = False) -> Any:
        opened.append(spec)
        return SyntheticSource("eog", seed=3, duration=4.0, mains_uv=0.0)
    return _open


def test_run_field_test_refuses_a_too_short_run_before_opening_the_source(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    opened: list[str] = []
    monkeypatch.setattr(cli_impl, "_open", _open_spy(opened))
    code = run_field_test(_cfg(), tmp_path, source="synthetic:eog", minutes=1.5, as_json=True)
    assert code == cli_impl.UNUSABLE
    assert opened == []
    err = capsys.readouterr().err
    assert "--minutes 1.5 is too short" in err and "--minutes 5.50" in err


def _squeeze_and_blink() -> Config:
    """Muscle and frontal channels (``synthetic:mixed``), so both switches have a source
    channel: on a muscle-only source the blink is not cued either (#889)."""
    cfg = _cfg()
    cfg.biosignal = dataclasses.replace(cfg.biosignal, source="synthetic:mixed", emg=True)
    return cfg


def _save_profile(data_dir: Path, **over: Any) -> None:
    src = SyntheticSource("mixed", seed=3, duration=4.0, mains_uv=0.0)
    fields: dict[str, Any] = dict(
        created_at=datetime.now(UTC).isoformat(), board_id="synthetic",
        channels=tuple(c.name for c in src.channels),
        channel_kinds=tuple(c.kind.value for c in src.channels), fs=float(src.fs),
        baseline_rms=10.0, noise_floor=5.0, mvc_rms=400.0, light_rms=80.0,
        phases=("relax", "squeeze_hard"))
    fields.update(over)
    save_profile(CalibrationProfile(**fields), default_profile_path(data_dir))


def _run_squeeze_and_blink(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, minutes: float,
) -> tuple[int, list[str], list[Any]]:
    """``(exit code, sources opened, protocols handed to a session)``."""
    opened: list[str] = []
    seen: list[Any] = []

    class Session:
        def __init__(self, source: Any, factory: Any, **kw: Any) -> None:
            seen.append(kw.get("protocol"))
            raise ValueError("stop here")

    def _open(spec: str, realtime: bool = False) -> Any:
        opened.append(spec)
        return SyntheticSource("mixed", seed=3, duration=4.0, mains_uv=0.0)

    monkeypatch.setattr(cli_impl, "_open", _open)
    monkeypatch.setattr(fieldtest, "FieldTestSession", Session)
    code = run_field_test(_squeeze_and_blink(), tmp_path, minutes=minutes, as_json=True)
    return code, opened, seen


@pytest.mark.parametrize("profile", [
    None,                                                       # never calibrated
    {"mvc_rms": None},                                          # no maximum contraction
    {"board_id": "bitalino"},                                   # made for another board
    {"created_at": "2001-01-01T00:00:00+00:00"},                # too old
])
@pytest.mark.parametrize("minutes", [5.5, 5.6])
def test_a_squeeze_the_calibration_rules_out_does_not_lengthen_the_minimum(
        profile: dict[str, Any] | None, minutes: float, monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if profile is not None:
        _save_profile(tmp_path, **profile)
    _code, opened, seen = _run_squeeze_and_blink(monkeypatch, tmp_path, minutes)
    err = capsys.readouterr().err
    assert "too short" not in err
    assert "Muscle squeeze: not cued, off without a usable calibration" in err
    assert opened == ["synthetic:mixed"] and len(seen) == 1
    assert _gestures(seen[0]) == ["gesture_double_blink"]
    assert sum(p.duration_s for p in seen[0]) == pytest.approx(minutes * 60.0)


@pytest.mark.parametrize(("calibrated", "minutes", "minimum"), [
    (False, 1.5, "5.50"),      # too short even without the squeeze: that minimum is named
    (False, 5.49, "5.50"),
    (True, 5.6, "6.00"),       # the squeeze will be cued, so its minimum still applies
    (True, 1.5, "6.00"),
])
def test_a_too_short_squeeze_run_is_still_refused_before_the_source_is_opened(
        calibrated: bool, minutes: float, minimum: str, monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    if calibrated:
        _save_profile(tmp_path)
    code, opened, seen = _run_squeeze_and_blink(monkeypatch, tmp_path, minutes)
    assert code == cli_impl.UNUSABLE
    assert opened == [] and seen == []
    assert f"--minutes {minimum}" in capsys.readouterr().err


def test_a_squeeze_only_run_that_is_too_short_is_refused_before_the_source_is_opened(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    cfg = _squeeze_and_blink()
    cfg.biosignal = dataclasses.replace(cfg.biosignal, double_blink=False)
    opened: list[str] = []
    monkeypatch.setattr(cli_impl, "_open", _open_spy(opened))
    code = run_field_test(cfg, tmp_path, minutes=1.0, as_json=True)
    assert code == cli_impl.UNUSABLE and opened == []


def test_run_field_test_hands_the_session_the_filtered_scaled_protocol(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[Any] = []

    class Session:
        def __init__(self, source: Any, factory: Any, **kw: Any) -> None:
            seen.append(kw.get("protocol"))
            raise ValueError("stop here")

    monkeypatch.setattr(cli_impl, "_open", _open_spy([]))
    monkeypatch.setattr(fieldtest, "FieldTestSession", Session)
    run_field_test(_cfg(), tmp_path, source="synthetic:eog", minutes=6.0, as_json=True)
    assert len(seen) == 1 and seen[0] is not None
    assert _gestures(seen[0]) == ["gesture_double_blink"]
    assert sum(p.duration_s for p in seen[0]) == pytest.approx(360.0)
