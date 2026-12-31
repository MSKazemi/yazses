"""MediaPipe FaceLandmarker gaze backend (opencv + mediapipe — pip-installable).

A lightweight, CPU-only, fully-offline alternative to the L2CS backend: MediaPipe's
FaceLandmarker gives 478 landmarks including the iris centres, and the iris offset
within each eye is a stable 2D signal that tracks where you look. That raw offset
is what :meth:`estimate` returns — the calibration step fits the affine map from it
to screen coordinates, so no explicit angle model is needed (look-to-PANE is coarse
by design). The camera is opened lazily and frames are processed in-RAM, never
stored or transmitted (ADR-011).
"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

from yazses.perception.camera import (
    ReadStall,
    camera_held_message,
    drain_buffered,
    lost_camera_reason,
    reopen_failure,
    reopened_status,
)

# The iris-offset arithmetic (landmark indices, eye-width normalisation, left/right
# agreement) lives in ``yazses.perception.derive`` -- the shared camera source derives
# its gaze channel with the same functions, so there is one copy instead of two that
# drift (#396). This backend is the *own-camera* path: still used by the calibration
# CLI, by installs with ``[perception]`` off, and wherever the shared source is not
# allowed to serve gaze.

#: Seconds to leave a camera that would not open alone before trying it again.
_OPEN_BACKOFF_S = 5.0

#: Failed reads in a row before the camera is given up. A hold reads one frame, so this
#: is five holds without a picture; the failures must also span ``STALL_TIMEOUT_S``, so
#: back-to-back reads during warm-up (calibration) do not count as a loss. Not measured.
_STALL_READS = 5

#: A device left unread this long has old frames queued, to be drained before a read.
_IDLE_DRAIN_S = 0.2

#: Longest :meth:`close` waits for a read in progress before leaving the device held.
_CLOSE_WAIT_S = 2.0

log = logging.getLogger(__name__)


class MediapipeGazeBackend:
    """Webcam gaze estimator over MediaPipe FaceLandmarker (normalised iris offset)."""

    def __init__(self, config) -> None:
        import cv2  # optional, pip-install
        import mediapipe as mp
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision

        from yazses.gaze.download import ensure_face_landmarker

        self._cv2 = cv2
        self._mp = mp
        self._camera_index = config.camera_index
        self._cap = None
        self._camera_off = False
        self._camera_failure = ""
        self._camera_lock = threading.RLock()
        model = getattr(config, "model_path", "") or str(ensure_face_landmarker())
        opts = vision.FaceLandmarkerOptions(
            base_options=python.BaseOptions(model_asset_path=model),
            num_faces=1,
            running_mode=vision.RunningMode.IMAGE,
        )
        self._landmarker = vision.FaceLandmarker.create_from_options(opts)

    @property
    def name(self) -> str:
        return "mediapipe"

    #: Earliest ``time.monotonic()`` at which a failed open may be retried.
    _open_retry_at = 0.0
    #: When the held device was opened or last read, on ``_clock``.
    _read_at = 0.0
    #: The index the held device was opened with, for the release log line.
    _open_index = 0
    #: The current run of failed reads on the held device, or None before the first read.
    _stall: ReadStall | None = None
    #: Times that run; replaced in tests.
    _clock = staticmethod(time.monotonic)
    #: Why the camera was given up, kept until a picture arrives or another is chosen.
    _lost = ""
    #: The covered-camera check (#923): measures own-capture frames, keeps none.
    _frame_observer: Callable[[int, object], None] | None = None
    #: Names the other feature that owns a camera index, or ``""``; set by the daemon.
    _camera_owner: Callable[[int], str] | None = None

    def set_camera_owner_check(self, owner_of: Callable[[int], str]) -> None:
        """Ask ``owner_of(camera_index)`` before using a camera (ADR-v2-145).

        This is the own-capture path: `camera use` can move it onto a camera that
        another feature owns. It stays off that camera instead of opening it again.
        """
        self._camera_owner = owner_of

    def _refuse_owned_camera(self) -> bool:
        """Release and report when another feature owns the camera. Lock held."""
        owner = "" if self._camera_owner is None else self._camera_owner(self._camera_index)
        if not owner:
            return False
        reason = (
            f"camera {self._camera_index} is already owned by {owner}, and gaze with its "
            "own capture cannot share it; turn that feature off, give gaze another camera, "
            "or enable [perception] with the same camera_index as [gaze] and restart"
        )
        if reason != self._camera_failure:  # once, not on every hold
            log.warning("Gaze stays off the camera: %s.", reason)
        self.close()
        self._camera_failure = reason
        return True

    def _ensure_camera(self):
        with self._camera_lock:
            if self._camera_off:
                return None  # switched off at runtime (perception/switch.py): hold nothing
            if self._refuse_owned_camera():
                return None
            if self._cap is None:
                if time.monotonic() < self._open_retry_at:
                    return None  # it failed a moment ago: do not retry on every frame
                self._cap = self._cv2.VideoCapture(self._camera_index)
                if not self._cap.isOpened():
                    self._camera_failure = reopen_failure(
                        self._lost,
                        f"camera {self._camera_index} is in use or permission was denied",
                    )
                    self._cap.release()
                    self._cap = None
                    self._open_retry_at = time.monotonic() + _OPEN_BACKOFF_S
                    return None
                self._camera_failure = reopened_status(self._lost)
                self._open_index = self._camera_index
                self._stall = None  # a new device starts with a clean count
                self._read_at = self._clock()  # and with nothing old queued
                log.info(camera_held_message(self._open_index))
            return self._cap

    def _read_frame(self):
        """One frame, read under the camera lock so a pause cannot release it mid-read."""
        with self._camera_lock:
            cap = self._ensure_camera()
            if cap is None:
                return None
            ok, frame = False, None
            try:
                if self._clock() - self._read_at > _IDLE_DRAIN_S:
                    drain_buffered(cap, self._clock)  # else this hold sees the last one
                ok, frame = cap.read()
                self._read_at = self._clock()
            finally:  # a read that raises counts too, and still reaches the caller
                self._note_read(cap, ok and frame is not None)
            index = self._open_index
        if not ok or frame is None:
            return None
        if self._frame_observer is not None:  # outside the lock: it needs no device
            self._frame_observer(index, frame)
        return frame

    def _note_read(self, cap, delivered: bool) -> None:
        """Give up a camera that stopped delivering; the caller holds the camera lock.

        An unplugged or taken camera answers every read with a failure, forever. The
        device is released and ``camera on``, or the next hold after the backoff, opens it
        again. The reason stays in ``camera status`` until a picture arrives.
        """
        if self._stall is None:
            self._stall = ReadStall(min_reads=_STALL_READS)
        if delivered:
            self._stall.good()
            self._lost = self._camera_failure = ""
            return
        reason = lost_camera_reason(cap, self._open_index, self._stall, self._clock())
        if reason:
            log.warning("Gaze released the camera: %s.", reason)
            self.close()
            self._lost = self._camera_failure = reason
            self._open_retry_at = time.monotonic() + _OPEN_BACKOFF_S

    # -- camera on/off switch (perception/switch.py) ---------------------------

    def set_frame_observer(self, observer: Callable[[int, object], None] | None) -> None:
        """Call ``observer(camera_index, frame)`` for each own-capture frame (#923).

        It must not keep the frame, block or raise.
        """
        self._frame_observer = observer

    def pause_camera(self) -> None:
        """Release the device and stay off it until :meth:`resume_camera`."""
        with self._camera_lock:
            self._camera_off = True
            self.close()

    def set_camera_index(self, index: int) -> None:
        """Open camera *index* at the next (re)open."""
        with self._camera_lock:
            if int(index) != self._camera_index:
                self._lost = self._camera_failure = ""  # they were about the other camera
            self._camera_index = int(index)
            self._open_retry_at = 0.0

    def resume_camera(self) -> None:
        """Reopen the device now, so ``camera status`` is truthful and a failure is reported.

        A busy or denied camera is recorded in :attr:`camera_failure`, never raised.
        """
        with self._camera_lock:
            self._camera_off = False
            self._open_retry_at = 0.0  # an explicit "camera on" always tries now
            try:
                self._ensure_camera()
            except Exception as exc:  # a driver error must not reach the switch
                self._camera_failure = reopen_failure(
                    self._lost, f"could not open camera {self._camera_index}: {exc}"[:200]
                )
                self._cap = None
                self._open_retry_at = time.monotonic() + _OPEN_BACKOFF_S

    @property
    def camera_index(self) -> int:
        return self._camera_index

    @property
    def camera_held(self) -> bool:
        return self._cap is not None

    @property
    def camera_failure(self) -> str:
        return self._camera_failure

    def estimate(self) -> tuple[float, float] | None:
        sample = self.estimate_sample()
        return None if sample is None else sample.point

    def estimate_sample(self):
        """One gaze estimate with a real per-frame confidence, or None.

        Confidence comes from left/right eye agreement: the two eyes measure the
        same gaze independently, so their disagreement is a per-frame landmark
        quality signal (blur, extreme pose, occlusion). This is what makes
        ``[gaze] confidence_min`` effective for the default backend.
        """
        from yazses.gaze.confidence import GazeSample
        from yazses.perception.derive import derive_gaze

        frame = self._read_frame()
        if frame is None:
            return None
        rgb = self._cv2.cvtColor(frame, self._cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        try:
            result = self._landmarker.detect(image)
        except Exception:
            return None
        if not getattr(result, "face_landmarks", None):
            return None
        # Timestamp 0.0: a GazeSample carries none, and derive_gaze only validates it.
        signal = derive_gaze(result.face_landmarks[0], 0.0)
        if signal is None:
            return None
        return GazeSample(signal.raw_x, signal.raw_y, signal.confidence)

    def release_camera(self, why: str) -> None:
        """Give up a held device that gaze must not use, and say *why* in the status.

        Nothing held, nothing to do. As in :meth:`close`, a device whose read does not
        return in time stays held; the next call tries again.
        """
        if not self._camera_lock.acquire(timeout=_CLOSE_WAIT_S):
            log.warning("Gaze left camera %d open: a read from it has not returned.",
                        self._open_index)
            return
        try:
            if self._cap is None:
                return
            reason = f"camera {self._open_index} was released: {why}"
            log.warning("Gaze released the camera: %s.", reason)
            self.close()
            self._lost = self._camera_failure = reason
        finally:
            self._camera_lock.release()

    def close(self) -> None:
        """Release the device, unless a read of it does not return in time.

        Daemon shutdown calls this, and a hung driver must not hold up the steps after
        it. The device is then left to process exit.
        """
        # The lock: never release under a read, and never twice.
        if not self._camera_lock.acquire(timeout=_CLOSE_WAIT_S):
            log.warning("Gaze left camera %d open: a read from it has not returned.",
                        self._open_index)
            return
        try:
            cap, self._cap = self._cap, None
            if cap is None:
                return
            try:
                cap.release()
            except Exception:  # a dead device may refuse; it is dropped either way
                log.debug("gaze: camera release failed", exc_info=True)
            log.info(camera_held_message(self._open_index, released=True))
        finally:
            self._camera_lock.release()
