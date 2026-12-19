"""Webcam face-gesture activation source — implements HotkeyBackend (#102).

Holds the "key" while a chosen facial movement is held: MediaPipe's FaceLandmarker
reports 52 blendshape activations per frame, :mod:`yazses.facegesture.detector`
turns each watched gesture into hold-start / hold-end, and this module turns those
into **switch intents** (ADR-v2-147) -- ``SwitchIntent(gesture, press|release)`` --
and nothing else. It never calls a desktop action. What an intent *does* is decided
by :class:`yazses.facegesture.switches.SwitchMapper`, which is the only place a
gesture meets an action; the default mapping binds the one configured gesture to the
same two hold callbacks the keyboard hotkey, the command key and the EMG armband
drive (``_build_activation_sources``, ADR-v2-129), so a single-gesture install behaves
exactly as before.

opencv and mediapipe are optional (the ``gaze`` extra — the same two packages, and
the same ~3.7 MB model, that Glance-Type already uses). Missing either makes
:meth:`run` a logged no-op rather than a startup failure, exactly like the EMG
backend. Frames are processed in-RAM and never stored or transmitted (ADR-011).

**Two camera paths, one decision.** Given a ``perception`` lease on the shared camera source
(ADR-v2-145; the daemon passes one only when ``[perception]`` is on and the camera index
matches, see :mod:`yazses.facegesture.shared`), the backend opens no camera and loads no model
of its own: it reads ``PerceptionSample.face`` through
:func:`~yazses.facegesture.detector.gesture_reading` and feeds the very same detectors and
mapper. Without a lease the own-capture path below runs exactly as it always has
(``tests/test_facegesture_own_capture_path.py`` pins it). A shared source that carries no
blendshape channel costs only this switch: every frame reads as "no reading", which can only
count toward release, and the gaze and head-pose channels of the same sample are untouched.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable, Mapping

from yazses.facegesture.calibration import Baseline, Reading
from yazses.facegesture.camera_lease import CameraLeasePolicy
from yazses.facegesture.detector import (
    DEFAULT_GESTURE,
    GESTURES,
    GestureSwitch,
    blendshape_scores,
    gesture_reading,
    gesture_score,
    min_hold_s_for,
)
from yazses.facegesture.levels import (
    DEFAULT_HOLD_FRACTION,
    DEFAULT_RELEASE_FRACTION,
    Derivation,
    GestureLevels,
    derive_thresholds,
)
from yazses.facegesture.restcheck import assess_release, format_findings
from yazses.facegesture.shared import MAX_SAMPLE_AGE_S, NO_BLENDSHAPE_WARN_AFTER
from yazses.facegesture.switches import (
    SwitchAction,
    SwitchIntent,
    SwitchMapper,
    legacy_action,
    make_intent,
    parse_bindings,
    stuck_consequence,
)
from yazses.perception.camera import ReadStall, camera_held_message, lost_camera_reason
from yazses.perception.mediapipe_backend import DEFAULT_PRESENCE_CONFIDENCE
from yazses.perception.signals import FacePerceptionSource

log = logging.getLogger(__name__)

#: Longest ``camera off`` waits for this switch to let the device go.
_PAUSE_WAIT_S = 2.0
#: Longest ``camera on`` waits for the loop's open attempt; well inside the CLI's 15 s.
_RESUME_WAIT_S = 5.0
#: Most that one pause between two failed reads counts towards the camera being lost. The
#: loop reads at least once a second (``fps`` >= 1), so a longer pause is a suspend or a
#: slow driver, and is not that much more evidence.
_STALL_STEP_S = 1.0
#: How long an unbroken run of frames that raise (the model, the frame conversion, the
#: shared lease) may last before every open hold is ended (#816, threat model S5/G3). A
#: frame that raises leaves the detectors untouched, so without this bound a held gesture
#: would keep the microphone open for as long as the failures last. Time, not a frame
#: count, because the bound is about how long a microphone stays open without the user's
#: face behind it, and `fps` (1..60) would make a fixed count mean 50 ms or a minute.
#: One second is a few times the default release debounce (2 frames at 15 fps), so a
#: short burst of bad frames never cuts a hold, and the switch ends a dead hold at about
#: the speed a relaxed face would. Not a config key: it is a safety bound, not a taste.
_FAILED_FRAMES_RELEASE_S = 1.0
#: ...and the fewest failed frames in that run, so one slow frame cannot count as a second.
_FAILED_FRAMES_RELEASE_MIN = 3


class _FailedFrames:
    """An unbroken run of frames that raised, and whether it has already ended the holds.

    Timed on the backend's injected clock with :class:`ReadStall` (from the first failure,
    each gap capped at ``_STALL_STEP_S`` so a suspend between two frames does not count
    as a second of failure). One good frame ends the run.
    """

    def __init__(self) -> None:
        self._stall = ReadStall(
            min_reads=_FAILED_FRAMES_RELEASE_MIN,
            timeout_s=_FAILED_FRAMES_RELEASE_S,
            max_step_s=_STALL_STEP_S,
        )
        self._released = False

    def good(self) -> None:
        self._stall.good()
        self._released = False

    def failed(self, now: float) -> bool:
        """Count one failed frame; True exactly once per run, when the holds must end."""
        if self._stall.failed(now) and not self._released:
            self._released = True
            return True
        return False


#: How often (real seconds) the stuck-step watchdog looks at the own-capture frame step.
#: A hold ends at most this long after the bound it crossed (#816 S5): a step that never
#: finishes is a microphone held open with no face behind it, exactly like a run of
#: failing frames. The camera read is the hang we bound tightly, at
#: ``_FAILED_FRAMES_RELEASE_S``; the whole step has a loose bound for a frozen model.
_STUCK_STEP_POLL_S = 0.1
#: The loose bound: how long one whole frame step (read, frame observer, ``detect``,
#: switch update) may take before every open hold is ended. A slow ``detect`` (a busy
#: CPU while Whisper decodes) still sees the face, so a tight bound here would chop one
#: dictation into pieces; ten seconds is far beyond any plausible model latency on a
#: supported machine, so it never cuts a normal hold, but a model or observer that has
#: frozen outright no longer keeps the microphone open forever. Not a config key: it is
#: a safety bound, not a taste.
_STUCK_STEP_RELEASE_S = 10.0
#: Longest the capture loop waits for the watchdog thread to exit when the loop ends.
_WATCHDOG_JOIN_S = 1.0


class _StuckStep:
    """When the current frame step and its camera read began, and whether the watchdog
    has acted on that step.

    The capture thread calls :meth:`begin_step` / :meth:`end_step` around the frame's
    read and processing, ending before the switch update, so a hold the update confirms
    is never drained for the step that confirmed it; it calls :meth:`begin` / :meth:`end`
    immediately around ``cap.read()``. The watchdog thread calls :meth:`due`, which names
    the bound crossed -- the read for ``_FAILED_FRAMES_RELEASE_S`` or the whole step for
    ``_STUCK_STEP_RELEASE_S``, on the backend's injected clock -- at most once per step.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._step_since: float | None = None
        self._since: float | None = None  # the camera read
        self._fired = False

    def begin_step(self, now: float) -> None:
        with self._lock:
            self._step_since = now
            self._fired = False

    def end_step(self) -> None:
        with self._lock:
            self._step_since = None
            self._since = None

    def begin(self, now: float) -> None:
        with self._lock:
            self._since = now

    def end(self) -> None:
        with self._lock:
            self._since = None

    def due(self, now: float) -> str | None:
        """``"read"`` or ``"step"`` the first time a bound is crossed this step, else None."""
        with self._lock:
            if self._fired:
                return None
            if self._since is not None and now - self._since >= _FAILED_FRAMES_RELEASE_S:
                crossed = "read"
            elif (self._step_since is not None
                  and now - self._step_since >= _STUCK_STEP_RELEASE_S):
                crossed = "step"
            else:
                return None
            self._fired = True
            return crossed


class FaceGestureBackend:
    """HotkeyBackend implementation driven by a held facial gesture.

    Conforms to the HotkeyBackend Protocol by duck-typing, like ``EMGBackend``.
    """

    def __init__(
        self,
        config,
        on_hold_start: Callable[[int], None] = lambda n: None,
        on_hold_end: Callable[[], None] = lambda: None,
        *,
        baselines: Mapping[str, Baseline] | None = None,
        levels: Mapping[str, GestureLevels] | None = None,
        on_intent: Callable[[SwitchIntent], object] | None = None,
        actions: Mapping[str, SwitchAction] | None = None,
        safety=None,
        on_freeze: Callable[[bool], None] | None = None,
        perception: FacePerceptionSource | None = None,
        max_age_s: float = MAX_SAMPLE_AGE_S,
        clock: Callable[[], float] = time.monotonic,
        failure_reason: Callable[[], str] | None = None,
    ) -> None:
        # `on_hold_start` / `on_hold_end` are the handlers for the one legacy binding
        # (`gesture` + `mode`). `actions` supplies handlers for every other abstract
        # action the daemon implements, `safety` is the optional hands-free gate, and
        # `on_intent` replaces the whole default mapping with a caller's own sink.
        # `on_freeze(True/False)` is the composition layer's hook for "a commit gesture is
        # held: keep the pointer still" (ADR-v2-147); None = nothing is frozen.
        # `perception` is a lease on the shared camera source (None = own capture);
        # `clock` must be the clock the source stamps samples with, since age is a
        # difference, and `failure_reason` returns why the source stopped, or "".
        self._cfg = config
        self._lease = perception
        self._max_age_s = max(0.0, float(max_age_s))
        self._clock = clock
        self._failure_reason = failure_reason
        self._last_ts: float | None = None
        self._idle_due = 0.0
        self._saw_blendshapes = False
        self._blind_samples = 0
        self._warned_blind = False
        self._explained = False
        self._on_hold_start = on_hold_start
        self._on_hold_end = on_hold_end
        self._stop_event = threading.Event()
        # Guards the detectors and the mapper: the capture thread feeds them, and the
        # stuck-step watchdog (#816) may drain them while a read blocks. Never held across
        # a camera read. Re-entrant because an intent's handler runs under it.
        self._switch_lock = threading.RLock()
        self._watchdog: threading.Thread | None = None  # the live one, for tests and stop
        # Camera on/off switch (#922, #924): `pause_camera` asks the own-capture loop to
        # release the device; `_wake` ends the wait for `resume_camera` (or stop).
        self._paused = threading.Event()
        self._wake = threading.Event()
        # `pause_camera` calls, and the count when the held capture was opened. They differ
        # when an off arrived since, even if an on followed before the loop could look.
        self._pauses = 0
        self._cap_pauses = 0
        self._camera_open = False
        self._open_index = 0  # the index the held device was opened with (for the release log)
        self._idle = threading.Event()  # set while the device is not held
        self._idle.set()
        # Held for the whole of one open attempt, so a pause cannot report the camera
        # free while it is still being acquired.
        self._opening = threading.Lock()
        self._watching = False  # the own-capture loop is running and will answer a resume
        self._attempted = threading.Event()  # set after each open attempt (or on exit)
        self._camera_failure = ""
        self._delivered = False  # whether the current own-capture step got a frame
        self._index_override: int | None = None  # `yazses camera use`, runtime only
        # Idle release (#922, opt-in): True while a probe's short window is open and no face
        # has been seen, so its open and release are not worth an INFO line each.
        self._probing = False
        self._before_probe: Callable[[], bool] | None = None  # see set_before_probe
        # The covered-camera check (#923): measures own-capture frames, keeps none.
        self._frame_observer: Callable[[int, object], None] | None = None
        # `.lower()` because `configcheck` validates enum values case-insensitively
        # and then stores what was written: without it `gesture = "Jaw_Open"` passes
        # config validation and is silently replaced by the default here.
        gesture = (getattr(config, "gesture", "") or DEFAULT_GESTURE).strip().lower()
        if gesture not in GESTURES:
            # Never silently substitute a *different* body movement: say which one
            # is being used, because the user will otherwise be holding a face the
            # daemon is not watching and have no way to find that out.
            log.warning(
                "[facegesture] gesture = %r is not a gesture; using %r. Valid values: %s.",
                gesture, DEFAULT_GESTURE, ", ".join(GESTURES),
            )
            gesture = DEFAULT_GESTURE
        self._gesture = gesture

        # The mapping: which gesture means which abstract action. With no
        # `[[facegesture.switches]]` this is exactly {gesture: hold-to-talk/command}.
        mode = getattr(config, "mode", "full_text")
        bindings, problems = parse_bindings(getattr(config, "switches", None), gesture, mode)
        for problem in problems:
            log.warning("[facegesture] %s", problem)
        # Resolved at call time, not captured, so the handler is whatever the
        # attributes hold when a hold begins (the daemon's callbacks, or a test's).
        handlers: dict[str, SwitchAction] = dict(actions or {})
        handlers[legacy_action(mode)] = SwitchAction(
            press=lambda: self._on_hold_start(0),
            release=lambda: self._on_hold_end(),
        )
        self._mapper = SwitchMapper(bindings, handlers, gate=safety, on_freeze=on_freeze)
        self._sink: Callable[[SwitchIntent], object] = on_intent or self._mapper.handle
        for action in self._mapper.unwired():
            log.warning(
                "[facegesture] %s is mapped but nothing implements it in this build; "
                "that gesture will do nothing.", action,
            )

        # One detector per watched gesture: every bound one, plus the primary (whose
        # detector is `self._switch`, kept for the single-gesture callers and tests).
        floor = getattr(config, "confidence_floor", 0.0)
        max_hold_s = self._resolve_max_hold(config)
        self._switches: dict[str, GestureSwitch] = {}
        self._baselines: dict[str, Baseline | None] = {}
        self._derived: dict[str, Derivation] = {}
        for watched in (gesture, *(g for g in bindings if g != gesture)):
            hold_t = getattr(config, "hold_threshold", 0.5)
            release_t = getattr(config, "release_threshold", 0.35)
            derived = self._resolve_derived(config, baselines, levels, watched)
            if derived is not None and derived.hold is not None and derived.release is not None:
                # Thresholds already sit between this user's own levels, in raw score units,
                # so the resting baseline is not also divided out of the score.
                self._derived[watched] = derived
                hold_t, release_t = derived.hold, derived.release
                baseline = None
            else:
                baseline = self._resolve_baseline(config, baselines, watched)
            self._baselines[watched] = baseline
            self._switches[watched] = GestureSwitch(
                hold_threshold=hold_t,
                release_threshold=release_t,
                min_hold_frames=getattr(config, "min_hold_frames", 3),
                min_release_frames=getattr(config, "min_release_frames", 2),
                baseline=None if baseline is None else baseline.level,
                confidence_floor=floor,
                refractory_frames=getattr(config, "refractory_frames", 0),
                max_hold_s=max_hold_s,
                # eyes_closed only: 0.8 s of sample time on top of the frame count, because on
                # the shared camera a frame is one observation at [perception] fps, not at this
                # section's fps. Both loops pass now_s, so the timed rule always has a clock.
                min_hold_s=min_hold_s_for(watched),
            )
            stuck = stuck_consequence(bindings.get(watched))
            if stuck is not None:  # a hold leaves a microphone open, a commit leaves the pointer frozen
                self._warn_if_cannot_release(
                    config, baselines, levels, watched, hold_t, release_t, stuck
                )
        self._switch = self._switches[gesture]
        self._baseline = self._baselines[gesture]
        try:
            too_strict = float(floor) > DEFAULT_PRESENCE_CONFIDENCE
        except (TypeError, ValueError):
            too_strict = False
        if too_strict:
            # This camera path's landmarker reports no per-frame confidence, only that
            # the face cleared its presence threshold; so a floor above that bound
            # blocks every frame. Say it once, rather than leave a dead switch silent.
            log.warning(
                "[facegesture] confidence_floor = %.2f is above the %.2f this camera path "
                "can report, so no frame will pass and the switch will never fire.",
                float(floor), DEFAULT_PRESENCE_CONFIDENCE,
            )
        if self._switch.repaired_release:
            hold, release = self._switch.thresholds
            log.warning(
                "[facegesture] release_threshold must be below hold_threshold "
                "(otherwise the switch chatters); using %.2f / %.2f.", hold, release,
            )
        fps = int(getattr(config, "fps", 15) or 15)
        self._interval = 1.0 / max(1, min(60, fps))

    @staticmethod
    def _resolve_max_hold(config) -> float:
        """``[facegesture] max_hold_s`` as seconds, 0.0 (off) when unset or unreadable.

        An unreadable value (a string, NaN, negative) is treated as off and said so once: the
        alternative to a refused number is a guard that silently does something else.
        """
        raw = getattr(config, "max_hold_s", 0.0)
        if raw in (0, 0.0, None):
            return 0.0
        try:
            value = float(raw)
        except (TypeError, ValueError):
            value = float("nan")
        if isinstance(raw, bool) or not math.isfinite(value) or value < 0.0:
            log.warning(
                "[facegesture] max_hold_s = %r is not a number of seconds >= 0; the "
                "stuck-open limit stays off.", raw,
            )
            return 0.0
        return value

    def _warn_if_cannot_release(
        self, config, baselines, levels, gesture, hold_t, release_t, consequence: str = "microphone"
    ) -> None:
        """One warning, with the numbers, when this switch could not let go (stuck-open mic).

        Only on a checkable fact (see :mod:`yazses.facegesture.restcheck`): an unreachable
        release threshold, or a saved resting level at or above the effective release. The
        daemon hands over baselines only when the user opted into them, so an install that
        never calibrated is judged on its thresholds alone and nothing is read from disk here.
        """
        try:
            findings = assess_release(
                gesture,
                getattr(config, "hold_threshold", hold_t),
                getattr(config, "release_threshold", release_t),
                rest=(baselines or {}).get(gesture),
                use_baseline=bool(getattr(config, "use_baseline", False)),
                levels=(levels or {}).get(gesture),
                use_active_levels=bool(getattr(config, "use_active_levels", False)),
                hold_fraction=getattr(config, "active_hold_fraction", DEFAULT_HOLD_FRACTION),
                release_fraction=getattr(config, "active_release_fraction", DEFAULT_RELEASE_FRACTION),
                consequence=consequence,
            )
        except Exception:  # a diagnostic must never stop the switch from being built
            log.debug("face-gesture: release check failed", exc_info=True)
            return
        for line in format_findings(findings):
            log.warning("[facegesture] %s", line)

    def _resolve_derived(self, config, baselines, levels, gesture: str) -> Derivation | None:
        """``gesture``'s thresholds derived from its own levels, or None.

        None when ``[facegesture] use_active_levels`` is off (the shipped state: nothing is
        read, nothing is logged) and, with a specific reason logged once, whenever the stored
        rest/active/talk levels cannot be separated by a margin -- then the configured
        thresholds stand, because the alternative to a refused derivation is a guess.
        """
        if not getattr(config, "use_active_levels", False):
            return None
        stored = (levels or {}).get(gesture)
        result = derive_thresholds(
            (baselines or {}).get(gesture),
            None if stored is None else stored.active,
            None if stored is None else stored.talk,
            hold_fraction=getattr(config, "active_hold_fraction", DEFAULT_HOLD_FRACTION),
            release_fraction=getattr(config, "active_release_fraction", DEFAULT_RELEASE_FRACTION),
        )
        if not result.ok:
            log.warning(
                "[facegesture] use_active_levels is on but no thresholds could be derived for "
                "%r (%s): %s. Using the configured thresholds. Run: yazses facegesture "
                "calibrate --active", gesture, result.reason, result.detail,
            )
            return None
        log.info("[facegesture] %r thresholds derived from your calibration: %s.",
                 gesture, result.detail)
        if getattr(config, "use_baseline", False):
            log.info("[facegesture] use_baseline is not applied to %r: its thresholds are "
                     "already placed between your own levels.", gesture)
        return result

    def _resolve_baseline(self, config, baselines, gesture: str) -> Baseline | None:
        """``gesture``'s baseline when ``[facegesture] use_baseline`` asks for one.

        Every way of not having a usable one falls back to the absolute thresholds and
        says so once: the alternative to a missing file is a switch that does not work.
        """
        if not getattr(config, "use_baseline", False):
            return None
        found = (baselines or {}).get(gesture)
        if found is None:
            log.warning(
                "[facegesture] use_baseline is on but there is no baseline for %r; using "
                "the absolute thresholds. Run: yazses facegesture calibrate", gesture,
            )
            return None
        if not found.usable:
            log.warning(
                "[facegesture] the %r baseline (%.2f) leaves too little headroom to "
                "normalise against; the switch will not fire. Run: yazses facegesture "
                "calibrate with a relaxed face.", gesture, found.level,
            )
            return found
        hold = float(getattr(config, "hold_threshold", 0.5))
        if not found.separable_from(hold):
            log.warning(
                "[facegesture] the %r baseline is too noisy for hold_threshold = %.2f: "
                "your relaxed face alone can reach it. Re-run calibration, or raise the "
                "threshold.", gesture, hold,
            )
        return found

    # ------------------------------------------------------------------
    # HotkeyBackend protocol
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Watch the camera and drive the hold callbacks until stop() is called."""
        if self._lease is not None:
            self._run_shared()
            return
        landmarker = self._build_landmarker()
        if landmarker is None:
            return
        self._attempted.clear()
        self._watching = True
        policy = self._new_lease_policy()
        cap, cv2 = self._open_unless_paused()
        if cap is not None and policy is not None:
            policy.note_open(self._clock())
        if cap is None and self._paused.is_set():
            log.info("Face-gesture switch started with the camera switched off.")
        elif cap is None:
            # A busy or denied camera is not the end of the switch: wait below, so a
            # later `camera on` (or the other app letting go) can open it. The
            # landmarker and the loop are released only on stop().
            log.warning("Face-gesture switch is waiting for a camera it can open "
                        "(%s); `yazses camera on` retries.",
                        self._camera_failure or "could not open it")
        else:
            log.info(
                "Face-gesture switch watching %r (hold %.2f / release %.2f).",
                self._gesture, *self._switch.thresholds,
            )
        # Normally guaranteed: _build_landmarker imported mediapipe to build the
        # landmarker it just returned. That only holds while the seam is the real
        # one, and an absent optional extra must not skip the shutdown drain in the
        # finally below, so this resolves to None rather than raising past it.
        try:
            import mediapipe as mp  # noqa: PLC0415
        except ImportError:
            mp = None

        try:
            while not self._stop_event.is_set():
                if cap is not None and not self._asked_to_let_go():
                    lost = self._loop(landmarker, cap, cv2, mp, policy)
                    if lost:
                        # Only a `camera on` from now on retries: drop a wake-up left
                        # over from an earlier one. A stop() whose wake-up is dropped
                        # here is still seen by the loop condition.
                        self._wake.clear()
                        # An off that arrived during the last read is newer than this
                        # loss, and so is an on after it: handled below, not as a loss.
                        if self._asked_to_let_go():
                            continue
                        probe_failed = policy is not None and policy.probing
                        cap = self._release_camera(cap)
                        if probe_failed and policy is not None:
                            # A probe that opened a device it cannot read (another
                            # application streams from it) is a busy camera, not a lost
                            # one: try again later instead of waiting for `camera on`.
                            policy.note_open_failed(self._clock())
                            continue
                        if policy is not None:
                            policy.note_suspended()  # only `camera on` retries a lost camera
                        # After the release, so a status never shows a held, failed camera.
                        self._camera_failure = lost
                        log.warning("Face-gesture switch released the camera: %s. "
                                    "`yazses camera on` retries.", lost)
                    elif (policy is not None and not self._stop_event.is_set()
                          and not self._asked_to_let_go()
                          and policy.should_release(self._clock())):
                        # No face for `idle_timeout_s` (or a probe found none): hand the
                        # device back. Nothing off or covered is involved, so the camera
                        # is not "paused": the loop probes it again by itself.
                        self._drain()
                        # A wake-up left from while the camera was held (a `camera on`
                        # that found nothing to do) must not read as a new one. Cleared
                        # before the release: once `_idle` is set a pause and resume can
                        # complete, and a clear after that would drop the resume's wake-up.
                        self._wake.clear()
                        cap = self._release_camera(cap)
                        policy.note_released(self._clock())
                        log.info("Face-gesture switch idle: camera released for other "
                                 "applications; it looks again every few seconds.")
                    continue
                if (cap is None and policy is not None and policy.idle_released
                        and not self._stop_event.is_set() and not self._paused.is_set()):
                    cap, cv2 = self._idle_wait(policy)
                    continue
                # Switched off, lost, or the last reopen failed: hold nothing, then wait
                # for resume_camera() or stop().
                if policy is not None:
                    policy.note_suspended()
                self._drain()
                superseded = cap is not None
                cap = self._release_camera(cap)
                if superseded:
                    self._wake.clear()
                    if self._stop_event.is_set():
                        break
                # Off and on again during one read: that `camera on` has already come,
                # so reopen (the index may have changed) instead of waiting for it.
                if not superseded or self._paused.is_set():
                    self._wake.wait()
                    self._wake.clear()
                    if self._stop_event.is_set():
                        break
                if not self._paused.is_set():
                    cap, cv2 = self._open_unless_paused()
                    if cap is not None and policy is not None:
                        policy.note_open(self._clock())
        finally:
            self._watching = False
            self._attempted.set()  # nobody is left to answer a waiting resume
            # A hold open at shutdown would leave the daemon RECORDING with no key
            # to release, so every switch is drained before the camera goes away.
            self._drain()
            self._release_camera(cap)
            if hasattr(landmarker, "close"):
                try:
                    landmarker.close()
                except Exception:
                    log.debug("face-gesture: landmarker close failed", exc_info=True)
            log.info("Face-gesture switch stopped.")

    def _release_camera(self, cap):
        """Release the device if held; always returns None (the new ``cap``)."""
        if cap is not None:
            try:
                cap.release()
            except Exception:
                log.debug("face-gesture: camera release failed", exc_info=True)
            if self._camera_open:
                # A probe that found nobody comes and goes every few seconds: debug.
                level = logging.DEBUG if self._probing else logging.INFO
                log.log(level, camera_held_message(self._open_index, released=True))
        self._camera_open = False
        self._probing = False
        self._idle.set()
        return None

    def _new_lease_policy(self) -> CameraLeasePolicy | None:
        """The idle-release policy, or None (the shipped state: hold the camera as before)."""
        if getattr(self._cfg, "release_when_idle", False) is not True:
            return None
        return CameraLeasePolicy(getattr(self._cfg, "idle_timeout_s", 60.0))

    def _idle_wait(self, policy: CameraLeasePolicy):
        """Wait out the idle interval, then probe the camera. Returns ``(cap, cv2)``.

        Called only while the camera is released for idleness and not switched off. It
        sleeps on ``_wake``, so stop() and the user's ``camera on`` end the wait at once:
        a wake-up is a plain reopen, the way a resume always is, and a failure then is the
        ordinary "waiting for `camera on`" state. Reaching the probe time with the camera
        switched off or covered hands the decision back to the loop's off branch. The
        probe opens through :meth:`_open_unless_paused`, so a ``camera off`` landing at
        that moment wins the race and nothing is opened.
        """
        if self._wake.wait(policy.seconds_until_probe(self._clock())):
            self._wake.clear()
            policy.note_suspended()
            if self._stop_event.is_set() or self._paused.is_set():
                return None, None
            cap, cv2 = self._open_unless_paused()
            if cap is not None:
                policy.note_open(self._clock())
            return cap, cv2
        if self._stop_event.is_set():
            return None, None
        if self._paused.is_set():
            policy.note_suspended()  # off or covered while idle: that owner decides now
            return None, None
        # The wait timed out, so a wake-up set by now is new: do not clear it. A `camera
        # use` or `camera on` arriving here holds the switch, so the check below refuses
        # the probe, and the next wait must see that command, which waits for an answer.
        # Before the open: a replug while released renumbers cameras (#924). No lock of
        # this backend is held here.
        if not self._may_probe():
            if self._paused.is_set():
                policy.note_suspended()
            else:
                policy.note_open_failed(self._clock())  # not now: the next interval
            return None, None
        if self._stop_event.is_set():
            return None, None
        self._probing = True
        cap, cv2 = self._open_unless_paused()
        if cap is None:
            self._probing = False
            if self._paused.is_set():
                policy.note_suspended()
            else:
                # Busy (another application holds it) or denied: expected while a call
                # runs, so it is not a failure to report. Try again after the interval.
                self._camera_failure = ""
                policy.note_open_failed(self._clock())
            return None, None
        policy.note_open(self._clock(), probe=True)
        return cap, cv2

    # -- camera on/off switch (perception/switch.py) ---------------------------

    def pause_camera(self) -> None:
        """Release the device and stop watching until :meth:`resume_camera` (#922).

        Waits (bounded) for an open in progress to finish and for the loop to let go,
        so the device is free when this returns. A read that blocks longer keeps it
        until the read returns. On the shared-camera path there is no device of its own
        (``camera off`` suspends the shared source): every open hold ends now, and no
        frame is read until :meth:`resume_camera` -- which is how ``handsfree pause``
        stops a face switch on the shared camera without taking it from its other
        consumers (#1017).
        """
        self._paused.set()
        self._pauses += 1  # after the flag: see _open_unless_paused
        if self._lease is not None:
            # After the flag: `_feed_face` checks it under the same lock, so a frame fed
            # concurrently either lands before this drain (and is ended by it) or not at all.
            self._drain()
            return
        deadline = time.monotonic() + _PAUSE_WAIT_S
        if self._opening.acquire(timeout=_PAUSE_WAIT_S):
            self._opening.release()
        self._idle.wait(max(0.0, deadline - time.monotonic()))

    def set_camera_index(self, index: int) -> None:
        """Open camera *index* at the next (re)open instead of ``[facegesture] camera_index``."""
        self._index_override = int(index)

    def set_before_probe(self, check: Callable[[], bool] | None) -> None:
        """Call ``check()`` before each idle probe opens the camera; False skips that probe.

        It runs on the capture thread while nothing is held, may call
        :meth:`set_camera_index`, and must not wait for that thread.
        """
        self._before_probe = check

    def _may_probe(self) -> bool:
        if self._before_probe is None:
            return True
        try:
            return bool(self._before_probe())
        except Exception:
            log.debug("face-gesture: the check before a probe failed", exc_info=True)
            return False

    def resume_camera(self) -> None:
        """Reopen the device after :meth:`pause_camera`, or retry a failed open.

        Waits (bounded) for the loop's attempt, so ``camera on`` can say whether the
        device came back; a failure sets :attr:`camera_failure`.
        """
        self._attempted.clear()  # before the check: an attempt ending now is not missed
        waiting = self._watching and not self._camera_open
        self._paused.clear()
        self._wake.set()
        # `_watching` again: the loop may have ended between the check and the clear.
        if waiting and self._watching:
            self._attempted.wait(_RESUME_WAIT_S)

    @property
    def camera_index(self) -> int:
        """The camera this switch holds, or would open next."""
        if self._camera_open:
            return self._open_index
        if self._index_override is not None:
            return self._index_override
        return int(getattr(self._cfg, "camera_index", 0) or 0)

    def set_frame_observer(self, observer: Callable[[int, object], None] | None) -> None:
        """Call ``observer(camera_index, frame)`` for each own-capture frame (#923).

        On the shared-camera path the shared source's observer sees the frames instead.
        """
        self._frame_observer = observer

    @property
    def camera_held(self) -> bool:
        """Whether this backend holds its own capture device right now."""
        return self._camera_open

    @property
    def camera_failure(self) -> str:
        """Why the last (re)open failed, or ``""``."""
        return self._camera_failure

    @property
    def bound_actions(self) -> frozenset[str]:
        """The abstract actions some gesture is bound to (``hold_to_talk``, ``select``, ...)."""
        return frozenset(self._mapper.bindings.values())

    def stop(self) -> None:
        """Signal run() to exit at the next frame."""
        self._stop_event.set()
        self._wake.set()

    def _discard_pending(self) -> None:
        """The gate stopped or re-armed this source: no half-made gesture may finish (#417)."""
        with self._switch_lock:
            for switch in self._switches.values():
                switch.discard_pending()

    def _drain(self) -> None:
        """Close every open hold; shared by both camera paths' shutdown.

        Safe from any thread and idempotent: a hold already ended (by the watchdog, say)
        resets to nothing, so a later drain sends no second "end".
        """
        with self._switch_lock:
            for name, switch in self._switches.items():
                if switch.reset() == "end":
                    self._emit(name, "end", None)
            self._mapper.release_all()

    def _start_watchdog(self, stuck: _StuckStep) -> tuple[threading.Thread, threading.Event]:
        """Start the thread that ends open holds when one frame step hangs (#816 S5).

        A ``cap.read()`` (or a model) that never returns stops the capture thread from
        seeing anything, including stop(), so only another thread can end the hold. This
        one waits on its own event (set when the loop ends), never sleeps unconditionally,
        and acts at most once per stuck step, through the same drain a shutdown uses. The
        read is held to ``_FAILED_FRAMES_RELEASE_S``; the whole step only to the far looser
        ``_STUCK_STEP_RELEASE_S``, so a slow model is never mistaken for a hang.
        """
        done = threading.Event()

        def _watch() -> None:
            while True:
                finished = done.wait(_STUCK_STEP_POLL_S)
                try:
                    with self._switch_lock:
                        crossed = stuck.due(self._clock())
                        if crossed and any(s.held for s in self._switches.values()):
                            what, bound = (
                                ("the camera read has blocked", _FAILED_FRAMES_RELEASE_S)
                                if crossed == "read"
                                else ("the frame has been frozen", _STUCK_STEP_RELEASE_S)
                            )
                            log.warning(
                                "[facegesture] %s for over %g s; open holds were released. "
                                "The switch carries on when the frame completes.",
                                what, bound,
                            )
                            self._drain()
                except Exception:  # the watchdog must outlive one bad check
                    log.debug("face-gesture: watchdog check failed", exc_info=True)
                if finished:
                    return

        thread = threading.Thread(target=_watch, name="facegesture-watchdog", daemon=True)
        self._watchdog = thread
        thread.start()
        return thread, done

    def _stop_watchdog(self, thread: threading.Thread, done: threading.Event) -> None:
        done.set()
        thread.join(_WATCHDOG_JOIN_S)
        if thread.is_alive():
            log.debug("face-gesture: watchdog did not exit within %g s", _WATCHDOG_JOIN_S)
        elif self._watchdog is thread:
            self._watchdog = None

    def _frame_failed(self, failures: _FailedFrames) -> None:
        """One frame raised: after ``_FAILED_FRAMES_RELEASE_S`` of them, end every hold.

        The loop keeps running either way (it is the user's only input method), and a
        later good frame can start a new hold as usual.
        """
        if failures.failed(self._clock()):
            log.warning(
                "[facegesture] frames have failed for %g s; open holds were released. "
                "The switch keeps watching and works again once a frame succeeds.",
                _FAILED_FRAMES_RELEASE_S,
            )
            self._drain()

    # ------------------------------------------------------------------
    # Shared-camera path (ADR-v2-145)
    # ------------------------------------------------------------------

    def _run_shared(self) -> None:
        """Lease the shared camera, read its face channel, drive the same detectors."""
        lease = self._lease
        assert lease is not None
        try:
            lease.start()
        except Exception:
            log.warning("Face-gesture switch could not lease the shared camera; "
                        "continuing without it.", exc_info=True)
            return
        log.info(
            "Face-gesture switch watching %r on the shared camera (hold %.2f / release %.2f).",
            self._gesture, *self._switch.thresholds,
        )
        if getattr(self._cfg, "release_when_idle", False) is True:
            log.info("[facegesture] release_when_idle applies to the face switch's own "
                     "camera; the shared camera is not released while idle.")
        try:
            # Poll at twice the sampling rate and count each observation once (by its
            # timestamp), the Head-Pointer's pattern: polling at the camera's own rate would
            # alias against it and drop or repeat frames.
            poll = min(0.1, max(1.0 / 120.0, self._interval / 2.0))
            failures = _FailedFrames()
            while not self._stop_event.is_set():
                started = time.monotonic()
                try:
                    self._shared_step()
                except Exception:
                    # One bad frame must not end the user's only input method, but a
                    # run of them must not keep a hold open either (#816).
                    log.debug("face-gesture: shared frame failed", exc_info=True)
                    self._frame_failed(failures)
                else:
                    failures.good()
                self._stop_event.wait(max(0.0, poll - (time.monotonic() - started)))
        finally:
            self._drain()
            try:
                lease.stop()
            except Exception:
                log.debug("face-gesture: lease release failed", exc_info=True)
            log.info("Face-gesture switch stopped.")

    def _shared_step(self) -> None:
        """One poll of the lease: a fresh observation is one frame, silence is one per interval.

        A new fresh sample is counted once. No sample, or one older than ``max_age_s``, is the
        camera being blind: it feeds a "no reading" frame at the switch's own frame cadence, so
        the release debounce takes the same number of frames it does on the own-capture path
        and a stalled camera closes the microphone rather than holding it on the last value.
        """
        sample = self._lease.latest() if self._lease is not None else None
        now = self._clock()
        if sample is not None:
            age = now - sample.timestamp_s
            if 0.0 <= age <= self._max_age_s:
                if sample.timestamp_s == self._last_ts:
                    return  # already counted
                self._last_ts = sample.timestamp_s
                face = sample.face
                self._note_face_channel(face)
                self._feed_face(face, now)
                self._idle_due = now + self._interval
                return
        if now >= self._idle_due:
            self._idle_due = now + self._interval
            if sample is None:
                self._explain_if_failed()
            self._feed_face(None, now)

    def _feed_face(self, face, now: float) -> None:
        """One shared-camera frame through every watched gesture's detector.

        Dropped while :meth:`pause_camera` holds: a paused switch reads nothing.
        """
        with self._switch_lock:
            if self._paused.is_set():
                return
            if self._mapper.frame(has_signal=face is not None):
                self._discard_pending()
            for name, switch in self._switches.items():
                reading = gesture_reading(face, name, now_s=now, max_age_s=self._max_age_s)
                event = switch.update(reading.score, reading.confidence, now_s=now)
                if event is not None:
                    self._note_end(name, switch, event)
                    self._emit(name, event, reading.confidence)

    def _note_face_channel(self, face) -> None:
        """Say once, with the real cause, that this switch has nothing to read."""
        if face is not None and face.blendshapes:
            self._saw_blendshapes = True
            self._blind_samples = 0
            return
        if self._saw_blendshapes or self._warned_blind:
            return
        self._blind_samples += 1
        if self._blind_samples >= NO_BLENDSHAPE_WARN_AFTER:
            self._warned_blind = True
            log.warning(
                "[facegesture] the shared camera is delivering frames with no blendshape "
                "channel, so the face switch has nothing to read and will not fire. Gaze and "
                "head pose are unaffected."
            )

    def _explain_if_failed(self) -> None:
        """Say once, with the source's own reason, why there are no samples at all."""
        if self._explained or self._failure_reason is None:
            return
        try:
            reason = self._failure_reason()
        except Exception:
            return
        if reason:
            self._explained = True
            log.warning(
                "[facegesture] the shared camera is not running: %s. The face switch "
                "will not fire until it is.", reason,
            )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _build_landmarker(self):
        """The FaceLandmarker with blendshapes on, or None with a reason logged."""
        try:
            from mediapipe.tasks import python
            from mediapipe.tasks.python import vision

            from yazses.gaze.download import ensure_face_landmarker
        except ImportError as exc:
            log.warning(
                "Face-gesture switch is enabled but mediapipe is not installed (%s); "
                "run: yazses features enable facegesture", exc,
            )
            return None
        try:
            model = (getattr(self._cfg, "model_path", "") or "").strip() or str(
                ensure_face_landmarker()
            )
            opts = vision.FaceLandmarkerOptions(
                base_options=python.BaseOptions(model_asset_path=model),
                num_faces=1,
                output_face_blendshapes=True,
                running_mode=vision.RunningMode.IMAGE,
            )
            return vision.FaceLandmarker.create_from_options(opts)
        except Exception:
            log.warning("Face-gesture switch could not load the face model; "
                        "continuing without it.", exc_info=True)
            return None

    def _open_unless_paused(self):
        """One open attempt, or ``(None, None)`` while the camera is switched off."""
        with self._opening:
            # Read before the check, so a pause landing during the open marks this one.
            self._cap_pauses = self._pauses
            if self._paused.is_set():
                return None, None
            try:
                return self._open_camera()
            finally:
                self._attempted.set()

    def _open_camera(self):
        self._camera_failure = ""
        try:
            import cv2  # noqa: PLC0415 - optional dependency, probed at run time
        except ImportError as exc:
            log.warning("Face-gesture switch is enabled but opencv is not installed "
                        "(%s); run: yazses features enable facegesture", exc)
            self._camera_failure = "opencv is not installed"
            return None, None
        index = int(getattr(self._cfg, "camera_index", 0) or 0)
        if self._index_override is not None:
            index = self._index_override
        # An idle probe against a camera a call app holds fails every few seconds by design.
        failure_level = logging.DEBUG if self._probing else logging.WARNING
        try:
            cap = cv2.VideoCapture(index)
        except Exception:
            log.log(failure_level, "Face-gesture switch could not open camera %d.", index,
                    exc_info=True)
            self._camera_failure = f"could not open camera {index}"
            return None, None
        if not cap.isOpened():
            log.log(failure_level,
                    "Face-gesture switch could not open camera %d "
                    "(busy because another application holds it, or no permission).",
                    index)
            self._camera_failure = f"camera {index} is in use or permission was denied"
            cap.release()
            return None, None
        self._camera_open = True
        self._open_index = index
        self._idle.clear()
        if not self._probing:  # a probe is announced only if it finds a face
            log.info(camera_held_message(index))
        return cap, cv2

    def _asked_to_let_go(self) -> bool:
        """Whether the held capture must go: switched off now, or since it was opened."""
        return self._paused.is_set() or self._pauses != self._cap_pauses

    def _loop(self, landmarker, cap, cv2, mp, policy: CameraLeasePolicy | None = None) -> str:
        """Step until stopped or switched off (``""``), or until the camera is lost (why).

        With a *policy* (idle release, opt-in) it also returns ``""`` once
        ``policy.should_release`` says the camera has had no face for long enough; the
        caller tells that apart from a stop or a switch-off by asking the policy.
        """
        # Every heavy handle is injected rather than imported here: it keeps the
        # frame plumbing testable with fakes, which is the only way a mistake in
        # the three-deep MediaPipe result shape gets caught before a user's face.
        stuck = _StuckStep()
        watchdog, done = self._start_watchdog(stuck)
        try:
            return self._steps(landmarker, cap, cv2, mp, policy, stuck)
        finally:
            self._stop_watchdog(watchdog, done)

    def _steps(self, landmarker, cap, cv2, mp, policy, stuck: _StuckStep) -> str:
        """The body of :meth:`_loop`, run while its watchdog thread is up."""
        stall = ReadStall(max_step_s=_STALL_STEP_S)
        failures = _FailedFrames()
        while not self._stop_event.is_set() and not self._asked_to_let_go():
            started = time.monotonic()
            self._delivered = False
            face = False
            try:
                face = self._step(landmarker, cap, cv2, mp, stuck)
            except Exception:
                # One bad frame must not end the user's only input method. The
                # switch state is untouched, so a held gesture stays held -- until
                # the failures have lasted _FAILED_FRAMES_RELEASE_S (#816).
                log.debug("face-gesture: frame failed", exc_info=True)
                self._frame_failed(failures)
            else:
                failures.good()
            if self._delivered:
                stall.good()
            else:
                lost = lost_camera_reason(cap, self._open_index, stall, self._clock())
                if lost:
                    return lost
            if policy is not None:
                if face:
                    policy.note_face(self._clock())
                    if self._probing:  # the probe found someone: it is now a normal hold
                        self._probing = False
                        log.info(camera_held_message(self._open_index))
                elif policy.should_release(self._clock()):
                    return ""
            # Sleep on the stop event, so stop() is honoured within one frame
            # rather than after a full interval of an unrelated sleep.
            self._stop_event.wait(max(0.0, self._interval - (time.monotonic() - started)))
        return ""

    def _step(self, landmarker, cap, cv2, mp, stuck: _StuckStep | None = None) -> bool:
        """One frame through every watched gesture's detector, then out as intents.

        Returns whether a face was seen in the frame (what idle release is decided on).
        *stuck*, when given, times the step and its camera read for the watchdog.
        """
        # The read and the model run outside the lock: the watchdog needs it to end a
        # hold while one of them is the thing that hangs (#816). The step's timing ends
        # before the lock is taken, so the update below -- which may confirm a hold --
        # never runs while the watchdog could still count this step as stuck.
        if stuck is not None:
            stuck.begin_step(self._clock())
        try:
            shapes = self._blendshapes(landmarker, cap, cv2, mp, stuck)
        finally:
            if stuck is not None:
                stuck.end_step()
        with self._switch_lock:
            # Liveness and suppression first: a gate that has closed releases open holds
            # before this frame can start a new one, and a stop or re-arm since the last
            # frame drops every half-made gesture before this frame is counted.
            if self._mapper.frame(has_signal=shapes is not None):
                self._discard_pending()
            now = self._clock()
            for name, switch in self._switches.items():
                reading = self._reading_for(shapes, name)
                event = switch.update(reading.score, reading.confidence, now_s=now)
                if event is not None:
                    self._note_end(name, switch, event)
                    self._emit(name, event, reading.confidence)
        return shapes is not None

    def _blendshapes(
        self, landmarker, cap, cv2, mp, stuck: _StuckStep | None = None
    ) -> dict[str, float] | None:
        """The first face's ``{category: score}`` for this frame, or None if there is none.

        An exception (camera, model) propagates: the loop treats the frame as lost and
        leaves every detector untouched.
        """
        ok, frame = self._read_frame(cap, stuck)
        if not ok or frame is None:
            return None
        self._delivered = True
        if self._frame_observer is not None:
            self._frame_observer(self._open_index, frame)
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb)
        result = landmarker.detect(image)
        shapes = getattr(result, "face_blendshapes", None)
        if not shapes:
            return None
        return blendshape_scores(shapes[0])

    def _read_frame(self, cap, stuck: _StuckStep | None):
        """``cap.read()``, timed against the tight read bound when *stuck* is given (#816).

        ``end`` runs as soon as the read returns or raises, before any of the frame's
        processing, so a slow model is held only to the loose whole-step bound and never
        to the read's.
        """
        if stuck is None:
            return cap.read()
        stuck.begin(self._clock())
        try:
            return cap.read()
        finally:
            stuck.end()

    @staticmethod
    def _reading_for(shapes: dict[str, float] | None, gesture: str) -> Reading:
        """One gesture as ``(score, confidence)`` -- two inputs, never one number.

        The landmarker's Python result carries no per-face confidence, only the fact that
        a face cleared its presence threshold, so a frame with a face reports that bound
        (:data:`DEFAULT_PRESENCE_CONFIDENCE`, a documented lower bound and not a
        measurement) and a frame without one reports None. A graded confidence needs a
        source that has one; the shared perception layer is where that will arrive.
        """
        if shapes is None:
            return Reading(None, None)
        score = gesture_score(shapes, gesture)
        if score is None:
            return Reading(None, None)
        return Reading(score, DEFAULT_PRESENCE_CONFIDENCE)

    def _reading(self, landmarker, cap, cv2, mp) -> Reading:
        """The primary gesture's reading for one frame (calibration and tests)."""
        return self._reading_for(self._blendshapes(landmarker, cap, cv2, mp), self._gesture)

    def _score(self, landmarker, cap, cv2, mp) -> float | None:
        """The score half of :meth:`_reading` (kept for callers that want only that)."""
        return self._reading(landmarker, cap, cv2, mp).score

    def collect_readings(
        self, landmarker, cap, cv2, mp, seconds: float,
        sleep: Callable[[float], None] = time.sleep,
    ) -> list[Reading]:
        """Sample ``seconds`` of frames for calibration; one bad frame is no reading.

        The same frame path the switch runs on, so a baseline is measured on exactly what
        the switch will later see. Frames are consumed and dropped; only the numbers are
        returned (ADR-011).
        """
        frames = max(1, int(float(seconds) / self._interval))
        out: list[Reading] = []
        for _ in range(frames):
            try:
                out.append(self._reading(landmarker, cap, cv2, mp))
            except Exception:
                log.debug("face-gesture: calibration frame failed", exc_info=True)
                out.append(Reading(None, None))
            sleep(self._interval)
        return out

    def _note_end(self, gesture: str, switch: GestureSwitch, event: str) -> None:
        """Say, with the limit and the threshold, that the stuck-open guard ended a hold."""
        if event != "end" or switch.last_end_reason != "max_hold":
            return
        log.warning(
            "[facegesture] %r was held for %g s (max_hold_s) and was released. It re-arms "
            "once your face scores below release_threshold %.2f. If that is your relaxed "
            "face, it cannot let go: run `yazses doctor` or `yazses facegesture calibrate`.",
            gesture, switch.max_hold_s, switch.thresholds[1],
        )

    def _emit(self, gesture: str, event: str, confidence: float | None) -> None:
        """Hand one intent to the sink without letting it kill the capture thread.

        This is the whole of the backend's output: a :class:`SwitchIntent`. What it
        causes is the sink's business (ADR-v2-147).
        """
        try:
            self._sink(make_intent(gesture, event, confidence))
        except Exception:
            log.warning("face-gesture: %s intent sink raised", event, exc_info=True)

    def _fire(self, event: str) -> None:
        """Emit the primary gesture's ``start``/``end`` as an intent."""
        self._emit(self._gesture, event, None)
