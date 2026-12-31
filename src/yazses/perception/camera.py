"""The webcam behind the shared source, as the narrowest thing a camera can be.

``src/yazses/perception/source.py`` counts camera opens because ADR-v2-145's
architectural gate is a number — one physical camera owner per daemon, whatever
happens to be enabled. That count is only worth something if the object it counts
is the one that actually touches the device, which is this: an ``open`` that builds
exactly one ``cv2.VideoCapture``, a ``read`` that returns a frame or ``None``, and a
``close`` that releases it.

There is deliberately nothing else here. No conversion (the processor does that,
because it is the half that knows what the model wants), no retry (the source
contains failures and the user is told), no resolution or format negotiation (that
is tuning, and tuning belongs with the measurement the ADR asks for). Everything
this module could usefully grow is something another file already owns.

:func:`probe_camera_cover` is the one other way in: the brief look the covered-camera
check takes at a camera it released (#923). :class:`ReadStall` and
:func:`lost_camera_reason` are the "this camera is gone" rule for the features that hold
a device of their own (gaze, the face switch), kept beside the one the source uses.

``cv2`` is the ``gaze`` extra and is imported inside :meth:`OpenCVFrameCapture.open`
and :func:`probe_camera_cover` (AGENTS.md rule 3): a base install imports this module
fine and only opening a camera needs the package, which is exactly the point at which
a missing extra is a thing the user can be told about.
"""
from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from typing import Any

from yazses.perception.cover import PROBE_WINDOW_S, ProbeJudge, frame_stats

__all__ = [
    "STALL_TIMEOUT_S",
    "OpenCVFrameCapture",
    "ReadStall",
    "lost_camera_reason",
    "opencv_capture_factory",
    "probe_camera_cover",
    "reopen_failure",
    "reopened_status",
]

log = logging.getLogger(__name__)


def camera_held_message(index: int, *, released: bool = False) -> str:
    """The one-line log text for a camera YazSes has taken or handed back.

    Pure, so the wording lives in one place for every module that holds the device.
    While held, a video-call app reports "camera not available" and nothing else
    says why; the line names the cause and the way out (issue #922).
    """
    if released:
        return f"camera {int(index)} released; other applications can use it again"
    return (
        f"holding camera {int(index)}: other applications (video calls) cannot use it "
        "until YazSes releases it - run `yazses camera off` (dictation keeps working), "
        "and `yazses camera on` to take it back"
    )

#: Seconds without a single good frame before the camera is declared gone.
#: PROVISIONAL -- chosen, not measured. It has to outlast a webcam's warm-up (auto
#: exposure and focus settle in ~1-2 s on the cameras in common use) and still be short
#: enough that a pulled cable or a device another program took is reported while the user
#: is looking. It is a module constant and not a config key on purpose: a new key is a
#: public-interface change (AGENTS.md, L3), and a number nobody has measured should not be
#: one. Some platforms' monotonic clock counts a suspend (Windows does), so the shared
#: capture caps what one pause between two failed reads can add (:class:`ReadStall`).
STALL_TIMEOUT_S = 5.0

#: Why a camera that stopped answering is usually gone, when nothing better is known.
_GONE = "it was unplugged or taken by another application"

#: The fewest failed reads that can end the shared capture's stream. One is never enough:
#: the first read after a wake-up can fail on its own.
_MIN_FAILED_READS = 3

#: Seconds between two reads of a probe.
_PROBE_PAUSE_S = 0.1

#: Said when the OS probe could not add anything.
_GENERIC_OPEN_FAILURE = (
    "it may be in use by another application, or the OS may not have granted "
    "camera permission"
)


def _disconnected_message(index: int, why: str = _GONE) -> str:
    return f"camera {int(index)} disconnected — {why}"


def _stalled_message(index: int, seconds: float, why: str = _GONE) -> str:
    return f"camera {int(index)} delivered no frame for {seconds:g}s — {why}"


class ReadStall:
    """An unbroken run of failed reads from a feature's *own* capture, and when it is too long.

    Pure: the caller passes the time. The run is too long once it holds at least
    ``min_reads`` failures **and** has lasted ``timeout_s`` from the first of them; one
    good frame ends it. Timing from the first failure, not from the last good frame, is
    what suits a feature that does not read continuously: after an idle hour one dropped
    frame is still one dropped frame.

    ``max_step_s`` is the most that one pause between two failures adds to that time. A
    feature that reads continuously sets it, so that a suspend (which some platforms'
    monotonic clock counts) cannot use up the timeout between two reads. Slow reads
    still add up, so a camera that never answers again is given up in the end.
    """

    def __init__(
        self,
        *,
        min_reads: int = 1,
        timeout_s: float = STALL_TIMEOUT_S,
        max_step_s: float = math.inf,
    ) -> None:
        self.timeout_s = float(timeout_s)
        self._min_reads = int(min_reads)
        self._max_step_s = float(max_step_s)
        self._last = 0.0
        self._lasted = 0.0
        self._reads = 0

    def good(self) -> None:
        """A frame arrived."""
        self._reads = 0

    def failed(self, now: float) -> bool:
        """Count one failed read at *now*; True when the camera should be given up."""
        if self._reads == 0:
            self._lasted = 0.0
        else:
            self._lasted += min(now - self._last, self._max_step_s)
        self._last = now
        self._reads += 1
        return self._reads >= self._min_reads and self._lasted >= self.timeout_s


def lost_camera_reason(capture: object, index: int, stall: ReadStall, now: float) -> str:
    """After a failed read of *capture*: why to release camera *index*, or ``""`` to keep it.

    The own-capture form of the two checks :meth:`OpenCVFrameCapture.read` makes: a
    capture that reports itself closed is gone at once, otherwise *stall* decides.
    """
    try:
        is_open = getattr(capture, "isOpened", None)
        closed = is_open is not None and not is_open()
    except Exception:  # noqa: BLE001 - a broken driver answer leaves the timed rule
        closed = False
    if closed:
        return _disconnected_message(index)
    if stall.failed(now):
        return _stalled_message(index, stall.timeout_s)
    return ""


def reopen_failure(lost: str, why: str) -> str:
    """The status after a failed open: *why*, unless a camera was given up before it.

    Then *lost*, the reason it was given up, stays: "in use or permission was denied"
    would be a guess about a camera that was, say, unplugged.
    """
    return f"{lost}; it could not be reopened" if lost else why


def reopened_status(lost: str) -> str:
    """The status after a successful open: ``""``, unless *lost* still awaits a picture."""
    return f"{lost}; opened again, no picture yet" if lost else ""


#: Frames a driver keeps for a reader that stopped reading (OpenCV's V4L2 default).
_QUEUED_FRAMES = 4

#: A grab that took this long waited for the camera, so nothing old was left queued.
_LIVE_GRAB_S = 0.015


def drain_buffered(capture: object, clock: Callable[[], float]) -> None:
    """Throw away the frames *capture* queued while nobody was reading it.

    A camera held open between reads hands out its oldest queued frame first: the
    picture from just after the last read, however long ago that was. Call this before
    a read that must show the present. It stops at the first grab that had to wait, so
    a driver that queues nothing costs one frame interval.
    """
    grab = getattr(capture, "grab", None)
    if grab is None:
        return
    for _ in range(_QUEUED_FRAMES):
        started = clock()
        if not grab() or clock() - started >= _LIVE_GRAB_S:
            return


def _default_explain() -> str:
    """Ask `cameraperm` why, after a failure. Imported here: it is the failure path."""
    from yazses.cameraperm import explain_open_failure

    return explain_open_failure()


class OpenCVFrameCapture:
    """``FrameCapture`` over one ``cv2.VideoCapture``. One device, opened once.

    Constructing it touches nothing — the device is acquired by :meth:`open`, which
    is what lets the source open the camera on the first lease rather than on the
    first daemon start.
    """

    def __init__(
        self,
        index: int = 0,
        *,
        explain: Callable[[], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        stall_s: float = STALL_TIMEOUT_S,
    ) -> None:
        self._index = int(index)
        self._capture: object | None = None
        self._explain = explain if explain is not None else _default_explain
        self._clock = clock
        self._stall_s = float(stall_s)
        #: The current run of failed reads; replaced on every open.
        self._stall = self._new_stall()

    def _new_stall(self) -> ReadStall:
        return ReadStall(
            min_reads=_MIN_FAILED_READS,
            timeout_s=self._stall_s,
            max_step_s=self._stall_s / (_MIN_FAILED_READS - 1),
        )

    def __repr__(self) -> str:
        return f"OpenCVFrameCapture(index={self._index}, open={self._capture is not None})"

    @property
    def index(self) -> int:
        """Which camera this capture is for — the configured device index."""
        return self._index

    def open(self) -> None:
        """Acquire the device, or raise with a reason the source can report.

        Opening an already-open capture is a no-op rather than a second device: the
        source opens once per lifetime of an open and this class is the last place
        that could turn a bookkeeping slip into two camera handles.

        ``cv2.VideoCapture`` does not raise for a camera that is missing, busy or
        refused by the OS — it returns an object whose ``isOpened()`` is false — so
        that is checked and turned into an exception here. Left unchecked it would
        be a source that looks ``RUNNING`` and reads nothing but dropped frames,
        which is the failure mode that tells the user nothing.
        """
        if self._capture is not None:
            return
        try:
            import cv2  # noqa: PLC0415 - optional extra, needed only to open a camera
        except ImportError:
            raise OSError(
                f"camera {self._index} could not be opened — "
                f"{self._why('the camera runtime (opencv) is not installed')}"
            ) from None

        capture = cv2.VideoCapture(self._index)
        if not capture.isOpened():
            _release(capture)
            raise OSError(
                f"camera {self._index} could not be opened — {self._why(_GENERIC_OPEN_FAILURE)}"
            )
        self._capture = capture
        self._stall = self._new_stall()
        # A camera that never delivers is timed from the open, not from its first read.
        self._stall.failed(self._clock())
        log.info(camera_held_message(self._index))

    def _why(self, fallback: str) -> str:
        """The OS-aware reason after a failure, or *fallback* when nothing could be learned.

        Asked after the attempt and never before: see
        :func:`yazses.cameraperm.explain_open_failure` for why the order matters on macOS.
        """
        try:
            return self._explain() or fallback
        except Exception:  # noqa: BLE001 - an error path must not raise a second error
            return fallback

    def read(self) -> object | None:
        """One frame, or ``None`` for a dropped frame or a capture that is not open.

        ``None`` rather than an exception for a failed read: a webcam that misses a
        frame is ordinary, and the source's contract makes that the cheap path.
        """
        capture = self._capture
        if capture is None:
            return None
        ok, frame = capture.read()  # type: ignore[attr-defined]
        if ok:
            self._stall.good()
            return frame
        # A failed read is a dropped frame -- until it is not. OpenCV reports an
        # unplugged camera, a device another program has taken and a stream that never
        # started all as the same `(False, None)`, forever, and the source would sit
        # RUNNING and silent. Two checks turn that into the one thing the contract allows
        # a capture to raise for: "the device itself has gone".
        if not capture.isOpened():  # type: ignore[attr-defined]
            raise OSError(_disconnected_message(self._index, self._why(_GONE)))
        if self._stall.failed(self._clock()):
            raise OSError(_stalled_message(self._index, self._stall_s, self._why(_GONE)))
        return None

    def close(self) -> None:
        """Release the device. Idempotent, and never raises into the source."""
        capture, self._capture = self._capture, None
        if capture is not None:
            _release(capture)
            log.info(camera_held_message(self._index, released=True))


def opencv_capture_factory(index: int) -> OpenCVFrameCapture:
    """A ``CaptureFactory``: camera index in, an **unopened** capture out."""
    return OpenCVFrameCapture(index)


def probe_camera_cover(
    index: int,
    cancelled: Callable[[], bool] = lambda: False,
    *,
    window_s: float = PROBE_WINDOW_S,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Open camera *index* briefly and say whether it shows a picture (#923).

    Returns one of the ``cover.PROBE_*`` verdicts and has released the device when it
    does. Stops early on a clear picture or when *cancelled*. Never raises; a camera
    that cannot be opened is ``unknown``, not covered and not clear. Frames are measured
    and dropped (ADR-011).
    """
    judge = ProbeJudge()
    capture: Any = None
    try:
        import cv2  # noqa: PLC0415 - optional extra, needed only to open a camera

        capture = cv2.VideoCapture(int(index))
        if not capture.isOpened():
            return judge.verdict
        deadline = clock() + window_s
        while clock() < deadline and not cancelled():
            ok, frame = capture.read()
            if ok and judge.feed(frame_stats(frame)):
                break
            del frame
            sleep(_PROBE_PAUSE_S)
    except Exception as exc:  # the type only: nothing about a frame reaches a log
        log.debug("perception: %s probing camera %d", type(exc).__name__, int(index))
    finally:
        if capture is not None:
            _release(capture)
    return judge.verdict


def _release(capture: object) -> None:
    """Hand the device back, without letting that failure hide the one that caused it."""
    try:
        capture.release()  # type: ignore[attr-defined]
    except Exception as exc:
        log.debug("perception: %s releasing the camera", type(exc).__name__)
