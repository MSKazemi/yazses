"""Runtime look-to-pane targeting — sample gaze, pick a window, focus it.

Wires the three parts the daemon calls at hold-start: the gaze backend (one
``(yaw, pitch)`` sample), the persisted calibration map, and the desktop backend
(window list + focus). It applies the pure :mod:`~yazses.gaze.route` policy —
route to the looked-at window only when gaze is confident and lands on a window,
else leave the focused window untouched so uncertain gaze never misroutes.

Frames live only inside ``backend.estimate()`` (in-RAM, never stored — ADR-011).

An optional semantic-grounding seam (ADR-v2-151 phase P2) sits beside that policy: when
a grounder is injected, a *confident, gaze-routed* burst also asks it what the user was
looking at inside the window. It is additive in the strict sense — the route decision is
computed first and is never revisited, so with no grounder (every install today) this
file behaves exactly as it did before, and with one the worst case is an abstention.
"""
from __future__ import annotations

import logging

from yazses.gaze.grounded import RefinedTarget, refine
from yazses.gaze.route import RouteDecision, route_target
from yazses.gaze.zones import resolve_window
from yazses.grounding import GroundingResult

log = logging.getLogger(__name__)


class GazeTargeter:
    """Focus the window the user is looking at, for the next dictation."""

    def __init__(
        self,
        backend,
        calibration,
        desktop,
        confidence_min: float = 0.5,
        topology_guard=None,
        grounder=None,
        camera=None,
    ) -> None:
        self._backend = backend
        self._calibration = calibration
        self._desktop = desktop
        self._confidence_min = confidence_min
        #: Optional :class:`~yazses.gaze.topology.SessionTopologyGuard`. When the
        #: desktop is rearranged mid-session the calibration file does not change,
        #: so the startup check cannot see it; ADR-v2-149 requires routing to stop
        #: rather than reuse coefficients (and window rectangles) from the old
        #: layout. None keeps the pre-ADR behaviour for callers that do not wire it.
        self._topology_guard = topology_guard
        self._suspension_logged = False
        #: Optional :class:`~yazses.gaze.camera_binding.CameraBinding`. While the live
        #: camera is not the calibrated one (``yazses camera use``), the focused window
        #: is kept, as with no calibration at all (#924).
        self._camera = camera
        #: Told the camera index whenever gaze lets go of a camera that is not the
        #: calibrated one (:meth:`set_frame_observer`).
        self._discard_frames = None
        #: Optional :class:`~yazses.gaze.grounded.GazeGrounder`. None on every install
        #: today — ADR-v2-151 ships no platform semantic source until its coverage
        #: study lands — and None is what keeps the window-level path untouched, so
        #: the absent case is the default rather than a configuration.
        self._grounder = grounder
        #: The decision from the most recent retarget() — the burst's gaze
        #: snapshot that deixis commands ("close this") resolve against.
        self.last_decision: RouteDecision | None = None
        #: True when the most recent retarget() asked the desktop to focus another
        #: window. The daemon then drops its "scratch that" history, which counts
        #: backspaces in the window that had focus before.
        self.last_activated = False
        #: The grounding answer for that same burst, or None when grounding did not
        #: run (no grounder, no confident gaze route) or could not answer. Cleared at
        #: the top of every retarget() so a previous burst's entity can never be read
        #: as this one's — a stale exact target is worse than no exact target.
        self.last_grounding: GroundingResult | None = None
        #: Set by :meth:`pause_camera`, cleared by :meth:`resume_camera`. While set no
        #: sample is taken and the focused window is kept, on either camera path: a backend
        #: on the shared source has no device of its own to release (#1017).
        self._camera_paused = False

    @property
    def calibration(self):
        """The calibration map routing is using right now."""
        return self._calibration

    def set_calibration(self, calibration) -> None:
        """Switch to a new calibration map (a verified implicit refinement, #398).

        A plain attribute assignment on purpose: ``retarget`` reads ``self._calibration``
        once per call, so a swap lands between two holds and never inside one, and there
        is nothing to lock. The caller persists the map *before* calling this.
        """
        self._calibration = calibration

    def _sample(self) -> tuple[tuple[float, float] | None, float]:
        """One gaze sample as ``(point, confidence)``.

        Backends exposing ``estimate_sample`` (mediapipe) report a real per-frame
        confidence, so ``[gaze] confidence_min`` gates routing on frame quality.
        Backends with only ``estimate`` (l2cs) gate confidence internally and
        return None below threshold, so a returned sample counts as confident.
        """
        sampler = getattr(self._backend, "estimate_sample", None)
        if sampler is not None:
            sample = sampler()
            if sample is None:
                return None, 0.0
            return sample.point, sample.confidence
        gaze = self._backend.estimate()
        return (None, 0.0) if gaze is None else (gaze, 1.0)

    def _sample_calibrated_camera(self) -> tuple[tuple[float, float] | None, float]:
        """:meth:`_sample`, but only from the camera the calibration was made on.

        No sample is taken while another camera is live, and one that a switch happened
        during is discarded: it may be either camera's. Both reads re-check the camera's
        identity where the system lists cameras without opening them, so a replug or the
        backend's own reopen onto another camera is caught here too (#924). While the
        check fails the backend's own device is released: no read will fail to release it,
        and a handle kept on a pulled camera makes it come back under another index.
        """
        if self._camera is None:
            return self._sample()
        token = self._camera.token(verify=True)
        if token is not None:
            sample = self._sample()
            after = self._camera.token(verify=True)
            if after == token:
                return sample
            token = after
        if token is None:
            self.release_unmatched_camera()
        return None, 0.0

    def release_unmatched_camera(self) -> None:
        """Let go of the backend's own device because it is not the calibrated camera.

        What a frame observer collected from it is discarded too. A backend on the shared
        source has nothing of its own to release. Never raises.
        """
        index = self.camera_index
        if self._discard_frames is not None and index is not None:
            self._discard_frames(index)
        fn = getattr(self._backend, "release_camera", None)
        if fn is None:
            return
        from yazses.gaze.camera_binding import RELEASED_REASON

        try:
            fn(RELEASED_REASON)
        except Exception:
            log.warning("Gaze could not release the camera.", exc_info=True)

    def forget(self) -> None:
        """Drop what the last retarget() remembered, so no later command acts on it.

        A gaze target belongs to the hold it was sampled in and is never replayed
        (ADR-v2-148): called at the start of every retarget(), and by the daemon when a
        hold is not allowed to sample at all.
        """
        self.last_decision = None
        self.last_grounding = None
        self.last_activated = False

    def retarget(self, activate: bool = True) -> RouteDecision:
        """Sample gaze, remember the decision, and (optionally) focus the target.

        No confident gaze (no face / low confidence) or a point outside every
        window falls back to the focused window and changes nothing.
        ``activate=False`` snapshots the decision without focusing — used when
        only deixis is enabled (``[gaze] route_dictation`` off), so "close this"
        still knows the looked-at window but dictation stays put.

        A suspended topology guard short-circuits all of that: no camera sample is
        taken and the focused window is kept, because a calibration made on the
        previous monitor arrangement would answer confidently and wrongly.

        When a semantic grounder is injected *and* the decision came from confident
        gaze, the same sample is then grounded (ADR-v2-151). That runs strictly after
        the routing decision is final and cannot change it: an exact element is an
        addition to the answer, never a correction of it.
        """
        self.forget()  # first: a call below that raises must not leave the old target
        focused = self._desktop.focused_window()
        if self._topology_guard is not None and self._topology_guard.suspended():
            if not self._suspension_logged:
                # Once per suspension, not once per hold: the state is sticky until a
                # recalibration clears it, and a line per dictation would bury it.
                self._suspension_logged = True
                check = getattr(self._topology_guard, "last_check", None)
                log.warning(
                    "Gaze routing suspended — %s. Run `yazses gaze calibrate`.",
                    check.reason if check is not None else "the display layout changed",
                )
            decision = route_target(None, 0.0, focused, confidence_min=self._confidence_min)
            self.last_decision = decision
            return decision
        self._suspension_logged = False
        if self._camera_paused:
            # `camera off`, or `handsfree pause` with the global stop off: gaze does not act.
            decision = route_target(None, 0.0, focused, confidence_min=self._confidence_min)
            self.last_decision = decision
            return decision
        gaze, confidence = self._sample_calibrated_camera()
        if gaze is None:
            decision = route_target(None, 0.0, focused, confidence_min=self._confidence_min)
            self.last_decision = decision
            return decision

        yaw, pitch = gaze
        windows = self._desktop.list_windows()
        resolved = resolve_window(self._calibration, yaw, pitch, windows)
        decision = route_target(
            resolved, confidence, focused, confidence_min=self._confidence_min
        )
        if (
            activate
            and decision.used_gaze
            and decision.target is not None
            and decision.target != focused
        ):
            self.last_activated = True  # set first: a failing call may still have moved focus
            try:
                self._desktop.activate(decision.target)
                log.info("Gaze routed dictation to window %s", decision.target)
            except Exception as exc:  # focus is best-effort; never break dictation
                log.warning("Gaze re-focus failed (%s); using focused window.", exc)
                decision = route_target(None, 0.0, focused, confidence_min=self._confidence_min)
        if self._grounder is not None and decision.used_gaze and decision.target is not None:
            self.last_grounding = self._ground(decision.target, yaw, pitch, confidence)
        self.last_decision = decision
        return decision

    def _ground(self, window_id, yaw: float, pitch: float, confidence: float):
        """Ask the injected grounder about this sample; never raise. Best-effort.

        Only reached for a confident, gaze-routed decision, which is the precondition
        the whole seam rests on: a low-confidence sample and a gaze point that landed
        outside every window both fall back to the focused window, and refining *into*
        a window the user was not looking at would be the wrong-target error ADR-v2-151
        is written to avoid. So the low-confidence path does not merely ignore the
        answer — it never asks, and no semantic source is touched.

        The screen point is predicted again rather than threaded out of the routing
        path above: ``predict`` is pure, so the second call returns the same pair, and
        the existing code stays character-for-character what it was.

        :class:`~yazses.gaze.grounded.GazeGrounder` already isolates a failing semantic
        source. This second catch is for the grounder *object* — a future caller can
        pass anything, and a duck-typed seam that can raise into ``retarget`` would put
        a crash between the hold and the dictation.
        """
        try:
            x, y = self._calibration.predict(yaw, pitch)
            return self._grounder.ground(
                window_id=window_id, point=(float(x), float(y)), confidence=confidence
            )
        except Exception:
            log.debug("Gaze grounding seam failed; window-level target kept.", exc_info=True)
            return None

    def refined_target(self) -> RefinedTarget:
        """The burst's target as a consumer should read it: window, plus entity if earned.

        One call so that no consumer has to reimplement the rule. The window is always
        the routing decision's, unchanged; ``is_exact`` is True only for a grounded
        result, so a deixis action, a confirm gate or a planner that asks this question
        gets today's window-level answer in every other case.
        """
        return refine(self.last_decision, self.last_grounding)

    def window_action(self, action: str, window_id) -> bool:
        """Perform a deixis window action ("focus"/"close"/"minimize") on the desktop.

        Returns False when the desktop backend lacks the operation, so callers
        can report honestly instead of silently doing nothing.
        """
        method = {"focus": "activate", "close": "close", "minimize": "minimize"}.get(action)
        if method is None:
            return False
        op = getattr(self._desktop, method, None)
        if op is None:
            return False
        op(window_id)
        return True

    # -- camera on/off switch (perception/switch.py). A backend on the shared source has
    # no such methods and is suspended through the source instead; the targeter's own
    # flag stops routing on both paths.

    def pause_camera(self) -> None:
        """Release the backend's own capture device and keep off it; route nothing until resumed."""
        self._camera_paused = True
        fn = getattr(self._backend, "pause_camera", None)
        if fn is not None:
            fn()

    def set_camera_index(self, index: int) -> None:
        fn = getattr(self._backend, "set_camera_index", None)
        if fn is not None:
            fn(index)

    def set_frame_observer(self, observer, discard=None) -> None:
        """Show the backend's own frames to *observer* (the covered-camera check, #923).

        ``discard(index)`` is called when :meth:`release_unmatched_camera` runs: frames
        read before that say nothing about the camera gaze will read next (#924). It must
        not raise.
        """
        self._discard_frames = discard
        fn = getattr(self._backend, "set_frame_observer", None)
        if fn is not None:
            fn(observer)

    def resume_camera(self) -> None:
        self._camera_paused = False
        fn = getattr(self._backend, "resume_camera", None)
        if fn is not None:
            fn()

    @property
    def camera_index(self) -> int | None:
        """The backend's own camera, or None on the shared source."""
        return getattr(self._backend, "camera_index", None)

    @property
    def camera_held(self) -> bool:
        return bool(getattr(self._backend, "camera_held", False))

    @property
    def camera_failure(self) -> str:
        return str(getattr(self._backend, "camera_failure", "") or "")

    def close(self) -> None:
        """Release the camera held by the backend."""
        try:
            self._backend.close()
        except Exception:
            pass
