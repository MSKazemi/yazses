"""Which camera a gaze calibration belongs to, and whether the live one is it (#924).

The 2x3 map is fitted on one camera: its position and optics are in the coefficients.
Two questions follow, and both are answered here.

**At start:** what camera identity should the stored calibration be compared with, and is
it known to be another camera's? (:func:`judge_calibration_camera`). Wherever the system
lists cameras without opening them, a calibration records the physical camera at the index
it was made on (``dev:...``), saved camera or not, so a new index after a replug of a saved
camera still matches and a different camera on the old index does not. Without a listing,
and in a file written before this, it records the index only. A ``dev:`` calibration that
is not the live camera is refused even when the screen layout cannot be read, which the
layout check alone would let through as "unverified". With nothing saved and *no* camera
listed at the index it is not refused but waits: gaze starts paused and routes once that
camera is there.

**While running:** :class:`CameraBinding` says whether the live camera is the calibrated
one. Every reopen the daemon controls re-selects it (``CameraSwitch`` runs the daemon's
hook before an owner reopens, the face switch's idle probe included), and on Linux every
gaze sample that routes dictation
re-reads the listing, so a camera that a replug or the backend's own reopen swapped
underneath is caught too. While it is not the calibrated camera, or cannot be identified,
gaze does not route, implicit refinement does not learn, and gaze's own capture device is
released. Nothing here writes or deletes the stored calibration.

What is and is not guaranteed:

* Linux with ``/sys/class/video4linux``, calibration made with this release: another
  physical camera is not routed with the map. Cameras are told apart by their
  ``/dev/v4l/by-id`` name, else their name; two with the same name and no by-id path only
  by index; two that report the same by-id name not at all. The check is made around each
  sample, so a swap and swap back within one read is not seen.
* A calibration that holds only an index (made by an earlier release, or without a
  listing) is trusted by index. For a saved camera found at that index this comes with a
  standing note in ``camera status``, the tray and ``gaze status``. Saving a camera with
  this release, where cameras can be listed, stops that trust
  (:func:`refuse_legacy_calibration`) until the next calibration by this release: which
  camera made it cannot be known, and a rollback or a refinement does not change that.
* Nothing saved and an index-only calibration: the index decides which camera it is for.
  The daemon then holds it to the camera listed there when it started, or, with none
  listed then, to the first one that appears.
* A file with no recorded context at all names no camera; none of the above applies to it.
* A system with no listing (macOS, Windows, the BSDs): only the index is ever compared; a
  different camera on the same index is not detected.

No camera and no threads of its own; the device listing is injected.
"""
from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass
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
    "ABSENT_CAMERA_NOTE",
    "FOREIGN_CALIBRATION_NOTE",
    "LEGACY_REFUSED_NOTE",
    "OTHER_CAMERA_NOTE",
    "RELEASED_REASON",
    "CalibrationCamera",
    "CameraBinding",
    "CameraRef",
    "calibration_camera_id",
    "camera_ref",
    "cameras_listable",
    "configured_calibration_camera",
    "configured_gaze_camera_id",
    "holds_index_only_calibration",
    "is_legacy_camera_id",
    "judge_calibration_camera",
    "legacy_calibration_refused",
    "listed_camera",
    "refuse_legacy_calibration",
]

#: The status line while the live camera is not the calibrated one.
OTHER_CAMERA_NOTE = (
    "Look-to-pane paused: the camera in use is another camera than the one gaze was "
    "calibrated on, or it cannot be identified. Dictation stays on the focused window "
    "until the calibrated camera is back (`yazses camera use`)."
)
#: Why gaze let go of its own capture device while the identity check fails.
RELEASED_REASON = "it is not, or cannot be identified as, the camera gaze was calibrated on"
#: Nothing saved, and no camera is listed at the index a ``dev:`` calibration is used on.
ABSENT_CAMERA_NOTE = (
    "Look-to-pane is waiting: no camera is listed at camera index {index}. It routes once "
    "the calibrated camera is there."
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


def is_legacy_camera_id(stored: str) -> bool:
    """A calibration's camera id that is an index, not a physical camera."""
    return bool(stored) and not stored.startswith(_KEY_PREFIX)


def _listed(listing: Listing | None) -> list[CameraDevice] | None:
    """The listing, or None where there is none or it fails."""
    try:
        return (listing or list_without_opening)()
    except Exception:
        return None


def cameras_listable(listing: Listing | None = None) -> bool:
    """Whether cameras can be listed without opening them here (Linux with sysfs)."""
    return _listed(listing) is not None


def listed_camera(index: int, listing: Listing | None = None) -> CameraRef:
    """The camera listed at *index* right now (known by index alone without a listing)."""
    return camera_ref(index, _listed(listing))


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

    * No saved camera: for a new calibration, or one bound to a physical camera
      (``dev:...``) that is the one listed at *index*, that camera's identity; else the
      index. An index-only calibration never makes this list the cameras.
    * Saved camera found: its physical identity. A calibration made before identities
      were recorded holds the saved index and is accepted while *legacy_trusted*.
    * Saved camera not found: the identity of whatever is at the fallback index, which a
      calibration made on the saved camera does not match.
    """
    if saved is None:
        if not stored or stored.startswith(_KEY_PREFIX):
            key = camera_ref(index, _listed(listing)).key
            if key is not None and stored in ("", key):
                return key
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
    #: Non-empty: something to say about a map that is not refused.
    note: str = ""
    #: The calibrated camera is not there to be used yet (:data:`ABSENT_CAMERA_NOTE`).
    waiting: bool = False


def judge_calibration_camera(
    index: int,
    *,
    saved: SavedCamera | None,
    stored: str,
    data_dir: Any = None,
    listing: Listing | None = None,
) -> CalibrationCamera:
    """:func:`calibration_camera_id`, plus whether to refuse or flag the stored map.

    A ``dev:`` calibration that is not the live camera is refused, including with no
    listing at all: its camera cannot then be identified. The exception is *waiting*:
    nothing saved and no camera listed at *index*, so there is no other camera to refuse.
    """
    legacy = ""
    if saved is not None and is_legacy_camera_id(stored):
        if data_dir is not None and legacy_calibration_refused(data_dir):
            legacy = "refused"
        elif saved.found and stored == str(saved.configured_index):
            legacy = "trusted"
    camera_id = calibration_camera_id(
        index, saved=saved, stored=stored, listing=listing,
        legacy_trusted=legacy != "refused",
    )
    if legacy == "refused":
        return CalibrationCamera(camera_id, LEGACY_REFUSED_NOTE)
    if stored and stored != camera_id:
        if saved is None and stored.startswith(_KEY_PREFIX):
            devices = _listed(listing)
            if devices is not None and all(d.index != index for d in devices):
                return CalibrationCamera(
                    stored, note=ABSENT_CAMERA_NOTE.format(index=index), waiting=True
                )
        if saved is not None or stored.startswith(_KEY_PREFIX):
            return CalibrationCamera(camera_id, FOREIGN_CALIBRATION_NOTE)
    note = _LEGACY_TRUSTED_NOTE.format(index=stored) if legacy == "trusted" else ""
    return CalibrationCamera(camera_id, note=note)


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


def holds_index_only_calibration(data_dir: Any) -> bool:
    """Whether the stored calibration, or its rollback copy, names only a camera index."""
    from yazses.gaze.store import load_calibration_record, load_previous_calibration_record

    records = (load_calibration_record(data_dir), load_previous_calibration_record(data_dir))
    return any(
        record is not None and record.context is not None
        and is_legacy_camera_id(record.context.camera_id)
        for record in records
    )


def refuse_legacy_calibration(data_dir: Any) -> bool:
    """Stop applying any index-only calibration in *data_dir* to a saved camera.

    For ``camera use --save``: the camera being saved may not be the one the calibration
    was made on, and an index cannot say. The mark is about the data directory, not one
    file, so a refinement (also by a daemon still running) and ``gaze rollback`` do not
    shed it; the next ``gaze calibrate`` removes it. Returns whether a mark was written:
    False when there is nothing index-only or it could not be written. Never raises.
    """
    if not holds_index_only_calibration(data_dir):
        return False
    try:
        from yazses.gaze.store import mark_camera_unknown

        mark_camera_unknown(data_dir)
    except OSError:
        return False
    return True


def legacy_calibration_refused(data_dir: Any) -> bool:
    """Whether the mark of :func:`refuse_legacy_calibration` stands in *data_dir*."""
    from yazses.gaze.store import camera_unknown_path

    return camera_unknown_path(data_dir).exists()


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
    a listing that fails or no longer lists it fails closed. *adopt* is for a calibrated
    index with no camera listed on it yet: the first one seen there becomes the calibrated
    one. Thread-safe: the switch selects from its transition, the dictation and refinement
    threads read.
    """

    def __init__(
        self, calibrated: CameraRef, listing: Listing | None = None, *, adopt: bool = False
    ) -> None:
        self._lock = threading.Lock()
        self._adopt = adopt and listing is not None and not calibrated.key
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

    def select(self, live: CameraRef, *, only_changes: bool = False) -> bool:
        """Gaze now opens *live*. Returns :meth:`matches`.

        With *only_changes*, for a check nobody asked for (an idle probe's), :meth:`token`
        keeps its number when neither the camera nor the verdict differs.
        """
        with self._lock:
            self._adopt_first(live)
            matches = self._calibrated.same_camera(live)
            if not only_changes or live != self._live or matches != self._matches:
                self._generation += 1
            self._live, self._matches = live, matches
            return matches

    def verify(self) -> bool:
        """Judge the camera at the live index from a fresh listing. Returns :meth:`matches`.

        Reads nothing when there is no listing or the calibrated camera has no identity:
        the index then decides, as it always has.
        """
        with self._lock:
            if self._listing is None or not (self._calibrated.key or self._adopt):
                return self._matches
            try:
                devices = self._listing()
            except Exception:
                devices = None
            live = camera_ref(self._live.index, devices)
            self._adopt_first(live)
            matches = self._calibrated.same_camera(live)
            if live != self._live or matches != self._matches:
                self._generation += 1
            self._live, self._matches = live, matches
            return matches

    def _adopt_first(self, live: CameraRef) -> None:
        """The caller holds the lock."""
        if self._adopt and live.key and live.index == self._calibrated.index:
            self._calibrated, self._adopt = live, False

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
