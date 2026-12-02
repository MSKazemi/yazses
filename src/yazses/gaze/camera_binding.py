"""Which camera a gaze calibration belongs to, and whether the live one is it (#924).

The 2x3 map is fitted on one camera: its position and optics are in the coefficients.
Two questions follow, and both are answered here.

**At start:** what camera identity should the stored calibration be compared with, and is
it known to be another camera's? (:func:`judge_calibration_camera`). With ``[camera]
device`` unset the identity is the index, as it has always been. With a saved camera found
in the listing it is that physical camera, so a new index after a replug still matches and a
different camera on the old index does not. A calibration tied to a physical camera
(``dev:...``) that is not the live one is refused even when the screen layout cannot be
read, which the layout check alone would let through as "unverified".

**While running:** :class:`CameraBinding` says whether the live camera is the calibrated
one. Every reopen the daemon controls re-selects it (``CameraSwitch`` runs the daemon's
hook before an owner reopens), and on Linux every gaze sample that routes dictation
re-reads the listing, so a camera that a replug or the backend's own reopen swapped
underneath is caught too. While it is not the calibrated camera, or cannot be identified,
gaze does not route and implicit refinement does not learn. Nothing here writes or deletes
the stored calibration.

What is and is not guaranteed:

* Linux with ``/sys/class/video4linux``, calibration made with this release: another
  physical camera is never routed with the map. Two cameras with the same name and no
  ``/dev/v4l/by-id`` path are told apart only by index.
* A calibration recorded before cameras were identified holds only an index. It is
  trusted, with a standing note in ``camera status``, the tray and ``gaze status``, for a
  saved camera found at the index the calibration names. Saving a camera with this
  release while such a calibration exists stops that trust (:func:`refuse_legacy_calibration`):
  which camera made it cannot be known.
* No saved camera and a calibration that holds an index, or a system with no listing
  (macOS, Windows, the BSDs): the index decides, as before; a different camera on the same
  index is not detected.

No camera and no threads of its own; the device listing is injected.
"""
from __future__ import annotations

import contextlib
import hashlib
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yazses.perception.devices import CameraDevice, list_without_opening
from yazses.perception.saved import (
    UNCHECKED,
    Listing,
    SavedCamera,
    camera_key,
    resolve_saved_camera,
)

__all__ = [
    "FOREIGN_CALIBRATION_NOTE",
    "LEGACY_REFUSED_NOTE",
    "OTHER_CAMERA_NOTE",
    "CalibrationCamera",
    "CameraBinding",
    "CameraRef",
    "calibration_camera_id",
    "camera_ref",
    "configured_calibration_camera",
    "configured_gaze_camera_id",
    "is_legacy_camera_id",
    "judge_calibration_camera",
    "legacy_calibration_refused",
    "refuse_legacy_calibration",
]

#: The status line while the live camera is not the calibrated one.
OTHER_CAMERA_NOTE = (
    "Look-to-pane paused: the camera in use is another camera than the one gaze was "
    "calibrated on, or it cannot be identified. Dictation stays on the focused window "
    "until the calibrated camera is back (`yazses camera use`)."
)
#: Look-to-pane never started: the stored calibration is tied to another camera.
FOREIGN_CALIBRATION_NOTE = (
    "Look-to-pane is off: the gaze calibration was made on another camera "
    "(`yazses gaze calibrate`)."
)
#: Look-to-pane never started: an index-only calibration and a camera saved after it.
LEGACY_REFUSED_NOTE = (
    "Look-to-pane is off: the gaze calibration was made before cameras were identified, "
    "and a camera was saved after it, so which camera made it is unknown. Run "
    "`yazses gaze calibrate`."
)
_LEGACY_TRUSTED_NOTE = (
    "The gaze calibration was made before cameras were identified. It is used for the "
    "saved camera because both are camera index {index}; if it was made on another "
    "camera, run `yazses gaze calibrate`."
)

_KEY_PREFIX = "dev:"
#: Beside the calibration: the hash of an index-only calibration that a later
#: ``camera use --save`` stopped trusting.
_LEGACY_MARKER = "gaze_calibration.camera-unknown"


def is_legacy_camera_id(stored: str) -> bool:
    """A calibration's camera id that is an index, not a physical camera."""
    return bool(stored) and not stored.startswith(_KEY_PREFIX)


def calibration_camera_id(
    index: int,
    *,
    saved: SavedCamera | None,
    stored: str = "",
    listing: Listing | None = None,
    legacy_trusted: bool = True,
) -> str:
    """The camera id to compare a calibration with (or, with no *stored*, to save in it).

    *index* is the camera gaze opens, *stored* the id in the existing calibration.

    * No saved camera: the index. Only a calibration that was bound to a physical camera
      (and so says ``dev:...``) makes this list the cameras, so ``camera use --clear``
      does not by itself invalidate it.
    * Saved camera found: its physical identity. A calibration made before identities
      were recorded holds the saved index and is accepted while *legacy_trusted*.
    * Saved camera not found: the identity of whatever is at the fallback index, which a
      calibration made on the saved camera does not match.
    """
    if saved is None:
        if stored.startswith(_KEY_PREFIX):
            try:
                devices = (listing or list_without_opening)() or []
            except Exception:
                devices = []
            if camera_ref(index, devices).key == stored:
                return stored
        return str(index)
    if saved.problem == UNCHECKED:
        return str(index)
    device = saved.device_at(index)
    if device is None:
        return f"{index} (saved camera not found)"
    if saved.found and legacy_trusted and stored == str(saved.configured_index):
        return stored
    return camera_key(device, saved.devices)


@dataclass(frozen=True)
class CalibrationCamera:
    """The verdict on the stored calibration's camera, before the layout is checked."""

    #: Compare the stored context with this camera id.
    camera_id: str
    #: Non-empty: the map belongs to another camera, whatever the layout check says.
    refusal: str = ""
    #: Non-empty: trusted, but only by index (a calibration from before identities).
    note: str = ""


def judge_calibration_camera(
    index: int,
    *,
    saved: SavedCamera | None,
    stored: str,
    data_dir: Any = None,
    listing: Listing | None = None,
) -> CalibrationCamera:
    """:func:`calibration_camera_id`, plus whether to refuse or flag the stored map.

    A ``dev:`` calibration that is not the live camera is refused whenever it does not
    match, including with no listing at all: its camera cannot then be identified.
    """
    legacy = ""
    if (saved is not None and saved.found and is_legacy_camera_id(stored)
            and stored == str(saved.configured_index)):
        refused = data_dir is not None and legacy_calibration_refused(data_dir)
        legacy = "refused" if refused else "trusted"
    camera_id = calibration_camera_id(
        index, saved=saved, stored=stored, listing=listing,
        legacy_trusted=legacy != "refused",
    )
    refusal = ""
    if stored and stored != camera_id:
        if legacy == "refused":
            refusal = LEGACY_REFUSED_NOTE
        elif stored.startswith(_KEY_PREFIX) or (
            saved is not None and saved.problem != UNCHECKED
        ):
            refusal = FOREIGN_CALIBRATION_NOTE
    note = _LEGACY_TRUSTED_NOTE.format(index=stored) if legacy == "trusted" else ""
    return CalibrationCamera(camera_id, refusal, note)


def configured_calibration_camera(
    cfg: Any, data_dir: Any, listing: Listing | None = None
) -> CalibrationCamera:
    """:func:`judge_calibration_camera` for a read-only report (``doctor``, the panel).

    Changes nothing in *cfg* and never raises.
    """
    index = getattr(getattr(cfg, "gaze", None), "camera_index", 0)
    try:
        saved = resolve_saved_camera(cfg, listing)
        if saved is not None and saved.found:
            index = saved.index
        from yazses.gaze.store import load_calibration_record

        record = load_calibration_record(data_dir)
        context = None if record is None else record.context
        stored = "" if context is None else context.camera_id
        return judge_calibration_camera(
            index, saved=saved, stored=stored, data_dir=data_dir, listing=listing
        )
    except Exception:
        return CalibrationCamera(str(index))


def configured_gaze_camera_id(cfg: Any, data_dir: Any, listing: Listing | None = None) -> str:
    """The camera id of :func:`configured_calibration_camera`."""
    return configured_calibration_camera(cfg, data_dir, listing).camera_id


def _calibration_digest(data_dir: Any) -> str | None:
    from yazses.gaze.store import calibration_path

    try:
        return hashlib.sha256(calibration_path(Path(data_dir)).read_bytes()).hexdigest()
    except OSError:
        return None


def refuse_legacy_calibration(data_dir: Any) -> bool:
    """Stop trusting the index-only calibration now in *data_dir* for a saved camera.

    For ``camera use --save``: the camera being saved may not be the one the calibration
    was made on, and an index cannot say. The marker names this exact file (by hash), so a
    new calibration is unaffected and ``gaze rollback`` to this one stays refused. Returns
    whether a marker was written; never raises.
    """
    digest = _calibration_digest(data_dir)
    if digest is None:
        return False
    try:
        from yazses.gaze.store import _atomic_write_bytes

        _atomic_write_bytes(Path(data_dir) / _LEGACY_MARKER, (digest + "\n").encode("ascii"))
    except OSError:
        return False
    return True


def legacy_calibration_refused(data_dir: Any) -> bool:
    """Whether :func:`refuse_legacy_calibration` named the calibration now in *data_dir*."""
    marker = ""
    with contextlib.suppress(OSError, UnicodeDecodeError):
        marker = (Path(data_dir) / _LEGACY_MARKER).read_text(encoding="ascii").strip()
    if not marker:
        return False
    return marker == _calibration_digest(data_dir)


@dataclass(frozen=True)
class CameraRef:
    """A camera as gaze sees it: the index it opens and, when listed, who it is."""

    index: int
    key: str | None = None

    def same_camera(self, other: CameraRef) -> bool:
        """Whether *other* is this camera.

        A camera known by identity is only ever matched by identity: *other* without one
        (not listed, the listing failed) is not this camera. One known only by index (no
        listing when it was taken) is matched by index, as before.
        """
        if self.key:
            return self.key == other.key
        return self.index == other.index


def camera_ref(index: int, devices: Sequence[CameraDevice] | None) -> CameraRef:
    """The :class:`CameraRef` of *index* in a listing (None = no listing)."""
    listed = list(devices or ())
    device = next((d for d in listed if d.index == index), None)
    return CameraRef(int(index), None if device is None else camera_key(device, listed))


class CameraBinding:
    """Whether the live gaze camera is the one the running calibration was accepted on.

    *listing* is the non-opening device listing. Given, and the calibrated camera has an
    identity, :meth:`verify` re-reads it and judges the camera at the live index again;
    a listing that fails or no longer lists it fails closed. Thread-safe: the switch
    selects from its transition, the dictation and refinement threads read.
    """

    def __init__(self, calibrated: CameraRef, listing: Listing | None = None) -> None:
        self._lock = threading.Lock()
        self._calibrated = calibrated
        self._live = calibrated
        self._listing = listing
        self._matches = True
        self._generation = 0

    @property
    def index(self) -> int:
        """The camera index gaze is set to open."""
        with self._lock:
            return self._live.index

    def select(self, live: CameraRef) -> bool:
        """Gaze now opens *live*. Returns :meth:`matches`."""
        with self._lock:
            self._live = live
            self._matches = self._calibrated.same_camera(live)
            self._generation += 1
            return self._matches

    def verify(self) -> bool:
        """Judge the camera at the live index from a fresh listing. Returns :meth:`matches`.

        Reads nothing when there is no listing or the calibrated camera has no identity:
        the index then decides, as it always has.
        """
        with self._lock:
            if self._listing is None or not self._calibrated.key:
                return self._matches
            try:
                devices = self._listing()
            except Exception:
                devices = None
            live = camera_ref(self._live.index, devices)
            matches = self._calibrated.same_camera(live)
            if live != self._live or matches != self._matches:
                self._generation += 1
            self._live, self._matches = live, matches
            return matches

    def matches(self) -> bool:
        """The last verdict; reads nothing."""
        with self._lock:
            return self._matches

    def token(self, *, verify: bool = False) -> int | None:
        """None while another camera is live; else a number that changes with every switch.

        Read it before taking a sample and again after: a sample is the calibrated
        camera's only if both reads gave the same number. *verify* re-reads the listing
        first (:meth:`verify`).
        """
        if verify:
            self.verify()
        with self._lock:
            return self._generation if self._matches else None

    def note(self) -> str:
        return "" if self.matches() else OTHER_CAMERA_NOTE
