"""Command bodies for ``yazses biosignal ...`` and the daemon's adapter around the runner.

The thin Typer wrappers live in ``cli.py``; everything that does work lives here so it can
be called, and tested, without Typer. Each ``run_*`` function takes the loaded config and
the data directory, prints to stdout/stderr, and returns a process exit code (0 ok,
1 the check or procedure failed, 2 it could not be attempted: bad source, missing file).

Nothing in this module is imported until a ``biosignal`` command runs or the daemon finds
``[biosignal] enabled`` set, and every sibling import is inside the function that needs
it, so a default install pays nothing and a missing optional backend (BrainFlow) is a
printed reason, not a traceback.

What is stored locally, and what is not. A calibration profile holds thresholds derived
from your own signal (``calibration.save_profile``, mode 0600). The activation ledger
holds *aggregate counters only* -- sessions, active seconds, and activations and cancelled
activations per event kind -- never a sample, a timestamp or an event (``fprate``). No raw
signal is written by anything here.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import os
import random
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

OK = 0
FAILED = 1
UNUSABLE = 2

#: File name of the persisted activation counters, inside the platform data directory.
LEDGER_FILENAME = "biosignal_ledger.json"

#: Why ``monitor`` and ``field-test`` leave the squeeze out on an EEG-only source.
_NO_MUSCLE_CHANNEL = "not available on this source (it has no muscle channel)"

#: Wall seconds between status lines in ``monitor``.
DEFAULT_MONITOR_INTERVAL_S = 1.0

#: Seconds the synthetic demo in ``monitor`` repeats its scripted gestures over.
_DEMO_HORIZON_S = 300.0
_DEMO_PERIOD_S = 8.0


def _say(text: str = "") -> None:
    print(text, flush=True)


def _warn(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------
# Config -> a pipeline outside the daemon


@dataclass(frozen=True)
class Switches:
    """Which detectors a command runs: ``[biosignal]``, with per-command overrides."""

    emg: bool
    double_blink: bool
    jaw_clench: bool

    def names(self) -> str:
        on = [n for n, v in (("emg", self.emg), ("double_blink", self.double_blink),
                             ("jaw_clench", self.jaw_clench)) if v]
        return ", ".join(on) or "none"


def switches_from(bio: Any, emg: bool | None = None, blink: bool | None = None,
                  clench: bool | None = None) -> Switches:
    """``[biosignal]``'s detector flags, each replaced by an explicit command-line choice."""
    return Switches(
        emg=bool(bio.emg) if emg is None else emg,
        double_blink=bool(bio.double_blink) if blink is None else blink,
        jaw_clench=bool(bio.jaw_clench) if clench is None else clench,
    )


def source_spec(bio: Any, override: str = "") -> str:
    """The source spec to use: the command-line one, else ``[biosignal] source``."""
    return (override or str(bio.source or "")).strip()


def calibration_spec(bio: Any, spec: str = "") -> str:
    """The spec a saved calibration (and the count-unit thresholds) are judged against.

    The source actually being read (``spec``, which may be ``--source``). A ``file:``
    recording does not name the board it came from, so it keeps the configured source, as
    ``replay`` and ``evaluate`` do (they pass no ``spec``).
    """
    configured = str(getattr(bio, "source", "") or "")
    if not spec or _scheme(spec) == "file":
        return configured
    return spec


def profile_path(bio: Any, data_dir: Path) -> Path:
    """``[biosignal] calibration_file``, else the default profile in ``data_dir``."""
    from yazses.biosignal.calibration import default_profile_path

    named = str(bio.calibration_file or "").strip()
    return Path(named).expanduser() if named else default_profile_path(data_dir)


def _scheme(spec: str) -> str:
    return spec.partition(":")[0].strip().lower()


def squeeze_expected(spec: str) -> bool:
    """Whether the muscle-squeeze switch could apply to this source (so it needs a profile).

    False only for a source known to be EEG-only: a ``thinkgear:`` headset (one EEG forehead
    electrode, no muscle channel) and a BrainFlow board the table lists as EEG-only (a Muse).
    A 'mixed' board such as ``brainflow:-1``, a board the table does not list, a ``bitalino``,
    ``myo``, ``lsl`` or ``file`` source, a recording and a plain ``emg`` band all return
    True, so a missing calibration is still reasoned about.
    """
    scheme = _scheme(spec)
    if scheme == "thinkgear":
        return False
    if scheme != "brainflow":
        return True
    try:
        from yazses.biosignal.boards import preset_for

        preset = preset_for(spec)
    except Exception:
        return True
    return preset is None or str(preset.kind_hint).strip().lower() != "eeg"


def _reasons_from(result: Any) -> list[str] | None:
    """Plain-language problems out of whatever ``calibration.check_profile`` returned.

    ``[]`` means "no problem found"; ``None`` means the result could not be understood and
    the caller should use its own checks instead.
    """
    if result is None or result is True:
        return []
    if result is False:
        return ["the saved calibration does not fit this setup"]
    if isinstance(result, str):
        return [result.strip()] if result.strip() else []
    if isinstance(result, dict):
        ok = result.get("ok", result.get("usable"))
        items: Any = result.get("problems") or result.get("reasons") or result.get("issues")
        if items is None:
            text = str(result.get("reason") or result.get("message") or "").strip()
            return [] if ok or not text else [text]
        return _reasons_from(items)
    if isinstance(result, (list, tuple, set, frozenset)):
        out: list[str] = []
        for item in result:
            sub = _reasons_from(item)
            if sub is None:
                return None
            out.extend(sub)
        return out
    for flag in ("ok", "usable", "valid"):
        if getattr(result, flag, None) is True:
            return []
    for name in ("problems", "reasons", "issues"):
        items = getattr(result, name, None)
        if items:
            return _reasons_from(list(items))
    for name in ("reason", "message", "detail"):
        text = str(getattr(result, name, "") or "").strip()
        if text:
            return [text]
    return None


def calibration_problems(profile: Any, spec: str, now: datetime | None = None) -> list[str]:
    """What is wrong with a saved calibration for this source, in plain words (``[]`` if fine).

    Uses ``calibration.check_profile`` when this build has it, and otherwise (or if its
    answer cannot be read) the wrong-board and too-old checks. Never an amplitude.
    """
    from yazses.biosignal import calibration
    from yazses.biosignal.pipeline import board_id_from_spec

    when = now or datetime.now(UTC)
    board = board_id_from_spec(spec)
    check = getattr(calibration, "check_profile", None)
    if callable(check):
        try:
            import inspect

            params = inspect.signature(check).parameters
            offered = {"board_id": board, "board": board, "spec": spec, "source": spec,
                       "now": when}
            found = _reasons_from(check(profile, **{k: v for k, v in offered.items()
                                                    if k in params}))
        except Exception:
            log.debug("calibration.check_profile failed", exc_info=True)
            found = None
        if found is not None:
            return found
    if profile.board_id != board:
        return [f"the calibration was made for {profile.board_id!r}, not {board!r}; "
                "amplitudes do not carry over to another board or placement"]
    if calibration.profile_is_stale(profile, when):
        return [f"the calibration is old ({profile.created_at or 'unknown date'}): "
                "skin and electrode contact drift"]
    return []


def _open(spec: str, *, realtime: bool = False) -> Any:
    """``open_source`` with pacing asked of the sources that support it (never BrainFlow)."""
    from yazses.biosignal.sources import open_source

    kw: dict[str, Any] = {"realtime": True} if realtime and _scheme(spec) in (
        "synthetic", "file") else {}
    return open_source(spec, **kw)


def _build_pipeline(
    bio: Any, source: Any, switches: Switches, data_dir: Path,
    clock: Callable[[], float] | None = None, spec: str = "",
) -> tuple[Any, Any, Any]:
    """The same pipeline the daemon's runner builds, plus a ledger always attached.

    Returns ``(pipeline, parts, ledger)``. The daemon only keeps a ledger while the
    false-positive governor is on; ``monitor`` and ``replay`` exist to *measure* the rate,
    so they always have one, driven by ``clock`` (data time for a replay, so a recording
    replayed in one second is still measured per hour of recorded signal).

    ``spec`` is the source being read when a command may override ``[biosignal] source``
    (``monitor``, ``field-test``); the calibration is judged against it
    (:func:`calibration_spec`).
    """
    from yazses.biosignal.fprate import ActivationLedger
    from yazses.biosignal.pipeline import BiosignalPipeline, PartsRequest, build_parts

    mode_map = {str(k).lower(): v for k, v in dict(bio.mode_map or {}).items()}
    graded = not mode_map or "hard" in mode_map     # the runner's own rule
    parts = build_parts(PartsRequest(
        fs=float(source.fs),
        mains_hz=float(bio.mains_hz),
        double_blink=switches.double_blink,
        jaw_clench=switches.jaw_clench,
        emg=switches.emg,
        graded_emg=graded,
        max_cancelled_per_hour=0.0,
        calibration_file=str(profile_path(bio, data_dir)),
        channels=tuple(source.channels),
        source_spec=calibration_spec(bio, spec),
        calibration_max_age_days=float(getattr(bio, "calibration_max_age_days", 30.0)),
        min_event_confidence=float(getattr(bio, "min_event_confidence", 0.0)),
    ))
    ledger = ActivationLedger(clock) if clock is not None else ActivationLedger()
    parts.ledger = ledger
    return BiosignalPipeline(parts), parts, ledger


def format_event(event: Any) -> str:
    """One detection as a table row: time, kind, confidence, channel, squeeze level."""
    level = (event.detail or {}).get("level")
    extra = f"  level={getattr(level, 'value', level)}" if level is not None else ""
    channel = f"  ch={event.channel}" if event.channel else ""
    return f"{event.t:9.2f}s  {event.kind.value:<13}  conf={event.confidence:4.2f}{channel}{extra}"


def _pump(
    source: Any, pipeline: Any, on_result: Callable[[Any, Any], None], *,
    sim_clock: list[float] | None = None, max_seconds: float = 0.0,
    on_idle: Callable[[], None] | None = None,
) -> str:
    """Read a source to its end or the deadline, feeding the pipeline. Returns why it stopped.

    ``sim_clock[0]`` is set to the end of each block's data time before it is processed,
    for a ledger driven by recorded time. A source that cannot deliver (an unplugged
    board) ends the loop with its own reason rather than waiting for ever. ``on_idle`` runs
    on each read that returned no block, so a stall (which the guard flags only on an empty
    read) is shown while it is happening, not when data resumes.
    """
    deadline = time.monotonic() + max_seconds if max_seconds > 0 else None
    source.start()
    try:
        if getattr(source, "available", True) is False:
            return str(getattr(source, "last_error", "") or "the source is not available")
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                return "time limit reached"
            try:
                block = source.read()
            except EOFError:
                return "end of recording"
            if block is None:
                if getattr(source, "available", True) is False:
                    return str(getattr(source, "last_error", "") or "the source went away")
                if on_idle is not None:
                    on_idle()
                time.sleep(0.005)
                continue
            if sim_clock is not None:
                sim_clock[0] = float(block.t0) + float(block.duration)
            on_result(block, pipeline.process(block))
    finally:
        source.stop()


def _channel_table(report: Any, source: Any) -> list[str]:
    kinds = {c.name: c.kind.value for c in getattr(source, "channels", ())}
    rows = [f"  {'channel':<10} {'kind':<5} {'quality':<9} {'score':>5}  reasons"]
    for ch in report.channels:
        rows.append(f"  {ch.name:<10} {kinds.get(ch.name, '?'):<5} {ch.status.value:<9} "
                    f"{ch.score:5.2f}  {', '.join(ch.reasons) or '-'}")
    return rows


def _counts_table(counts: dict[Any, int]) -> list[str]:
    if not counts:
        return ["  (no detections)"]
    return [f"  {kind.value:<13} {n:>5}" for kind, n in sorted(
        counts.items(), key=lambda kv: kv[0].value)]


def integrity_lines(status: dict[str, Any] | None, *, recover_s: float | None = None) -> list[str]:
    """The stream-integrity gate in words, from the ``status["integrity"]`` shape.

    ``status`` is what ``BiosignalRunner.status()`` exposes under ``"integrity"`` (that is
    ``IntegrityReport.as_dict()``), so the monitor and the daemon status use the same keys
    and the same reason text (``IntegrityReport.reason()``). Empty while no violation has
    ever been seen. While the gate is closed, events are held: the lines say why and how
    much clean signal is still needed before it clears. After it has cleared, one line says so.
    """
    if not status:
        return []
    counts = status.get("violations") or {}
    total = sum(int(n) for n in counts.values()) if isinstance(counts, dict) else 0
    if not status.get("gate_closed"):
        if total == 0:
            return []
        return [f"  Stream integrity: cleared ({total} violation(s) so far). This gate no "
                "longer holds events."]
    if recover_s is None:
        from yazses.biosignal.integrity import RECOVER_S

        recover_s = RECOVER_S
    last = status.get("last_violation") or {}
    reason = f"{last.get('code', 'unknown')} ({last.get('detail', '')})"
    clean = max(float(status.get("clean_s") or 0.0), 0.0)
    to_go = max(recover_s - clean, 0.0)
    lines = [f"  Events HELD: the stream-integrity gate is closed. Reason: {reason}."]
    if status.get("stalled"):
        # "Usable": bytes may be arriving and all be rejected (a wrong baud rate).
        lines.append("    The stream has stalled: no usable samples are arriving, so nothing "
                     "clears until they do.")
    lines.append(f"    Cleared? not yet: {clean:.1f} of {recover_s:.1f} s of clean signal, "
                 f"{to_go:.1f} s to go.")
    return lines


# ---------------------------------------------------------------------------
# doctor


def _brainflow_state() -> tuple[bool, str]:
    import importlib.util
    from importlib import metadata

    if importlib.util.find_spec("brainflow") is None:
        return False, ""
    try:
        return True, metadata.version("brainflow")
    except metadata.PackageNotFoundError:
        return True, "unknown version"


def _serial_ports() -> list[str]:
    """Visible serial ports as ``device (description)``; pyserial when present, else a glob."""
    try:
        import importlib

        list_ports = importlib.import_module("serial.tools.list_ports")
        return [f"{p.device} ({p.description})" for p in list_ports.comports()]
    except Exception:  # no pyserial, or a platform it cannot enumerate: fall back
        import glob

        found: list[str] = []
        for pattern in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/cu.usbserial*", "/dev/cu.usbmodem*"):
            found.extend(sorted(glob.glob(pattern)))
        return found


def _self_check() -> tuple[bool, list[str]]:
    """Run scripted synthetic gestures through the real pipeline; no hardware, no files.

    Two blinks 0.5 s apart must come out as one double blink, and the signal-quality gate
    must not be BAD at the end. Proves the filters, quality monitor and blink detector
    import and agree with each other on this machine -- not that your electrodes work.
    """
    from yazses.biosignal.sources import SyntheticSource

    lines: list[str] = []
    # The blink pair is placed after the detectors' warm-up (2 s plus the filters' start-up).
    # A pair at 8 s was once missed because the band-pass ringing merged the two blinks into
    # one excursion; BlinkDetector now splits them, and 15 s keeps a wide margin.
    source = SyntheticSource("mixed", seed=1, duration=24.0, mains_hz=50.0)
    source.schedule_blink(15.0).schedule_blink(15.5)
    from types import SimpleNamespace

    bio = SimpleNamespace(mains_hz=50, mode_map={}, calibration_file="")
    pipeline, parts, _ledger = _build_pipeline(
        bio, source, Switches(emg=False, double_blink=True, jaw_clench=False), Path("."))
    kinds: list[str] = []

    def collect(_block: Any, result: Any) -> None:
        kinds.extend(e.kind.value for e in result.events)

    _pump(source, pipeline, collect)
    report = parts.quality.report if parts.quality is not None else None
    ok = True
    if "double_blink" in kinds:
        lines.append("  [OK]   scripted double blink detected")
    else:
        ok = False
        lines.append(f"  [FAIL] scripted double blink not detected (events: {kinds or 'none'})")
    if report is None:
        ok = False
        lines.append("  [FAIL] no signal-quality report")
    elif report.overall.value == "bad":
        ok = False
        lines.append("  [FAIL] clean synthetic signal judged BAD by the quality gate")
    else:
        lines.append(f"  [OK]   quality gate: {report.overall.value}")
    return ok, lines


def run_doctor(cfg: Any, data_dir: Path, *, boards: bool = False, source: str = "") -> int:
    """What this machine can do for a biosignal switch, and whether the code path is sound.

    Ends with one ``Verdict:`` line: ``ready``, or the single most important next step.
    """
    bio = cfg.biosignal
    spec = source_spec(bio, source)
    scheme = _scheme(spec)
    _say("YazSes biosignal doctor")
    _say(f"  [biosignal] enabled = {bio.enabled}   source = {spec or '(none)'}   "
         f"mains = {bio.mains_hz} Hz")
    sw = switches_from(bio)
    _say(f"  detectors: {sw.names()}")
    steps: list[str] = []           # next steps, most important first

    path = profile_path(bio, data_dir)
    from yazses.biosignal.calibration import load_profile, profile_is_stale

    profile = load_profile(path)
    squeeze_applies = sw.emg and squeeze_expected(spec)
    if sw.emg and not squeeze_applies:
        _say(f"  Muscle squeeze: {_NO_MUSCLE_CHANNEL}.")
    needs_squeeze = squeeze_applies and scheme not in ("", "synthetic")
    if profile is None:
        _say(f"  calibration: none at {path}  ->  run `yazses biosignal calibrate`"
             + ("  (the muscle-squeeze switch stays off without it)" if squeeze_applies else ""))
        if needs_squeeze:
            steps.append("run `yazses biosignal calibrate` (the muscle-squeeze switch stays "
                         "off without it)")
    else:
        problems = calibration_problems(profile, spec) if scheme else []
        stale = profile_is_stale(profile, datetime.now(UTC))
        _say(f"  calibration: {profile.summary()}" + ("  [STALE: recalibrate]" if stale else ""))
        for problem in problems:
            _say(f"  [--]   {problem}")
        if problems and scheme not in ("", "synthetic"):
            steps.append("run `yazses biosignal calibrate` again, because " + problems[0])

    _say()
    present, version = _brainflow_state()
    if present:
        _say(f"  [OK]   brainflow {version}")
    else:
        try:
            from yazses.system.remedy import install_hint

            hint = install_hint("emg-band")
        except Exception:
            hint = ""
        _say("  [--]   brainflow is not installed (only `synthetic` and `file:` sources work)"
             + (f". {hint}" if hint else ""))
        if scheme == "brainflow":
            steps.insert(0, "install BrainFlow, which the source needs" + (f": {hint}" if hint else ""))
    ports = _serial_ports()
    _say(f"  serial ports: {', '.join(ports) if ports else 'none visible'}")

    if present:
        from yazses.biosignal.sources import SYNTHETIC_BOARD_ID, describe_board

        ids: list[int] = [SYNTHETIC_BOARD_ID]
        if scheme == "brainflow":
            try:
                ids.append(int(spec.split(":")[1]))
            except (IndexError, ValueError):
                _warn(f"  [FAIL] source {spec!r} needs an integer board id")
                steps.insert(0, "write the source as brainflow:<board id>[:<port>] "
                                "(`yazses biosignal boards` lists the ids)")
        if boards:
            from brainflow.board_shim import BoardIds

            ids = sorted({int(b.value) for b in BoardIds})
        for board_id in dict.fromkeys(ids):
            for line in describe_board(board_id).format().splitlines():
                _say("  " + line)
        if not boards:
            _say("  (`yazses biosignal doctor --boards` lists every board BrainFlow knows)")

    from yazses.biosignal.boards import preset_for

    device = preset_for(spec) if ":" in spec and scheme in ("lsl", "thinkgear", "bitalino", "myo") else None
    if device is not None:
        _say(f"  source {spec!r}: {device.channels_hint}")
        _say(f"  [--]   this check does not open the device; yazses biosignal check-source {spec} does")
        steps.append(f"check the device itself: yazses biosignal check-source {spec}")
    elif spec and scheme not in ("synthetic", "file", "brainflow"):
        _warn(f"  [FAIL] unknown source {spec!r}; expected synthetic, file:<path>, "
              "brainflow:<board_id>[:<port>], lsl:, thinkgear:, bitalino: or myo:")
        steps.insert(0, "fix the source: synthetic, file:<path>, brainflow:<board id>[:<port>], "
                        "lsl:, thinkgear:, bitalino: or myo:")

    _say()
    _say("Self-check (synthetic signal through the real pipeline; your source is not opened):")
    try:
        ok, lines = _self_check()
    except Exception as exc:
        _say(f"  [FAIL] {type(exc).__name__}: {exc}")
        _say(_doctor_verdict(bio, spec, ["the built-in self-check could not run on this "
                                         "machine; the error above is what to report"]))
        return FAILED
    for line in lines:
        _say(line)
    if not ok:
        steps.insert(0, "the built-in self-check failed on this machine; the lines above "
                        "say which part, and that is what to report")
    _say()
    _say(_doctor_verdict(bio, spec, steps))
    return OK if ok else FAILED


def _doctor_verdict(bio: Any, spec: str, steps: list[str]) -> str:
    """The last line of ``doctor``: ready, or the one thing to do next."""
    if steps:
        return f"Verdict: not ready yet. Next step: {steps[0]}."
    if not spec:
        return ("Verdict: pick a source first. Try `yazses biosignal monitor --source "
                "synthetic` with no hardware, or see `yazses biosignal boards` for a board.")
    if not bio.enabled:
        return ("Verdict: ready. Nothing is switched on yet; to use it, set "
                "[biosignal] enabled = true and run `yazses restart`.")
    return ("Verdict: ready. To see how often it fires by mistake in your own day, run "
            "`yazses biosignal field-test`.")


# ---------------------------------------------------------------------------
# calibrate


def run_calibrate(
    cfg: Any, data_dir: Path, *, source: str = "", blink: bool | None = None,
    clench: bool | None = None, yes: bool = False,
) -> int:
    """Guided calibration on the configured source; saves the profile on success."""
    from yazses.biosignal.calibration import (
        CalibrationPhase,
        CalibrationSession,
        save_profile,
    )
    from yazses.biosignal.types import SignalKind

    bio = cfg.biosignal
    spec = source_spec(bio, source)
    if not spec:
        _warn("No source. Set [biosignal] source or pass --source (see `yazses biosignal doctor`).")
        return UNUSABLE
    if _scheme(spec) == "synthetic":
        _warn("The synthetic source makes no deliberate gestures, so there is nothing to "
              "calibrate on. Use a board, or `file:<recording>` of a calibration session.")
        return UNUSABLE
    try:
        src = _open(spec)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot open source {spec!r}: {exc}")
        return UNUSABLE
    # A source that judges its own signal (ThinkGear, ADR-v2-155) is read through the same
    # guard the daemon, monitor and field-test use, and a block it does not trust -- or that
    # the stream-integrity gate holds -- never reaches the profile (#887). Every other
    # source is read exactly as before.
    from yazses.biosignal import source_gates

    judged = source_gates.needs_source_health(src, spec)
    if judged:
        src = source_gates.guard_source(src, spec)
    src.start()
    try:
        if getattr(src, "available", True) is False or not src.channels or not src.fs:
            _warn(f"Source {spec!r} is not available: "
                  f"{getattr(src, 'last_error', '') or 'no channels reported'}")
            return UNUSABLE
        kinds = {c.kind for c in src.channels}
        want_blink = bool(bio.double_blink) if blink is None else blink
        want_clench = bool(bio.jaw_clench) if clench is None else clench
        have_blink = bool(kinds & {SignalKind.EOG, SignalKind.EEG})
        have_clench = bool(kinds & {SignalKind.EEG, SignalKind.EMG})
        if want_blink and not have_blink:
            _warn("Skipping the blink step: no EEG/EOG channel on this source.")
        if want_clench and not have_clench:
            _warn("Skipping the jaw-clench step: no EEG/EMG channel on this source.")
        from yazses.biosignal.pipeline import board_id_from_spec

        try:
            session = CalibrationSession(
                board_id_from_spec(spec), src.channels, float(src.fs),
                include_squeeze=bool(bio.emg) and SignalKind.EMG in kinds,
                include_blink=want_blink and have_blink,
                include_clench=want_clench and have_clench,
            )
        except ValueError as exc:
            _warn(f"Cannot calibrate this source: {exc}")
            return UNUSABLE

        steps = " -> ".join(p.value for p in session.phases)
        _say(f"Calibrating on {spec}: {steps}. Nothing is typed or sent; only thresholds derived "
             "from your own signal are saved, in a file only you can read.")
        if not yes:
            try:
                input("Electrodes in place and relaxed? Press Enter to start (Ctrl-C cancels): ")
            except (EOFError, KeyboardInterrupt):
                _warn("\nNot started.")
                return UNUSABLE

        shown = ""
        last_pct = -1
        held = False                    # the current stretch of reads is untrusted
        try:
            while not session.finished:
                prompt = session.prompt()
                if prompt != shown:
                    p = session.progress()
                    _say(f"\n[{min(p.phase_index + 1, p.phase_count)}/{p.phase_count}] {prompt}")
                    shown = prompt
                try:
                    block = src.read()
                except EOFError:
                    session.abort()
                    _warn("The recording ended before the calibration was complete.")
                    return FAILED
                distrust = _distrust(src, block) if judged and block is not None else ""
                if distrust and not held:
                    _say(f"\n  ! Not using this signal ({distrust}); waiting for the device "
                         "to trust it again.")
                if block is not None:
                    held = bool(distrust)
                issue = (session.feed_untrusted(block, distrust) if distrust
                         else session.feed(block))
                if block is None:
                    time.sleep(0.005)
                elif sys.stdout.isatty():          # a redrawn percentage is noise in a log
                    pct = int(session.progress().phase_fraction * 100)
                    if pct != last_pct:
                        last_pct = pct
                        sys.stdout.write(f"\r  {pct:3d}%")
                        sys.stdout.flush()
                if issue is not None:
                    _say(f"\n  ! {issue.message}")
                    shown = ""          # the prompt now leads with the retry reason
        except KeyboardInterrupt:
            session.abort()
            _warn("\nCancelled; nothing was saved.")
            return FAILED
    finally:
        src.stop()

    if session.phase is not CalibrationPhase.DONE:
        issue = session.last_issue
        _warn(f"\nCalibration failed ({session.phase.value})"
              + (f": {issue.message}" if issue is not None else "."))
        if session.excluded_s > 0:
            _warn(f"Left out {session.excluded_s:.1f} s of samples the source did not trust.")
        return FAILED
    profile = session.result()
    if session.excluded_s > 0:
        _say(f"\nLeft out {session.excluded_s:.1f} s of samples the source did not trust.")
    path = profile_path(bio, data_dir)
    try:
        save_profile(profile, path)
    except OSError as exc:
        _warn(f"\nCalibrated, but the profile could not be saved to {path}: {exc}")
        return FAILED
    _say(f"\nDone. {profile.summary()}\nSaved to {path}")
    _say("Restart the daemon to use it (`yazses restart`), and check the rate you actually get "
         "with `yazses biosignal report`.")
    return OK


def _distrust(guard: Any, block: Any) -> str:
    """Why ``block`` must not be used, or ``""`` when the guarded source trusts it.

    No verdict (unknown provenance) and a closed stream-integrity gate both distrust it:
    fail closed, as :class:`source_gates.SourceHealthGate` does for events.
    """
    try:
        health = guard.health_for(block)
        closed = bool(guard.gate_closed_for(block))
    except Exception:
        log.debug("source health lookup failed during calibration", exc_info=True)
        return "the source health could not be read"
    if health is None:
        return "no source-health verdict for this read"
    if getattr(health, "trusted", False) is not True:
        reason = getattr(health, "reason", None)
        code = str(getattr(reason, "value", reason) or "untrusted")
        try:
            text = str(reason.describe()) if reason is not None else ""
        except Exception:
            text = ""
        return f"{code}: {text}" if text else code
    if closed:
        return "stream integrity: " + (str(guard.report.reason()) or "gate closed")
    return ""


# ---------------------------------------------------------------------------
# monitor


def _script_demo(source: Any) -> None:
    """Queue a repeating run of scripted gestures on a synthetic source (the demo signal)."""
    t = 4.0
    while t < _DEMO_HORIZON_S:
        source.schedule_blink(t).schedule_blink(t + 0.5)
        source.schedule_clench(t + 3.0, 1.0)
        source.schedule_squeeze(t + 5.0, 1.5)
        t += _DEMO_PERIOD_S


#: How many recent events ``monitor`` lists.
_RECENT_N = 5


def recent_events_of(owner: Any, n: int = _RECENT_N) -> list[Any] | None:
    """``owner.recent_events(n)`` as a list, or ``None`` when it has none (or it fails)."""
    fn = getattr(owner, "recent_events", None)
    if not callable(fn):
        return None
    try:
        return list(fn(n))
    except Exception:
        log.debug("recent_events failed", exc_info=True)
        return None


def describe_recent(entry: Any, now: float | None = None) -> str:
    """One recent event in words: its kind, how long ago, accepted or dropped, and why."""
    def get(*names: str) -> Any:
        for name in names:
            value = entry.get(name) if isinstance(entry, dict) else getattr(entry, name, None)
            if value is not None:
                return value
        return None

    kind = get("kind")
    kind = getattr(kind, "value", kind) or "event"
    age = get("age_s", "age")
    if age is None and get("t") is not None and now is not None:
        age = now - float(get("t"))
    outcome = get("accepted", "outcome", "verdict", "status")
    if isinstance(outcome, str):
        accepted = outcome.strip().lower() in ("accepted", "ok", "passed", "fired")
    else:
        accepted = bool(outcome) if outcome is not None else True
    reason = str(get("reason", "why") or "").strip()
    text = f"{kind}, " + (f"{float(age):.0f} s ago, " if age is not None else "") + (
        "accepted" if accepted else "dropped")
    return text + (f" ({reason})" if reason and not accepted else "")


#: What ``monitor`` says when the waveform gate's state changes.
_WAVEFORM_LINES = {
    "warm-up": "  Events HELD: waveform warm-up (the signal-quality gate is still checking "
               "the signal; no fault found so far).",
    "failure": "  Events HELD: waveform quality failure (the signal-quality gate judged the "
               "waveform bad).",
    "": "  Waveform quality: no longer holding events.",
}


def _only_settling(report: Any) -> bool:
    """True when a quality report holds events only because it has not finished checking:
    it is collecting its first window, or counting the clean checks that follow. Any fault
    code, on the latest judgement or on a bad one earlier in the same block, makes it
    False."""
    from yazses.biosignal.quality import QualityStatus, Reason

    found: set[str] = set()
    if report.overall is QualityStatus.BAD:
        for channel in report.channels:
            found.update(channel.reasons)
    worst = report.worst_since_last_update
    if worst is not None and worst.status is QualityStatus.BAD:
        found.update(worst.reasons)
    waiting = {Reason.WARMING_UP, Reason.RECOVERING}
    # Neither of the other two is a fault by itself.
    return bool(found & waiting) and found <= waiting | {
        Reason.TOO_FEW_CHANNELS, Reason.ABSOLUTE_SKIPPED}


def double_blink_rate_line(ledger: Any) -> str:
    """The monitor's double-blink rate, from the ``double_blink`` kind alone.

    ``Measured:`` counts every activation, single blinks included, so the false-trigger rate
    of the double-blink switch is read here instead. Active time is the ledger's, as above.
    """
    from yazses.biosignal.fprate import kind_rate_line
    from yazses.biosignal.types import EventKind

    activations = ledger.counts_by_kind().get(EventKind.DOUBLE_BLINK, (0, 0))[0]
    return kind_rate_line("Double-blink rate", activations, ledger.total_stats().active_seconds)


def run_monitor(
    cfg: Any, data_dir: Path, *, source: str = "", seconds: float = 0.0,
    interval: float = DEFAULT_MONITOR_INTERVAL_S, emg: bool | None = None,
    blink: bool | None = None, clench: bool | None = None,
) -> int:
    """Live signal quality and detections until Ctrl-C (or ``seconds``)."""
    from yazses.biosignal.fprate import summary
    from yazses.biosignal.quality import Reason, explain

    bio = cfg.biosignal
    spec = source_spec(bio, source)
    if not spec:
        _warn("No source. Set [biosignal] source, or try `yazses biosignal monitor "
              "--source synthetic`.")
        return UNUSABLE
    try:
        src = _open(spec, realtime=True)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot open source {spec!r}: {exc}")
        return UNUSABLE
    demo = _scheme(spec) == "synthetic" and hasattr(src, "schedule_blink")
    if demo:
        _script_demo(src)
    sw = switches_from(bio, emg, blink, clench)

    # Streaming sources only know their channels once started; build after start.
    src.start()
    if getattr(src, "available", True) is False or not src.fs:
        _warn(f"Source {spec!r} is not available: {getattr(src, 'last_error', '') or 'no data'}")
        src.stop()
        return UNUSABLE
    # The same guarded source and event gate the daemon builds (source_gates, ADR-v2-155):
    # the stream-integrity guard (arrival-rate check for live hardware only; synthetic and
    # file sources are paced by the harness) and, for a source that reports its own health
    # (ThinkGear), its per-block veto. The pipeline reads ``parts.quality`` on every block,
    # so setting it here, before the first block, is enough.
    from yazses.biosignal import source_gates

    guard = source_gates.guard_source(src, spec)
    pipeline, parts, ledger = _build_pipeline(bio, src, sw, data_dir, spec=spec)
    parts.quality = source_gates.compose_quality_gate(guard, parts.quality, spec)
    shows_health = source_gates.needs_source_health(src, spec)
    _say(f"Monitoring {spec}  (declared fs {src.fs:g} Hz, not a measurement; "
         f"{len(src.channels)} channels; detectors: "
         f"{sw.names()}).  Ctrl-C to stop."
         + ("  Demo gestures are scripted every 8 s." if demo else ""))
    if sw.emg and parts.detectors is not None:
        if not squeeze_expected(spec):
            _say(f"  Muscle squeeze: {_NO_MUSCLE_CHANNEL}.")
        elif not any(type(d).__name__.startswith(("Emg", "GradedEmg")) for d in parts.detectors):
            _say("  Muscle squeeze: off until you calibrate (`yazses biosignal calibrate`).")
    for name, blocked in _cannot_fire(dataclasses.replace(sw, emg=False), parts, src).items():
        _say(f"  {_SWITCH_LABELS[name]}: cannot fire here, {blocked}. Zero detections from it "
             "say nothing about false triggers.")

    counts: dict[Any, int] = {}
    started = time.monotonic()
    state: dict[str, Any] = {"next": started + max(interval, 0.1), "overall": "", "blocks": 0,
                             "dropped": 0, "shown": "", "integrity": (False, 0),
                             "health": None, "waveform": "", "usable": False}
    # What the pipeline did with each event, newest last. Used unless the pipeline can list
    # its own recent events itself.
    local_recent: list[tuple[float, str, bool, str]] = []

    def recent_lines() -> list[str]:
        own = recent_events_of(pipeline)
        if own is not None:
            return [describe_recent(e, time.monotonic()) for e in own]
        now = time.monotonic()
        return [describe_recent({"kind": k, "age_s": now - t, "accepted": ok, "reason": why_},
                                now) for t, k, ok, why_ in local_recent[-_RECENT_N:]][::-1]

    def check_integrity() -> None:
        # Print the gate's state when it changes: closed, or a new violation, or cleared.
        integ = guard.report.as_dict()
        key = (bool(integ["gate_closed"]), sum(int(n) for n in integ["violations"].values()))
        if key != state["integrity"]:
            state["integrity"] = key
            for line in integrity_lines(integ):
                _say(line)

    def say_source_health(health: Any) -> None:
        # Print the source's own verdict when it changes: a reason code and its plain
        # meaning, never a value from the signal, a port or an address.
        key = None if health is None else (bool(health.trusted), health.reason.value)
        if key == state["health"]:
            return
        state["health"] = key
        if health is None:
            _say("  Source health: events HELD (unknown provenance)")
        elif health.trusted:
            _say("  Source health: trusted")
        else:
            category = getattr(health.reason, "category", None)
            kind = f" [{category()}]" if callable(category) else ""
            _say(f"  Source health: events HELD ({health.reason.value}: "
                 f"{health.reason.describe()}){kind}")

    def on_idle() -> None:
        check_integrity()
        # A read can carry bytes and no sample (every packet rejected, as at a wrong baud
        # rate), so no block carries its verdict. ``None``: nothing has been judged yet.
        health = getattr(guard, "last_health", None) if shows_health else None
        if health is not None:
            say_source_health(health)

    def on_result(block: Any, result: Any) -> None:
        state["blocks"] += 1
        check_integrity()
        if shows_health:
            say_source_health(guard.health_for(block))
        for event in result.events:
            counts[event.kind] = counts.get(event.kind, 0) + 1
            _say("  " + format_event(event))
            local_recent.append((time.monotonic(), event.kind.value, True, ""))
        dropped = int(getattr(result.status, "dropped", 0) or 0)
        if dropped > state["dropped"]:
            why_ = str(getattr(result.status, "reason", "") or
                       "the signal was not clean enough to trust it")
            local_recent.extend([(time.monotonic(), "an event", False, why_)]
                                * min(dropped - state["dropped"], _RECENT_N))
        state["dropped"] = dropped
        del local_recent[:-50]
        report = parts.quality.report if parts.quality is not None else None
        now = time.monotonic()
        if report is not None and report.overall.value != state["overall"]:
            state["overall"] = report.overall.value
            _say(f"\n  Signal quality: {report.overall.value}")
            for row in _channel_table(report, src):
                _say(row)
            for line in explain(report)[:6]:
                _say(f"  - {line}")
            _say()
        # The third gate, said apart from the other two: the waveform itself.
        held = (getattr(report, "suppress_events", False) is True
                or getattr(report, "bad_during_update", False) is True)
        # Display only: the pipeline holds events the same way during the warm-up.
        said = state["waveform"]
        if not held:
            state["usable"] = True
            saying = ""
        elif (said != "failure" and _only_settling(report)
              and (said == "warm-up" or not state["usable"]
                   or Reason.WARMING_UP in getattr(report, "reasons", ()))):
            saying = "warm-up"
        else:
            saying = "failure"
        if saying != said:
            state["waveform"] = saying
            _say(_WAVEFORM_LINES[saying])
        if now >= state["next"]:
            state["next"] = now + max(interval, 0.1)
            st = result.status
            _say(f"{now - started:7.1f}s  quality {st.quality:<8} events {st.accepted:>3} "
                 f"dropped {st.dropped:>3}  rate {st.rate_per_hour:6.1f}/h"
                 + ("  SUSPENDED: " + st.reason if st.suspended else "")
                 + ("  [squeeze held]" if st.squeeze_active else ""))
            lines = recent_lines()
            if lines and "|".join(lines) != state["shown"]:
                state["shown"] = "|".join(lines)
                _say("  recent: " + "; ".join(lines[:_RECENT_N]))

    try:
        why = _pump(guard, pipeline, on_result, max_seconds=seconds, on_idle=on_idle)
    except KeyboardInterrupt:
        why = "stopped"
    _say(f"\nStopped ({why}) after {time.monotonic() - started:.1f} s, {state['blocks']} blocks.")
    if guard.gate_closed:
        _say("Events were still held by the stream-integrity gate when the run stopped.")
        for line in integrity_lines(guard.report.as_dict()):
            _say(line)
    _say("Detections:")
    for row in _counts_table(counts):
        _say(row)
    tail = recent_lines()
    if tail:
        _say("Most recent events (newest first):")
        for line in tail[:_RECENT_N]:
            _say(f"  {line}")
    _say("Measured: " + summary(ledger, with_note=True))
    _say(double_blink_rate_line(ledger))
    return FAILED if why not in ("stopped", "time limit reached", "end of recording") else OK


# ---------------------------------------------------------------------------
# replay


def run_replay(
    cfg: Any, data_dir: Path, path: str, *, emg: bool | None = None,
    blink: bool | None = None, clench: bool | None = None, as_json: bool = False,
) -> int:
    """Run a recording through the pipeline; print each detection and the false-positive summary.

    The recording is processed as fast as possible, but the ledger runs on *recording time*,
    so the per-hour rate is per hour of recorded signal. A recording has no "undo", so the
    cancelled count is zero here by construction: judge the activation rate, and treat any
    activation you did not mean to make as a false positive by reading the list.
    """
    from yazses.biosignal.fprate import summary

    bio = cfg.biosignal
    try:
        src = _open(f"file:{path}")
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot replay {path!r}: {exc}")
        return UNUSABLE
    sw = switches_from(bio, emg, blink, clench)
    sim = [0.0]
    pipeline, parts, ledger = _build_pipeline(bio, src, sw, data_dir, clock=lambda: sim[0])
    rows: list[Any] = []
    counts: dict[Any, int] = {}
    if not as_json:
        _say(f"Replaying {path}  ({src.duration:.1f} s, fs {src.fs:g} Hz, "
             f"{len(src.channels)} channels; detectors: {sw.names()})")
        if sw.jaw_clench:
            _say("  Note: no speech signal in a recording, so the jaw-clench speech guard is "
                 "off; clenches during talking will count.")

    def on_result(block: Any, result: Any) -> None:
        for event in result.events:
            rows.append(event)
            counts[event.kind] = counts.get(event.kind, 0) + 1
            if not as_json:
                _say("  " + format_event(event))

    why = _pump(src, pipeline, on_result, sim_clock=sim)
    ledger.stop()
    stats = ledger.total_stats()
    report = parts.quality.report if parts.quality is not None else None
    if as_json:
        _say(json.dumps({
            "path": path,
            "duration_s": round(float(src.duration), 3),
            "detectors": sw.names(),
            "quality": report.overall.value if report is not None else "unknown",
            "events": [{"t": round(e.t, 3), "kind": e.kind.value,
                        "confidence": round(e.confidence, 3), "channel": e.channel}
                       for e in rows],
            "counts": {k.value: n for k, n in counts.items()},
            "activations": stats.activations,
            "active_seconds": round(stats.active_seconds, 1),
            "activations_per_hour": round(stats.per_hour, 2),
        }, indent=2))
        return OK if why == "end of recording" else FAILED
    _say(f"\nDone ({why}).  Detections:")
    for row in _counts_table(counts):
        _say(row)
    if report is not None:
        _say(f"Signal quality at the end: {report.overall.value}")
    _say("False-positive summary: " + summary(ledger, with_note=True))
    if stats.active_seconds <= 0 and src.duration > 0:
        _say("  (The quality gate kept the detectors closed for the whole recording.)")
    return OK if why == "end of recording" else FAILED


# ---------------------------------------------------------------------------
# the persisted activation counters (aggregate only)


def ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / LEDGER_FILENAME


def _read_ledger_dict(path: Path) -> dict[str, Any]:
    """The stored counters, or ``{}`` when absent or unreadable. Never raises."""
    try:
        if not path.is_file() or path.stat().st_size > (1 << 20):
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def load_ledger(data_dir: Path) -> Any:
    """The stored counters as an :class:`ActivationLedger` (zero when there is no file)."""
    from yazses.biosignal.fprate import ActivationLedger

    return ActivationLedger.from_dict(_read_ledger_dict(ledger_path(data_dir)))


def _add_counts(a: Any, b: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for src in (a, b):
        if isinstance(src, dict):
            for key, value in src.items():
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    out[str(key)] = out.get(str(key), 0) + value
    return out


def persist_session_ledger(ledger: Any, data_dir: Path) -> None:
    """Add this session's counters to the stored totals. Atomic, owner-only, never raises.

    ``ledger`` is a session ledger that started empty, so ``to_dict`` is this session's
    counts alone and the merge is a plain sum with whatever the file already holds. Old
    totals are passed through ``from_dict`` first, which drops anything corrupt and clamps
    cancelled counts to the activations they belong to.
    """
    from yazses.biosignal.fprate import ActivationLedger

    path = ledger_path(data_dir)
    tmp = ""
    try:
        ledger.stop()
        new: dict[str, Any] = ledger.to_dict()
        old: dict[str, Any] = ActivationLedger.from_dict(_read_ledger_dict(path)).to_dict()
        merged = {
            "schema": new.get("schema", old.get("schema", 1)),
            "sessions": int(old.get("sessions", 0)) + int(new.get("sessions", 0)),
            "active_seconds": int(old.get("active_seconds", 0)) + int(new.get("active_seconds", 0)),
            "activations": _add_counts(old.get("activations"), new.get("activations")),
            "cancelled": _add_counts(old.get("cancelled"), new.get("cancelled")),
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".biosignal-ledger-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(merged, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        tmp = ""
    except Exception:
        log.warning("Could not save the biosignal activation counters.", exc_info=True)
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


# ---------------------------------------------------------------------------
# report


def run_report(cfg: Any, data_dir: Path, *, as_json: bool = False) -> int:
    """Your own measured activation and cancel rate, from the local counters."""
    from yazses.biosignal.fprate import PROXY_NOTE, summary

    path = ledger_path(data_dir)
    ledger = load_ledger(data_dir)
    stats = ledger.total_stats()
    budget = float(cfg.biosignal.max_cancelled_per_hour)
    low, high = stats.wilson_interval()
    if as_json:
        by_kind = ledger.counts_by_kind()
        _say(json.dumps({
            "sessions": ledger.sessions,
            "active_seconds": round(stats.active_seconds, 1),
            "activations": stats.activations,
            "cancelled": stats.cancelled,
            "activations_per_hour": round(stats.per_hour, 2),
            "cancelled_per_hour": round(stats.cancelled_per_hour, 2),
            "cancelled_fraction_ci95": [round(low, 3), round(high, 3)] if stats.activations else None,
            "note": PROXY_NOTE,
            "budget_cancelled_per_hour": budget,
            "by_kind": {k.value: {"activations": a, "cancelled": c}
                        for k, (a, c) in by_kind.items()},
        }, indent=2))
        return OK
    if stats.activations == 0 and stats.active_seconds <= 0:
        _say(f"No biosignal activations recorded yet ({path}).")
        _say("Counters are kept by the daemon while `[biosignal] enabled` is on; nothing is "
             "collected otherwise.")
        return OK
    _say("Biosignal switch, measured on you:")
    _say(f"  {summary(ledger, with_note=True)}")
    _say(f"  sessions: {ledger.sessions}")
    if stats.activations:
        _say(f"  cancelled share of activations: {stats.cancelled / stats.activations:.0%} "
             f"(95% Wilson interval {low:.0%}-{high:.0%}, n={stats.activations})"
             + ("  -- few activations, so the interval is wide" if stats.activations < 30 else ""))
    by_kind = ledger.counts_by_kind()
    if by_kind:
        _say(f"  {'event':<13} {'activations':>11} {'cancelled':>9}")
        for kind, (acts, canc) in sorted(by_kind.items(), key=lambda kv: kv[0].value):
            _say(f"  {kind.value:<13} {acts:>11} {canc:>9}")
    if budget > 0:
        verdict = "within" if stats.cancelled_per_hour <= budget else "OVER"
        _say(f"  cancelled per hour: {stats.cancelled_per_hour:.1f} "
             f"({verdict} your budget of {budget:g}; [biosignal] max_cancelled_per_hour)")
    _say("  Here a cancel is a spoken \"undo\" within a few seconds of a switch activation; "
         "a keyboard undo is not seen, so the true rate is at least this high.")
    return OK


# ---------------------------------------------------------------------------
# shared helpers for record / evaluate: a scripted synthetic session and its truth

#: Gestures start after the detectors' baselines settle (see ``_self_check``).
_SESSION_WARMUP_S = 15.0
#: Shortest scripted session: warm-up plus one full gesture cycle.
MIN_SCRIPTED_SECONDS = 30.0
#: A blink pair this close together (seconds) is one double blink in the truth.
_DOUBLE_BLINK_GAP_S = 1.0
_MAX_TRUTH_BYTES = 5 << 20
_SESSION_FILE_SUFFIXES = (".csv", ".npz")


def _synthetic_session(spec: str, seconds: float, seed: int, mains_hz: float) -> Any:
    """A finite synthetic source for ``synthetic[:kind]`` with a seeded, scripted gesture list.

    Each cycle (about 8-10 s, the gap drawn from ``seed``) holds a blink pair, a jaw clench
    and a muscle squeeze, but only the ones the montage can show: a blink needs an EEG/EOG
    channel, a clench an EEG/EMG channel, a squeeze an EMG channel. The scripted events are
    the ground truth (``SyntheticSource.ground_truth``).
    """
    from yazses.biosignal.sources import open_source
    from yazses.biosignal.types import SignalKind

    src: Any = open_source(spec, duration=float(seconds), seed=int(seed), mains_hz=float(mains_hz))
    kinds = {c.kind for c in src.channels}
    eyes = bool(kinds & {SignalKind.EOG, SignalKind.EEG})
    jaw = bool(kinds & {SignalKind.EEG, SignalKind.EMG})
    muscle = SignalKind.EMG in kinds
    rng = random.Random(int(seed))
    t = _SESSION_WARMUP_S
    while t + 7.5 < seconds - 2.0:
        if eyes:
            src.schedule_blink(t).schedule_blink(t + 0.5)
        if jaw:
            src.schedule_clench(t + 3.0, 1.0)
        if muscle:
            src.schedule_squeeze(t + 5.0, 1.5)
        t += 8.0 + rng.uniform(0.0, 2.0)
    return src


def _detector_kinds(parts: Any) -> set[Any]:
    """The event kinds the built detectors can report (a missing calibration drops squeeze)."""
    from yazses.biosignal.types import EventKind

    kinds: set[Any] = set()
    for det in parts.detectors or ():
        name = type(det).__name__
        if name == "BlinkDetector":
            kinds.add(EventKind.DOUBLE_BLINK)
        elif name == "JawClenchDetector":
            kinds.add(EventKind.JAW_CLENCH)
        elif name.startswith(("Emg", "GradedEmg")):
            kinds.update({EventKind.SQUEEZE_ON, EventKind.SQUEEZE_OFF})
    return kinds


def _switch_truth(raw: Any, kinds: set[Any]) -> list[Any]:
    """Generator truth as switch-level events: a blink pair becomes one DOUBLE_BLINK.

    ``SyntheticSource.ground_truth`` lists single blinks; the switch reports a double blink
    at the second one. Lone blinks are not switch events and are dropped. Everything else
    passes through, kept only if its kind is in ``kinds``.
    """
    from yazses.biosignal.types import BioEvent, EventKind

    out: list[Any] = []
    blinks = sorted(e.t for e in raw if e.kind is EventKind.BLINK)
    if EventKind.DOUBLE_BLINK in kinds:
        i = 0
        while i + 1 < len(blinks):
            if blinks[i + 1] - blinks[i] <= _DOUBLE_BLINK_GAP_S:
                out.append(BioEvent(EventKind.DOUBLE_BLINK, blinks[i + 1]))
                i += 2
            else:
                i += 1
    out.extend(e for e in raw if e.kind is not EventKind.BLINK and e.kind in kinds)
    return sorted(out, key=lambda e: e.t)


def _truth_to_json(events: Any) -> str:
    return json.dumps({"events": [{"kind": e.kind.value, "t": round(float(e.t), 4)}
                                  for e in events]}, indent=2)


def load_truth(path: Path) -> list[Any]:
    """Labelled events from a JSON file: ``[{"kind": "double_blink", "t": 12.3}, ...]``.

    Also accepts ``{"events": [...]}`` (what ``record --truth-out`` writes). ``kind`` is an
    ``EventKind`` value (blink, double_blink, jaw_clench, squeeze_on, squeeze_off); ``t`` is
    seconds on the recording's clock. Raises ``ValueError`` naming the first bad entry.
    """
    from yazses.biosignal.types import BioEvent, EventKind

    if path.stat().st_size > _MAX_TRUTH_BYTES:
        raise ValueError(f"{path}: truth file is larger than {_MAX_TRUTH_BYTES >> 20} MB")
    raw = json.loads(path.read_text(encoding="utf-8"))
    items = raw.get("events") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError(f"{path}: expected a list of events or {{\"events\": [...]}}")
    valid = ", ".join(k.value for k in EventKind)
    out: list[Any] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(f"{path}: event {i} is not an object")
        try:
            kind = EventKind(str(item.get("kind", "")).strip().lower())
        except ValueError:
            raise ValueError(f"{path}: event {i} has unknown kind {item.get('kind')!r} "
                             f"(expected one of: {valid})") from None
        t = item.get("t")
        if isinstance(t, bool) or not isinstance(t, int | float) or t < 0 or t != t:
            raise ValueError(f"{path}: event {i} needs a non-negative number for 't'")
        out.append(BioEvent(kind, float(t)))
    return sorted(out, key=lambda e: e.t)


def _jsonable(obj: Any) -> Any:
    """Plain JSON data from dataclasses, enums, tuples and NaN/inf floats."""
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, dict):
        return {str(getattr(k, "value", k)): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple | set | frozenset):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, float):
        return obj if obj == obj and obj not in (float("inf"), float("-inf")) else None
    if isinstance(obj, str | int | bool) or obj is None:
        return obj
    for attr in ("to_dict", "as_dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            return _jsonable(fn())
    return str(obj)


# ---------------------------------------------------------------------------
# record


def run_record(
    cfg: Any, data_dir: Path, *, source: str = "", seconds: float = 30.0, out: str = "",
    force: bool = False, seed: int = 0, truth_out: str = "", as_json: bool = False,
) -> int:
    """Write ``seconds`` of a source to a local CSV/``.npz`` file you can ``replay`` later.

    Recorded in *signal* time, so a synthetic or file source finishes at once and a board
    takes as long as the recording. The file is raw signal -- sensitive, biometric-adjacent
    data -- so it is owner-only (mode 0600), never overwritten without ``force``, and never
    sent anywhere. Ctrl-C stops early and keeps what was captured.
    """
    from yazses.biosignal.sources import RecordingTap

    bio = cfg.biosignal
    spec = source_spec(bio, source)
    if not spec:
        _warn("No source. Set [biosignal] source or pass --source "
              "(try `--source synthetic`; see `yazses biosignal doctor`).")
        return UNUSABLE
    if not out.strip():
        _warn("No output file. Pass --out <file>.csv or --out <file>.npz.")
        return UNUSABLE
    path = Path(out).expanduser()
    if path.suffix.lower() not in _SESSION_FILE_SUFFIXES:
        _warn(f"Use a .csv or .npz file name (got {path.name!r}); `replay` reads those.")
        return UNUSABLE
    truth_path = Path(truth_out).expanduser() if truth_out.strip() else None
    for target in (path, truth_path):
        if target is not None and os.path.lexists(target) and not force:
            _warn(f"{target} already exists; not overwriting. Pass --force to replace it, "
                  "or choose another --out.")
            return UNUSABLE
        if target is not None and os.path.lexists(target) and not target.is_file():
            _warn(f"{target} exists and is not a regular file.")
            return UNUSABLE
    if truth_path is not None and _scheme(spec) != "synthetic":
        _warn("--truth-out only applies to a synthetic source (the generator knows what it "
              "scripted); ignoring it.")
        truth_path = None

    try:
        if _scheme(spec) == "synthetic":
            if seconds < MIN_SCRIPTED_SECONDS:
                _warn(f"Under {MIN_SCRIPTED_SECONDS:g} s a synthetic recording holds no "
                      "scripted gestures (the detectors need a warm-up first).")
            src = _synthetic_session(spec, seconds, seed, float(bio.mains_hz))
        else:
            src = _open(spec)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot open source {spec!r}: {exc}")
        return UNUSABLE

    _warn("WARNING: a recording is raw biosignal data -- sensitive, biometric-adjacent "
          "information about you.\n         It is written only to the file below (owner-only, "
          "mode 0600). Keep it local; do not attach it to a public issue.")
    tap = RecordingTap(src, path)
    recorded = 0.0
    blocks = 0
    last_len = 0.0
    why = "time reached"
    wall_deadline = time.monotonic() + seconds * 2.0 + 15.0
    tap.start()
    try:
        if getattr(src, "available", True) is False or not tap.fs:
            _warn(f"Source {spec!r} is not available: "
                  f"{getattr(src, 'last_error', '') or 'no data'}")
            return UNUSABLE
        if not as_json:
            _say(f"Recording {spec} for {seconds:g} s to {path}  (Ctrl-C stops early, keeps the file)")
        # Blocks do not divide the length evenly (and floats add up inexactly), so reaching
        # the end of a source within half a block of the asked length is "time reached".
        slack = 1e-6
        while recorded < seconds - slack:
            if time.monotonic() > wall_deadline:
                why = "the source delivered too little data"
                break
            try:
                block = tap.read()
            except EOFError:
                why = "time reached" if recorded >= seconds - max(slack, last_len / 2) \
                    else "end of source"
                break
            if block is None:
                if getattr(src, "available", True) is False:
                    why = str(getattr(src, "last_error", "") or "the source went away")
                    break
                time.sleep(0.005)
                continue
            blocks += 1
            last_len = float(block.duration)
            recorded += last_len
    except KeyboardInterrupt:
        why = "stopped early"
    finally:
        tap.stop()

    try:
        size = path.stat().st_size
        os.chmod(path, 0o600)
    except OSError:
        size = 0
    if size <= 0:
        _warn(f"Nothing was written to {path} ({why}).")
        return FAILED
    if truth_path is not None:
        from yazses.biosignal.types import EventKind

        truth = _switch_truth(src.ground_truth(), set(EventKind))
        fd = os.open(truth_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(_truth_to_json(truth) + "\n")
        os.chmod(truth_path, 0o600)
    result = {
        "path": str(path), "bytes": size, "seconds": round(recorded, 2), "blocks": blocks,
        "fs": float(tap.fs), "channels": [c.name for c in tap.channels],
        "stopped": why, "mode": "0600",
        "truth": str(truth_path) if truth_path is not None else None,
    }
    if as_json:
        _say(json.dumps(result, indent=2))
    else:
        _say(f"Saved {recorded:.1f} s ({size / 1024:.0f} KiB, {len(tap.channels)} channels "
             f"at {tap.fs:g} Hz) to {path}  [mode 0600]  ({why}).")
        if truth_path is not None:
            _say(f"Scripted gestures written to {truth_path}.")
        _say(f"Next: `yazses biosignal replay {path}`")
    return OK


# ---------------------------------------------------------------------------
# evaluate


def run_evaluate(
    cfg: Any, data_dir: Path, *, source: str = "synthetic:mixed", seconds: float = 120.0,
    seed: int = 0, file: str = "", truth: str = "", tolerance: float = 0.3,
    emg: bool | None = None, blink: bool | None = None, clench: bool | None = None,
    as_json: bool = False,
) -> int:
    """Score the detectors against known events: precision, recall, latency, false alarms/hour.

    By default a seeded synthetic recording with scripted gestures (so the answer is the
    same every run and needs no hardware); with ``file`` + ``truth`` a recording you labelled
    yourself. Every detector is on unless you turn it off, because the point is to test
    them, not your config; the muscle-squeeze switch still needs a calibration profile
    and is reported as not evaluated without one. Synthetic numbers show the code works,
    not how well it will work on your skin.
    """
    try:
        from yazses.biosignal import evaluate as ev
    except ImportError:
        _warn("The evaluation module is not available in this build.")
        return UNUSABLE

    bio = cfg.biosignal
    if file:
        try:
            src = _open(f"file:{file}")
        except (ValueError, FileNotFoundError, ImportError) as exc:
            _warn(f"Cannot read {file!r}: {exc}")
            return UNUSABLE
        # An EDF+ file's annotations / an XDF marker stream are labels already; an explicit
        # --truth file still wins.
        embedded = list(src.ground_truth()) if hasattr(src, "ground_truth") else []
        if not truth and not embedded:
            _warn("A recording needs its labels: pass --truth <events.json> "
                  '(e.g. [{"kind": "double_blink", "t": 12.3}]), or use an EDF+/XDF file '
                  "that carries annotations. "
                  "`yazses biosignal record --source synthetic --truth-out` writes an example.")
            return UNUSABLE
        if truth:
            try:
                labelled = load_truth(Path(truth).expanduser())
            except (OSError, ValueError) as exc:
                _warn(f"Cannot read the truth file: {exc}")
                return UNUSABLE
        else:
            labelled = embedded
        label = f"file {file}"
        duration = float(src.duration)
    else:
        spec = (source or "synthetic:mixed").strip()
        if _scheme(spec) != "synthetic":
            _warn("`evaluate` scores a synthetic source (it knows what it scripted) or a "
                  "labelled recording: use --source synthetic[:emg|eeg|eog|mixed], or "
                  "--file <recording> --truth <events.json>.")
            return UNUSABLE
        if seconds < MIN_SCRIPTED_SECONDS:
            _warn(f"--seconds must be at least {MIN_SCRIPTED_SECONDS:g} (warm-up plus one "
                  "gesture cycle).")
            return UNUSABLE
        try:
            src = _synthetic_session(spec, seconds, seed, float(bio.mains_hz))
        except ValueError as exc:
            _warn(f"Cannot open source {spec!r}: {exc}")
            return UNUSABLE
        labelled = list(src.ground_truth())
        label = f"{spec} (seed {seed})"
        duration = float(seconds)

    sw = Switches(emg=True if emg is None else emg,
                  double_blink=True if blink is None else blink,
                  jaw_clench=True if clench is None else clench)
    sim = [0.0]
    pipeline, parts, _ledger = _build_pipeline(bio, src, sw, data_dir, clock=lambda: sim[0])
    active = _detector_kinds(parts)
    notes: list[str] = []
    if sw.emg and not any(k.value.startswith("squeeze") for k in active):
        notes.append("muscle squeeze not evaluated: no calibration profile "
                     "(`yazses biosignal calibrate`)")
    if file:
        truth_events = [e for e in labelled if e.kind in active]
        dropped = len(labelled) - len(truth_events)
        if dropped:
            notes.append(f"{dropped} labelled event(s) skipped: no active detector for their kind")
    else:
        truth_events = _switch_truth(labelled, active)
    if not active:
        _warn("No detector is active, nothing to evaluate.")
        return UNUSABLE

    try:
        report = ev.evaluate(src, pipeline, truth_events, tolerance_s=float(tolerance))
    except (ValueError, OSError) as exc:
        _warn(f"Evaluation failed: {exc}")
        return FAILED

    kinds = sorted(k.value for k in active)
    if as_json:
        _say(json.dumps({
            "source": label, "seconds": round(duration, 1), "seed": None if file else seed,
            "detectors": kinds, "tolerance_s": tolerance, "truth_events": len(truth_events),
            "notes": notes, "report": ev.report_to_dict(report),
        }, indent=2))
        return OK
    _say(f"Evaluating {label}: {duration:.0f} s, {len(truth_events)} known events, "
         f"detectors: {', '.join(kinds)}, tolerance {tolerance:g} s")
    for note in notes:
        _say(f"  note: {note}")
    _say()
    _say(ev.format_report(report))
    if not file:
        _say("\nMeasure it on your own signal with `yazses biosignal replay` and `report`.")
    return OK


# ---------------------------------------------------------------------------
# profile / profile-clear


def run_profile_show(cfg: Any, data_dir: Path, *, as_json: bool = False) -> int:
    """The saved calibration profile's identity and age. Never an amplitude or threshold."""
    from yazses.biosignal.calibration import load_profile, profile_is_stale

    path = profile_path(cfg.biosignal, data_dir)
    exists = path.is_file()
    profile = load_profile(path) if exists else None
    stale = profile_is_stale(profile, datetime.now(UTC)) if profile is not None else None
    if as_json:
        _say(json.dumps({
            "path": str(path), "exists": exists, "readable": profile is not None,
            "stale": stale,
            "board_id": profile.board_id if profile else None,
            "channels": list(profile.channels) if profile else None,
            "fs": profile.fs if profile else None,
            "created_at": profile.created_at if profile else None,
            "phases": list(profile.phases) if profile else None,
        }, indent=2))
        return OK
    if not exists:
        _say(f"No calibration profile at {path}.")
        _say("Run `yazses biosignal calibrate`; until you do, the muscle-squeeze switch stays off.")
        return OK
    if profile is None:
        _say(f"A file exists at {path} but it is not a usable profile (damaged, or written by "
             "a different version).")
        _say("Run `yazses biosignal calibrate` to replace it, or `yazses biosignal profile-clear`.")
        return OK
    _say(f"Calibration profile ({path}):")
    _say(f"  {profile.summary()}")
    if stale:
        _say("  STALE: older than the reuse limit; recalibrate with `yazses biosignal calibrate`.")
    _say("  (Amplitudes and thresholds are not printed; they describe your body.)")
    return OK


def run_profile_clear(cfg: Any, data_dir: Path, *, yes: bool = False) -> int:
    """Delete the saved calibration profile after a confirmation (``yes`` skips it)."""
    path = profile_path(cfg.biosignal, data_dir)
    if not path.is_file():
        _say(f"No calibration profile at {path}; nothing to clear.")
        return OK
    if not yes:
        try:
            answer = input(f"Delete the calibration profile at {path}?\n"
                           "The muscle-squeeze switch stays off until you recalibrate. [y/N] ")
        except (EOFError, KeyboardInterrupt):
            _warn("\nNot deleted (no answer; use --yes in a script).")
            return UNUSABLE
        if answer.strip().lower() not in ("y", "yes"):
            _say("Kept.")
            return OK
    try:
        path.unlink()
    except OSError as exc:
        _warn(f"Could not delete {path}: {exc}")
        return FAILED
    _say(f"Deleted {path}. Restart the daemon (`yazses restart`) to drop it from a running session.")
    return OK


# ---------------------------------------------------------------------------
# boards


def run_check_source(
    cfg: Any, *, source: str = "", seconds: float = 5.0, as_json: bool = False,
) -> int:
    """Drive one source for a few seconds and check it keeps the source contract.

    For whoever is bringing up a new device or driver: lifecycle, declared channels and
    rate, block shapes, timestamps, gaps and rate accuracy (``biosignal/conformance.py``).
    It opens the device for ``seconds`` -- which is why it is not part of ``doctor``.
    Exit 0 when every clause passes, 1 when one fails, 2 when the source cannot be built.
    """
    from yazses.biosignal.conformance import check_source

    spec = (source or str(getattr(cfg.biosignal, "source", "") or "") or "synthetic").strip()
    if not (seconds > 0 and seconds <= 600):
        _warn("--seconds must be between 0 and 600.")
        return UNUSABLE
    try:
        src = _open(spec, realtime=True)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot open source {spec!r}: {exc}")
        return UNUSABLE
    report = check_source(src, seconds=float(seconds))
    # A source that judges its own signal also says what it saw (ThinkGear, ADR-v2-155).
    # Information only: the exit code stays the conformance verdict.
    health = _protocol_health(src)
    if as_json:
        payload: dict[str, Any] = {
            "source": spec, "passed": report.passed, "blocks": report.blocks,
            "samples": report.samples, "stream_s": round(report.stream_s, 3),
            "clauses": [{"clause": c.clause, "status": c.status, "detail": c.detail}
                        for c in report.clauses],
        }
        if health is not None:
            payload["source_health"] = health.as_dict()
        _say(json.dumps(payload, indent=2))
    else:
        _say(report.format())
        if health is not None:
            _say()
            for line in health.lines():
                _say(line)
    return OK if report.passed else FAILED


def _protocol_health(source: Any) -> Any:
    """``source.protocol_health()`` when the source type offers it, else ``None``."""
    if not callable(getattr(type(source), "protocol_health", None)):
        return None
    try:
        return source.protocol_health()
    except Exception as exc:
        _warn(f"The source-health summary could not be read ({type(exc).__name__}).")
        return None


def run_boards(*, as_json: bool = False) -> int:
    """The boards the switches are known to work with, and the source spec for each."""
    import textwrap

    rows: list[dict[str, Any]] = []
    from yazses.biosignal.boards import known_boards

    for b in known_boards():
        needs_port = bool(getattr(b, "serial_required", False))
        spec = b.source_spec("<port>" if needs_port else "") if hasattr(b, "source_spec") else ""
        rows.append({
            "name": str(getattr(b, "name", "")),
            "board_id": getattr(b, "board_id", None),
            "source": spec,
            "signals": str(getattr(b, "kind_hint", "") or ""),
            "channels": str(getattr(b, "channels_hint", "") or ""),
            "serial_port_required": needs_port,
            "notes": str(getattr(b, "notes", "") or ""),
        })
    heading = "Boards known to work"
    if as_json:
        _say(json.dumps({"boards": rows, "brainflow_installed": _brainflow_state()[0]}, indent=2))
        return OK
    if not rows:
        _say("No board list available: BrainFlow is not installed.")
        try:
            from yazses.system.remedy import install_hint

            hint = install_hint("emg-band")
        except Exception:
            hint = ""
        if hint:
            _say(f"  {hint}")
        _say("`synthetic` and `file:<recording>` sources work without it.")
        return OK
    _say(f"{heading} (BrainFlow id in brackets):\n")
    for r in rows:
        ident = f" [{r['board_id']}]" if r["board_id"] is not None else ""
        _say(f"  {r['name']}{ident}")
        facts = [f"source: {r['source']}" if r["source"] else "source: (not a [biosignal] source)"]
        if r["signals"]:
            facts.append(f"signals: {r['signals']}")
        if r["channels"]:
            facts.append(r["channels"])
        _say("    " + "; ".join(facts))
        if r["notes"]:
            for line in textwrap.wrap(r["notes"], 88):
                _say("    " + line)
        _say()
    _say("A board's channels and rate: `yazses biosignal doctor --source brainflow:<id>`; "
         "everything BrainFlow supports: `yazses biosignal doctor --boards`.")
    return OK


# ---------------------------------------------------------------------------
# field-test


_DURATION_FIELDS = ("duration_s", "seconds", "duration")


class ProtocolTooShort(ValueError):
    """``--minutes`` asks for a test shorter than the gesture cues can fit in.

    ``minimum`` is the shortest accepted ``--minutes`` value for the same switches.
    """

    def __init__(self, minutes: float, minimum: float) -> None:
        super().__init__(
            f"--minutes {minutes:g} is too short: every gesture phase must still fit its "
            f"cues, each followed by its full response window, and last long enough to "
            f"count. The shortest test for these switches and this --cues is "
            f"--minutes {minimum:.2f} (or 0 for the standard length).")
        self.minutes = minutes
        self.minimum = minimum


def _cue_floor(phase: Any, duration: float) -> float:
    """The smallest factor ``duration`` can be multiplied by and still fit the phase's cues
    (``Phase.__post_init__``: ``(duration - lead_in) / cues >= response_window``); 0 for a
    phase without cues."""
    cues = getattr(phase, "cues", 0)
    if not isinstance(cues, int) or cues <= 0 or duration <= 0:
        return 0.0
    lead = float(getattr(phase, "lead_in_s", 0.0) or 0.0)
    window = float(getattr(phase, "response_window_s", 0.0) or 0.0)
    return (lead + cues * window) / duration


def _scaled_protocol(fieldtest: Any, minutes: float, switches: Any = None,
                     cues: int | None = None) -> tuple[Any, float, str]:
    """The default protocol stretched or shrunk to ``minutes`` (0 = as designed).

    Returns ``(protocol or None, total_seconds, note)``. ``None`` means "use the module's
    own default" and is returned only when no switch filter applies, so the filter is never
    dropped on the way; ``note`` is non-empty when the length could not be changed.

    ``switches`` limits the deliberate-gesture phases to the detectors that are on: a switch
    that is off can never fire, and cueing it would count misses against a feature the user
    did not enable (dragging the verdict toward "do not enable" for no reason). ``cues``
    is the number of cues per gesture phase (``None`` = the module's default).

    Raises :class:`ProtocolTooShort` when ``minutes`` would squeeze a gesture phase below
    what its cues need, or below the usable signal a session requires of every phase. It
    used to fall back to the full, unfiltered default protocol there (#888), silently
    running the standard length and cueing switches that were off.
    """
    kwargs: dict[str, Any] = {}
    if switches is not None:
        kwargs["switches"] = tuple(
            name for name, on in (("squeeze", switches.emg),
                                  ("double_blink", switches.double_blink),
                                  ("jaw_clench", switches.jaw_clench)) if on)
    if cues is not None:
        kwargs["cues"] = cues
    try:
        phases = list(fieldtest.default_protocol(**kwargs))
    except TypeError:
        kwargs = {}                       # an older fieldtest without the `switches` argument
        phases = list(fieldtest.default_protocol())
    except Exception:
        return None, 0.0, ""

    def length(phase: Any) -> float:
        for name in _DURATION_FIELDS:
            value = getattr(phase, name, None)
            if isinstance(value, (int, float)) and value > 0:
                return float(value)
        return 0.0

    total = sum(length(p) for p in phases)
    if minutes <= 0 or total <= 0:
        # Hand the session the protocol built for these switches, not its own default.
        return (phases if kwargs else None), total, ""
    factor = minutes * 60.0 / total
    # FieldTestSession refuses a phase shorter than the usable signal it must collect.
    min_phase = float(getattr(fieldtest, "DEFAULT_MIN_PHASE_S", 0.0))
    lengths = [length(p) for p in phases if length(p) > 0]
    floor = max([_cue_floor(p, length(p)) for p in phases]
                + [min_phase / n for n in lengths], default=0.0)

    def fits(scale: float) -> bool:
        return scale >= floor and all(n * scale >= min_phase for n in lengths)

    # Rounded up to the 0.01 min the message names, so the value it names is accepted.
    minimum = math.ceil(floor * total / 60.0 * 100.0 - 1e-9) / 100.0
    while not fits(minimum * 60.0 / total):
        minimum = round(minimum + 0.01, 2)
    if not fits(factor):
        raise ProtocolTooShort(minutes, minimum)
    try:
        scaled = []
        for phase in phases:
            name = next(n for n in _DURATION_FIELDS if isinstance(getattr(phase, n, None),
                                                                   (int, float)))
            scaled.append(dataclasses.replace(phase, **{name: getattr(phase, name) * factor}))
        return scaled, total * factor, ""
    except ValueError as exc:
        # Within float rounding of the floor a phase can still refuse: the same answer.
        raise ProtocolTooShort(minutes, max(minimum, round(minutes + 0.01, 2))) from exc
    except Exception:
        # Keep the switch filter even when the length cannot be changed.
        return (phases if kwargs else None), total, (
            "The length of this test could not be changed; running the standard one.")


def _squeeze_blocker(parts: Any, source: Any) -> str:
    """Why the built pipeline can never report a squeeze on this source, or ``""``."""
    from yazses.biosignal.types import SignalKind

    if not any(c.kind is SignalKind.EMG for c in getattr(source, "channels", ())):
        return _NO_MUSCLE_CHANNEL
    if not any(type(d).__name__.startswith(("Emg", "GradedEmg")) for d in parts.detectors):
        return "off without a usable calibration (run `yazses biosignal calibrate`)"
    return ""


_SWITCH_LABELS = {"emg": "Muscle squeeze", "double_blink": "Double blink",
                  "jaw_clench": "Jaw clench"}


def _artifact_blocker(parts: Any, source: Any, kind: type[Any], reads: str) -> str:
    """Why the built blink or jaw-clench detector (``kind``) can never fire on this source,
    or ``""``. Asks the detector which channels it would read; changes nothing about that."""
    detector = next((d for d in parts.detectors if isinstance(d, kind)), None)
    if detector is None:
        return "its detector could not be built for this source (the log says why)"
    channels = tuple(getattr(source, "channels", ()))
    if channels and not detector.readable_channels(channels):
        return (f"its detector reads only {reads}, and this source has none "
                f"(it has {', '.join(c.name for c in channels)})")
    return ""


def _cannot_fire(switches: Any, parts: Any, source: Any) -> dict[str, str]:
    """Each switch that is on but can never fire with this pipeline and source, with why."""
    from yazses.biosignal import artifacts

    found: dict[str, str] = {}
    if switches.emg:
        found["emg"] = _squeeze_blocker(parts, source)
    if switches.double_blink:
        found["double_blink"] = _artifact_blocker(
            parts, source, artifacts.BlinkDetector,
            "an EOG channel or one named " + ", ".join(artifacts.DEFAULT_BLINK_CHANNELS))
    if switches.jaw_clench:
        found["jaw_clench"] = _artifact_blocker(
            parts, source, artifacts.JawClenchDetector,
            "channels named " + ", ".join(artifacts.DEFAULT_JAW_CHANNELS))
    return {name: why for name, why in found.items() if why}


def _weak_hold_evidence(bio: Any, switches: Any) -> str:
    """A warning when no cued gesture can open a microphone hold with the user's mapping,
    or ``""``. Only a squeeze whose ``mode_map`` names a mode opens one; a blink or a clench
    is a one-shot command (``intent_map``). Mirrors the runner's reading of both maps."""
    from yazses.biosignal.pipeline import DEFAULT_INTENT_MAP
    from yazses.biosignal.runner import DEFAULT_MODE_MAP

    if _nothing_to_test(switches):
        return ""
    mode_map = {str(k).lower(): str(v) for k, v in dict(bio.mode_map or {}).items()}
    mapped: list[str] = []
    if switches.emg:
        # Without a "hard" entry the plain detector is built, which only ever says "on".
        levels = ("light", "hard", "on") if not mode_map or "hard" in mode_map else ("on",)
        effective = mode_map or DEFAULT_MODE_MAP
        if any((effective.get(level) or effective.get("on") or "").strip().lower()
               in ("command", "full_text") for level in levels):
            return ""
        mapped.append("squeeze -> no microphone mode")
    intents = {str(k).lower(): str(v or "").strip()
               for k, v in (dict(bio.intent_map or {}) or DEFAULT_INTENT_MAP).items()}
    for name in ("double_blink", "jaw_clench"):
        if getattr(switches, name):
            phrase = intents.get(name, "")
            mapped.append(f'{name} -> one-shot "{phrase}"' if phrase else f"{name} -> nothing")
    return ("Stuck microphone: no gesture cued here can open a microphone hold with your "
            f"mapping ({'; '.join(mapped)}), so a zero stuck-microphone count on this setup "
            "is weak evidence. Only a squeeze mapped to a mode in [biosignal] mode_map opens one.")


def _nothing_to_test(switches: Any) -> bool:
    return not (switches.emg or switches.double_blink or switches.jaw_clench)


def _profile_rules_out_squeeze(bio: Any, spec: str, data_dir: Path) -> bool:
    """True when the saved calibration alone means the pipeline will build no squeeze
    detector: none usable, no maximum contraction, another board, or too old. Reads only
    the profile file, so it can be asked before the source is opened. False says nothing:
    the source's channels and rate can still rule the squeeze out."""
    from yazses.biosignal.calibration import load_profile, profile_is_stale
    from yazses.biosignal.pipeline import DEFAULT_CALIBRATION_MAX_AGE_DAYS, board_id_from_spec

    profile = load_profile(profile_path(bio, data_dir))
    if profile is None or profile.mvc_rms is None:
        return True
    board = board_id_from_spec(calibration_spec(bio, spec))
    if board and profile.board_id != board:
        return True
    age = float(getattr(bio, "calibration_max_age_days", DEFAULT_CALIBRATION_MAX_AGE_DAYS))
    if not age > 0:
        age = DEFAULT_CALIBRATION_MAX_AGE_DAYS
    return profile_is_stale(profile, datetime.now(UTC), age)


_NOTHING_TO_TEST = ("No enabled switch can fire on this source, so there is nothing to test. "
                    "Fix what is named above, or turn on a [biosignal] switch this source "
                    "can drive.")


def run_field_test(
    cfg: Any, data_dir: Path, *, source: str = "", minutes: float = 0.0,
    cues: int | None = None, as_json: bool = False, out: str = "",
) -> int:
    """A guided session of ordinary activity, then the phantom activations per hour for each.

    The prompts tell you what to do (sit still, talk, chew, type, look around). Whatever a
    switch fires on while you do nothing meant for it is a false activation; the report
    gives those as a rate per hour of each activity. Only those counts are reported or
    saved -- never the signal, never an amplitude. Nothing is typed or acted on.

    ``cues`` is the number of cues per gesture phase. A switch that is on in the config but
    cannot fire here (a squeeze without a muscle channel or calibration, a blink or jaw
    clench on channels its detector does not read) is not cued, and the reason is printed:
    cues nobody can hit would count against the switch, and its silence would read as quiet.
    """
    from yazses.biosignal import fieldtest
    bio = cfg.biosignal
    spec = source_spec(bio, source)
    if not spec:
        _warn("No source. Set [biosignal] source, or try `yazses biosignal field-test "
              "--source synthetic`.")
        return UNUSABLE
    out_path = Path(out).expanduser() if out.strip() else None
    if out_path is not None and os.path.lexists(out_path):
        _warn(f"{out_path} already exists; not overwriting. Choose another --out.")
        return UNUSABLE
    if cues is not None and not fieldtest.MIN_CUES <= cues <= fieldtest.MAX_CUES:
        _warn(f"--cues must be between {fieldtest.MIN_CUES} and {fieldtest.MAX_CUES}.")
        return UNUSABLE
    narrate = _warn if as_json else _say          # keep stdout pure JSON when asked
    sw = switches_from(bio)
    # An EEG-only source is known from its spec, so its squeeze is left out before the
    # length is judged (and `emg = true`, the shipped default, costs a headset user nothing).
    if sw.emg and not squeeze_expected(spec):
        sw = dataclasses.replace(sw, emg=False)
        narrate(f"Muscle squeeze: not cued, {_NO_MUSCLE_CHANNEL}.")
        if _nothing_to_test(sw):
            _warn(_NOTHING_TO_TEST)
            return UNUSABLE
    # Judged before the source is opened: a length the cues cannot fit is refused with the
    # minimum, never replaced by the standard protocol (#888).
    too_short: ProtocolTooShort | None = None    # accepted only if the squeeze is left out
    try:
        protocol, total, note = _scaled_protocol(fieldtest, minutes, sw, cues)
    except ProtocolTooShort as exc:
        # A squeeze the saved calibration already rules out will not be cued, so it does
        # not set the minimum: judge the length without it, still before the source.
        rest = dataclasses.replace(sw, emg=False)
        if not (sw.emg and not _nothing_to_test(rest)
                and _profile_rules_out_squeeze(bio, spec, data_dir)):
            _warn(str(exc))
            return UNUSABLE
        try:
            protocol, total, note = _scaled_protocol(fieldtest, minutes, rest, cues)
        except ProtocolTooShort as shorter:
            _warn(str(shorter))
            return UNUSABLE
        too_short = exc
    try:
        src = _open(spec, realtime=True)
    except (ValueError, FileNotFoundError, ImportError) as exc:
        _warn(f"Cannot open source {spec!r}: {exc}")
        return UNUSABLE
    # The same guarded source and event gate the daemon and monitor build (source_gates,
    # ADR-v2-155), so the test scores only what the daemon would admit: a block the stream
    # guard or the source's own health refuses is BAD, which FieldTestSession leaves out of
    # usable exposure and uses to void the cues it overlaps. Started once, through the guard.
    from yazses.biosignal import source_gates

    guard = source_gates.guard_source(src, spec)
    guard.start()
    try:
        if getattr(guard, "available", True) is False or not guard.fs:
            _warn(f"Source {spec!r} is not available: "
                  f"{getattr(guard, 'last_error', '') or 'no data'}")
            return UNUSABLE

        pipeline, parts, _ledger = _build_pipeline(bio, guard, sw, data_dir, spec=spec)
        parts.quality = source_gates.compose_quality_gate(guard, parts.quality, spec)
        blocked = _cannot_fire(sw, parts, guard)
        if too_short is not None and "emg" not in blocked:
            # The profile changed while the source was opening: the squeeze can fire after
            # all, so the first refusal stands.
            _warn(str(too_short))
            return UNUSABLE
        if blocked:
            sw = dataclasses.replace(sw, **dict.fromkeys(blocked, False))
            for name, why_not in blocked.items():
                narrate(f"{_SWITCH_LABELS[name]}: not cued, {why_not}.")
            if _nothing_to_test(sw):
                _warn(_NOTHING_TO_TEST)
                return UNUSABLE
            # Fewer phases need less time, so a length accepted above is still accepted.
            protocol, total, note = _scaled_protocol(fieldtest, minutes, sw, cues)

        def make_pipeline(_source: Any = None) -> Any:
            return pipeline

        session_kwargs: dict[str, Any] = {}
        if protocol is not None:
            session_kwargs["protocol"] = protocol
        budget = float(getattr(bio, "max_cancelled_per_hour", 0.0) or 0.0)
        if budget > 0:
            session_kwargs["max_cancelled_per_hour"] = budget   # judge against YOUR budget
        try:
            # The guarded source, never the bare one: the loop below feeds blocks itself,
            # but a session's run() reads whatever source it holds.
            session = fieldtest.FieldTestSession(guard, make_pipeline, **session_kwargs)
        except (ValueError, TypeError) as exc:
            _warn(f"Cannot start the field test on this source: {exc}")
            return UNUSABLE
        narrate(f"Field test on {spec} (detectors: {sw.names()}). Follow each prompt; keep "
                "the electrodes on the whole time. Nothing is typed or acted on, and no "
                "signal is saved: only counts of false activations are reported.")
        if note:
            narrate(note)
        if total > 0:
            narrate(f"It takes about {total / 60:.0f} min.  Ctrl-C ends it early.")
        deadline = time.monotonic() + max(total, 60.0) * 1.5 + 60.0
        shown = ""
        why = "finished"
        try:
            while not session.finished:
                prompt = str(session.prompt())
                if prompt != shown:
                    shown = prompt
                    narrate(f"\n  >> {prompt}")
                if time.monotonic() > deadline:
                    why = "the source delivered too little data"
                    break
                try:
                    block = guard.read()
                except EOFError:
                    why = "the recording ended"
                    break
                if block is None:
                    if getattr(guard, "available", True) is False:
                        why = str(getattr(guard, "last_error", "") or "the source went away")
                        break
                    time.sleep(0.005)
                    continue
                session.feed(block)
        except KeyboardInterrupt:
            why = "stopped early"
    finally:
        guard.stop()

    try:
        report = session.result()
    except Exception as exc:
        _warn(f"No report ({why}): {exc}. Run it to the end for a result.")
        return FAILED
    payload = fieldtest.report_to_dict(report)
    if out_path is not None:
        try:
            fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, indent=2) + "\n")
        except OSError as exc:
            _warn(f"Could not write {out_path}: {exc}")
            return FAILED
    if as_json:
        _say(json.dumps(payload, indent=2))
    else:
        _say("")
        _say(str(fieldtest.format_report(report)))
        if why != "finished":
            _say(f"(The test ended early: {why}. Rates from a short test are rough.)")
        if out_path is not None:
            _say(f"Saved the counts to {out_path} [mode 0600].")
    weak = _weak_hold_evidence(bio, sw)
    if weak:
        narrate(weak)
    return OK if why in ("finished", "stopped early") else FAILED


# ---------------------------------------------------------------------------
# field-test-pool

_MAX_REPORT_BYTES = 5 << 20

_POOL_NOTE = ("Pool one participant and one configuration (board, electrode placement, "
              "calibration, thresholds, code version) at a time. The files record none of "
              "these, so nothing here can check it.")


def _pool_warnings(paths: list[Path], reports: list[Any]) -> list[str]:
    """What about these (individually valid) inputs makes their sum doubtful."""
    lines = [
        f"Warning: {path} is itself a pooled result ({report.sessions} sessions). If any "
        "of the sessions in it is also named here, it counts twice."
        for path, report in zip(paths, reports, strict=True) if report.sessions > 1
    ]
    gestures = [sorted(p.name for p in report.phases if p.expects_intent) for report in reports]
    if any(g != gestures[0] for g in gestures):
        listed = "; ".join(f"{path}: {', '.join(g) or 'none'}"
                           for path, g in zip(paths, gestures, strict=True))
        lines.append(
            f"Warning: these results did not cue the same gestures ({listed}). Quiet time "
            "from a session where a switch was off or skipped still tightens the combined "
            "bound, though that switch could not fire in it.")
    return lines


def run_field_test_pool(paths: list[str], *, as_json: bool = False) -> int:
    """Add several saved field-test results into one and recompute every bound.

    Counts and seconds are summed (``FieldTestAggregate``); rates are never averaged. Each
    file is a ``field-test --out`` (or ``--json``) result. The same file named twice, or a
    file no session could have written, is refused. Identical contents, differing gesture
    phases and an input that is already pooled are pooled with a warning. Reads only the
    files named and writes nothing.
    """
    from yazses.biosignal import fieldtest

    if not paths:
        _warn("Name at least one field-test result file.")
        return UNUSABLE
    reports: list[Any] = []
    seen: list[tuple[Path, Any]] = []
    for name in paths:
        path = Path(name).expanduser()
        try:
            if not path.is_file():
                raise ValueError("not a file")
            if any(os.path.samefile(path, other) for other, _ in seen):
                _warn(f"{path} is named twice; pooling it twice would count it twice.")
                return UNUSABLE
            if path.stat().st_size > _MAX_REPORT_BYTES:
                raise ValueError(f"larger than {_MAX_REPORT_BYTES >> 20} MB")
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("not a field-test result (expected a JSON object)")
            reports.append(fieldtest.report_from_dict(data))
        except (OSError, ValueError, RecursionError) as exc:
            _warn(f"Cannot read {path}: {exc}")
            return UNUSABLE
        for other, earlier in seen:
            if earlier == data:
                _warn(f"Warning: {path} and {other} have identical contents. If one is a "
                      "copy, leave it out: the pool counts both.")
                break
        seen.append((path, data))
    try:
        pooled = fieldtest.FieldTestAggregate(reports).report()
    except ValueError as exc:
        _warn(f"These results cannot be pooled: {exc}")
        return UNUSABLE
    for line in _pool_warnings([path for path, _data in seen], reports):
        _warn(line)
    if as_json:
        _say(json.dumps(fieldtest.report_to_dict(pooled), indent=2))
        return OK
    _say(fieldtest.format_report(pooled))
    _say("\n" + _POOL_NOTE)
    return OK


# ---------------------------------------------------------------------------
# daemon adapter


class BiosignalActivationSource:
    """A :class:`BiosignalRunner` shaped like the daemon's other activation sources.

    The daemon starts each ``_extra_activations`` entry as ``source.run`` on a thread and
    calls ``source.stop()`` on shutdown (the ``HotkeyBackend`` duck type). This adds the one
    thing the runner does not do: on the way out, the session's activation counters are
    added to ``<data_dir>/biosignal_ledger.json`` so ``yazses biosignal report`` has
    something to read. ``stop`` waits briefly for that save so a daemon exit does not
    kill it half-written.
    """

    def __init__(self, runner: Any, data_dir: Path) -> None:
        self._runner = runner
        self._data_dir = Path(data_dir)
        self._idle = threading.Event()
        self._idle.set()

    @property
    def vocabulary(self) -> tuple[str, ...]:
        return tuple(self._runner.vocabulary)

    def _pipeline(self) -> Any:
        # The runner keeps its pipeline private and offers no public accessor yet.
        return getattr(self._runner, "_pipeline", None)

    def run(self) -> None:
        self._idle.clear()
        try:
            self._runner.run()
        finally:
            try:
                # A runner that autosaves its own counters (persists_ledger) must not be saved
                # again here: both writers add the session, so it would be counted twice.
                if not getattr(self._runner, "persists_ledger", False):
                    ledger = getattr(getattr(self._pipeline(), "_parts", None), "ledger", None)
                    if ledger is not None:
                        persist_session_ledger(ledger, self._data_dir)
            finally:
                self._idle.set()

    def stop(self) -> None:
        self._runner.stop()
        self._idle.wait(timeout=2.0)

    def status(self) -> dict[str, Any]:
        status: dict[str, Any] = dict(self._runner.status())
        return status

    def recent_events(self, n: int = _RECENT_N) -> list[Any]:
        """The runner's last ``n`` events (kind, age, accepted or dropped, why); ``[]`` if it has none."""
        return recent_events_of(self._runner, n) or []

    def note_cancelled(self) -> bool:
        """A non-switch undo just ran: count the latest switch activation as a mistake."""
        pipeline = self._pipeline()
        fn = getattr(pipeline, "note_cancelled", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except Exception:
            log.debug("note_cancelled failed", exc_info=True)
            return False

