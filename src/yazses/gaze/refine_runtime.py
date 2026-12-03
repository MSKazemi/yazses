"""Assemble implicit refinement for the daemon — or say precisely why it is not running (#398).

``gaze/clicks.py`` is the desktop boundary, ``gaze/capture.py`` pairs clicks with gaze,
``gaze/refine.py`` decides promotion and ``gaze/store.py`` persists it. Each is pure or
injected. This is the one place that wires them together, kept out of ``core/daemon.py``
so the daemon's addition is a single call, and so every precondition is a function of
plain arguments a test can vary.

The builder returns ``(runtime, reason)``. ``runtime`` is ``None`` whenever refinement
cannot honestly run, and ``reason`` says which precondition failed — the daemon logs it,
because "implicit calibration is enabled and silently does nothing" is exactly the
symptomless failure this project keeps paying for. The checks, in order:

1. ``[gaze_refine] enabled`` — off is the shipped default and is silent (no reason).
2. A gaze targeter exists — there is a live calibration to refine.
3. Gaze is on the **shared** camera source — refinement needs a continuous gaze stream to
   look back through, which only the shared source provides, and it must not open a second
   camera (ADR-v2-145). An always-on camera also needs the explicit enable it just had.
4. The platform has a click observer — X11, Windows and macOS do; Wayland and headless
   sessions do not, and saying so beats a feature that never receives a click.
5. The stored calibration is **verified** against this desktop (ADR-v2-149): refinement may
   only refine a valid baseline in a valid context. "Unverified" is refused, not waved
   through — a map that cannot be checked is not a baseline to improve on.

Nothing is opened or started until every check passes.

## Saying it where the user looks (#607)

The daemon log is not where anyone looks. :func:`refinement_status_payload` turns the
builder's verdict -- and, once running, whether the observer is still alive -- into the
``gaze_refine`` block of the daemon's ``status`` reply: a flag, the reason sentence and two
counts, never a coordinate, a timestamp or a window. `yazses doctor` and `yazses gaze
status` read it back with :func:`live_status_from_payload`, so a refused hook or a denied
permission is named where the user asks, not only in a log line.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from yazses.gaze.association import AssociationPolicy
from yazses.gaze.calibrate import CalibrationMap
from yazses.gaze.camera_binding import CameraBinding
from yazses.gaze.capture import ClickGazeCapture, ImplicitCaptureService, ThrottledFingerprint
from yazses.gaze.clicks import ClickObserver, ClickObserverError
from yazses.gaze.refine import ImplicitRefiner, RefinementPolicy, RefinementResult
from yazses.gaze.store import RefinementInfo, promote_refinement
from yazses.perception.signals import FacePerceptionSource

__all__ = [
    "GuardedContext",
    "RefinementLiveStatus",
    "RefinementRuntime",
    "build_refinement_runtime",
    "context_fingerprint",
    "live_status_from_payload",
    "policies_from_config",
    "refinement_status_payload",
]

log = logging.getLogger(__name__)

_DEFAULT_FPS = 15
_MIN_FPS = 1
_MAX_FPS = 60

Spawn = Callable[[Callable[[], None]], object]


@dataclass
class RefinementRuntime:
    """The running pieces, so the daemon has one thing to ask and one thing to stop."""

    refiner: ImplicitRefiner
    service: ImplicitCaptureService
    capture: ClickGazeCapture
    stop_event: threading.Event
    worker: object | None = None
    #: The ``CameraBinding``: nothing is learned while another camera is live (#924).
    camera: CameraBinding | None = None

    def observer_running(self) -> bool | None:
        """Whether the click observer says it is still delivering; ``None`` = it cannot say.

        A backend may expose ``is_running`` (the X11 observer does: its loop exits when the
        display connection is lost). One that does not is taken at its successful start.
        """
        return self.service.observer_running()

    def stop(self) -> None:
        """Stop polling, remove the click hook, give the camera back. Idempotent."""
        self.stop_event.set()
        try:
            self.service.stop()
        finally:
            join = getattr(self.worker, "join", None)
            if join is not None:
                join(timeout=2.0)


class GuardedContext:
    """Adapts a ``SessionTopologyGuard`` to what the refiner asks of a display context.

    Called, it is the cheap check (``True`` = the layout still applies) and inherits the
    guard's rate limit, which is right for the per-click intake. :meth:`confirm` is the
    unthrottled read the refiner makes immediately before it writes a calibration to disk:
    ``SessionTopologyGuard.suspended`` answers ``False`` for up to five seconds after the
    last poll no matter what happened to the monitors, so without this a layout change
    could be promoted into the stored calibration (#398). Only a *confirmed unchanged*
    layout passes: a layout that could not be read just now is not "fine".
    """

    def __init__(self, guard) -> None:
        self._guard = guard

    def __call__(self) -> bool:
        return not self._guard.suspended()

    def confirm(self) -> bool:
        from yazses.gaze.topology import Validity

        return bool(self._guard.verify_now().validity is Validity.VALID)


class _CameraContext:
    """The refiner's context check, and "the calibrated camera is live" on top of it.

    Called per click pair and before a promotion, not per frame, so it re-reads the
    camera listing (``CameraBinding.verify``): a camera swapped underneath by a replug
    discards what was gathered instead of teaching the map (#924).
    """

    def __init__(self, camera: CameraBinding, layout: Callable[[], bool] | None) -> None:
        self._camera = camera
        self._layout = layout

    def __call__(self) -> bool:
        return self._camera.verify() and (self._layout is None or bool(self._layout()))

    def confirm(self) -> bool:
        confirm = getattr(self._layout, "confirm", None)
        return self._camera.verify() and (confirm is None or bool(confirm()))


def context_fingerprint(
    read_context: Callable[[], object],
    *,
    accepted=None,
    clock: Callable[[], float] | None = None,
) -> ThrottledFingerprint:
    """The capture's layout watch (#397): a throttled fingerprint of *read_context*.

    *read_context* returns a :class:`~yazses.gaze.topology.CalibrationContext` (the
    daemon's ``current_context`` call). A context whose topology is unknown reads as
    ``None`` -- an unreadable layout is not a different one, and an empty topology has a
    fingerprint of its own that would otherwise look like a change. *accepted* is the
    context the running calibration was verified against; when known it seeds the watch,
    so the first click needs no read and a change is measured from the verified layout.
    """

    def fingerprint_of(context) -> str | None:
        topology = getattr(context, "topology", None)
        if context is None or topology is None or not topology.known:
            return None
        return str(context.fingerprint())

    return ThrottledFingerprint(
        lambda: fingerprint_of(read_context()),
        clock=clock,
        seed=fingerprint_of(accepted),
    )


def policies_from_config(section) -> tuple[AssociationPolicy, RefinementPolicy]:
    """The two validated policies for a ``[gaze_refine]`` section.

    Milliseconds in the file, seconds in the code. Raises ``ValueError`` on a nonsense
    value; the builder turns that into a reason rather than a daemon that will not start.
    """
    association = AssociationPolicy(
        latency_s=int(section.click_latency_ms) / 1000.0,
        lookback_s=int(section.lookback_ms) / 1000.0,
        min_confidence=float(section.min_confidence),
    )
    refinement = RefinementPolicy(
        min_train_samples=int(section.min_train_samples),
        min_holdout_samples=int(section.min_holdout_samples),
        holdout_every=int(section.holdout_every),
        min_improvement_px=float(section.min_improvement_px),
        max_holdout_samples=int(section.max_holdout_samples),
        evaluate_every=int(section.evaluate_every),
        min_confidence=float(section.min_confidence),
    )
    return association, refinement


def build_refinement_runtime(
    section,
    *,
    targeter,
    perception,
    gaze_on_shared_source: bool,
    observer_factory: Callable[[], ClickObserver] | None,
    data_dir: Path,
    calibration_verified: bool,
    context_valid: Callable[[], bool] | None = None,
    source: str = "explicit",
    fps: int = _DEFAULT_FPS,
    spawn: Spawn | None = None,
    clock: Callable[[], float] | None = None,
    fingerprint: Callable[[], str | None] | None = None,
    observer_unavailable_reason: str | None = None,
    camera: CameraBinding | None = None,
) -> tuple[RefinementRuntime | None, str]:
    """Start implicit refinement, or return ``(None, why not)``. See the module docstring.

    *camera* says whether the live camera is the calibrated one; while it is not, no gaze
    is recorded, no click is paired and nothing is promoted (#924).

    *clock* is the clock the shared source stamps samples with (the daemon passes
    ``time.monotonic``, the source's default). Given, a click stamped on a different clock
    is refused by name instead of being counted as stale gaze.

    *fingerprint* is the capture's layout watch (:func:`context_fingerprint`). Given, a
    display or camera change drops the recent gaze before a click can pair across it.

    *observer_unavailable_reason* is ``Platform.click_observer_unavailable_reason`` (#607):
    why *observer_factory* is ``None`` on this session, when the platform knows. Given, the
    dormant reason names it (a Wayland desktop reads "no global click stream", not "no
    backend yet"); absent, the generic sentence stands.
    """
    if not getattr(section, "enabled", False):
        return None, ""
    if targeter is None:
        return None, "gaze routing is not running, so there is no calibration to refine"
    if perception is None or not gaze_on_shared_source:
        return None, (
            "it needs the shared camera: enable [perception] and keep gaze on the same "
            "camera index, so refinement can read a continuous gaze stream without opening "
            "a second camera"
        )
    if observer_factory is None:
        if observer_unavailable_reason:
            return None, (
                f"this session has no click observer ({observer_unavailable_reason}), "
                "so there is nothing to learn from"
            )
        return None, "this platform has no click observer yet, so there is nothing to learn from"
    if not calibration_verified:
        return None, (
            "the stored calibration could not be verified against this desktop "
            "(ADR-v2-149); run `yazses gaze calibrate`, then refinement can start"
        )

    try:
        association, policy = policies_from_config(section)
    except (TypeError, ValueError) as exc:
        return None, f"[gaze_refine] has an unusable value ({exc})"

    def persist(candidate: CalibrationMap, result: RefinementResult) -> None:
        # Never turn a missing figure into 0.0 (METRICS.md): an "improvement" recorded
        # against an error of zero would read as the best map ever made.
        if result.baseline_error_px is None or result.candidate_error_px is None:
            raise ValueError("a promotion needs both held-out errors")
        promote_refinement(
            data_dir,
            candidate,
            RefinementInfo(
                train_samples=result.train_samples,
                holdout_samples=result.holdout_samples,
                baseline_error_px=float(result.baseline_error_px),
                candidate_error_px=float(result.candidate_error_px),
            ),
            # `refiner` is bound just below; at call time its baseline is still the map
            # the candidate was measured against (it only moves after this returns).
            expected_baseline=refiner.baseline,
        )

    refiner = ImplicitRefiner(
        targeter.calibration,
        policy,
        persist=persist,
        activate=targeter.set_calibration,
        context_valid=context_valid if camera is None else _CameraContext(camera, context_valid),
        source=source,
    )
    capture = ClickGazeCapture(
        refiner.observe, association, clock=clock, fingerprint=fingerprint,
        camera=None if camera is None else camera.token,
    )
    clamped = min(_MAX_FPS, max(_MIN_FPS, int(fps)))
    try:
        observer = observer_factory()
    except Exception as exc:
        return None, f"the click observer could not be built ({type(exc).__name__})"
    service = ImplicitCaptureService(
        capture=capture,
        observer=observer,
        lease=_named_lease(perception, "gaze-refine"),
        interval_s=1.0 / clamped,
        failure_reason=_failure_reason_of(perception),
    )
    try:
        service.start()
    except ClickObserverError as exc:
        return None, f"the click observer could not start ({exc})"
    except Exception as exc:
        return None, f"refinement could not start ({type(exc).__name__})"

    stop = threading.Event()
    runtime = RefinementRuntime(refiner, service, capture, stop, camera=camera)
    try:
        runtime.worker = (spawn or _spawn_thread)(lambda: service.run(stop))
    except Exception as exc:
        runtime.stop()
        return None, f"the refinement loop could not start ({type(exc).__name__})"
    return runtime, ""


def _failure_reason_of(perception) -> Callable[[], str] | None:
    """Why the shared source stopped, as a callable, or ``None`` if it cannot say."""
    status = getattr(perception, "status", None)
    if status is None:
        return None
    return lambda: str(status().failure_reason)


def _named_lease(perception, name: str) -> FacePerceptionSource:
    return perception.consumer(name)  # type: ignore[no-any-return]


def _spawn_thread(body: Callable[[], None]) -> threading.Thread:
    thread = threading.Thread(target=body, name="yazses-gaze-refine", daemon=True)
    thread.start()
    return thread


_NO_REASON = "implicit refinement is not running, and the daemon did not record why"
_OBSERVER_STOPPED = (
    "the click observer stopped after it started (see the daemon log for why); "
    "restart the daemon to try again"
)
_OTHER_CAMERA = (
    "paused: the live camera is another camera than the calibrated one; switch back to it"
)


@dataclass(frozen=True)
class RefinementLiveStatus:
    """The running daemon's answer about implicit refinement, as `status` carries it."""

    active: bool
    reason: str = ""
    clicks: int = 0
    paired: int = 0


def refinement_status_payload(
    *, enabled: bool, runtime: RefinementRuntime | None, reason: str
) -> dict[str, object] | None:
    """The ``gaze_refine`` block of the daemon's ``status`` reply (#607).

    ``None`` while ``[gaze_refine]`` is off -- the shipped default, and every reader treats
    it as "nothing to report". Otherwise a flag, one sentence and two counts: *clicks* the
    observer delivered and *paired* clicks the association accepted. Nothing in it can
    identify a click, a place or a window (``CaptureStats`` holds counts only).
    """
    if not enabled:
        return None
    if runtime is None:
        return {"active": False, "reason": reason or _NO_REASON, "clicks": 0, "paired": 0}
    stats = runtime.capture.stats()
    active = runtime.observer_running() is not False
    why = "" if active else _OBSERVER_STOPPED
    if active and runtime.camera is not None and not runtime.camera.matches():
        active, why = False, _OTHER_CAMERA
    return {
        "active": active,
        "reason": why,
        "clicks": int(stats.clicks),
        "paired": int(stats.accepted),
    }


def live_status_from_payload(payload: object) -> RefinementLiveStatus | None:
    """Read a ``gaze_refine`` block back, or ``None`` when it is not one.

    It crossed a process boundary, possibly from an older or newer daemon, so nothing is
    trusted: a block without a boolean ``active`` is no block, and a count that is not a
    non-negative integer reads as 0 rather than as a number nobody measured.
    """
    if not isinstance(payload, dict):
        return None
    active = payload.get("active")
    if not isinstance(active, bool):
        return None
    reason = payload.get("reason")

    def count(key: str) -> int:
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return 0
        return value

    return RefinementLiveStatus(
        active=active,
        reason=reason if isinstance(reason, str) else "",
        clicks=count("clicks"),
        paired=count("paired"),
    )
