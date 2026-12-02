"""Which camera a gaze calibration belongs to, and whether the live one is it (#924).

The 2x3 map is fitted on one camera: its position and optics are in the coefficients.
Two questions follow, and both are answered here.

**At start:** what camera identity should the stored calibration be compared with?
(:func:`calibration_camera_id`). With ``[camera] device`` unset it is the index, as it has
always been. With a saved camera it is that physical camera, so a new index after a replug
still matches and a different camera on the old index does not.

**While running:** ``yazses camera use`` can move gaze to another camera.
:class:`CameraBinding` says whether the live camera is the calibrated one; while it is
not, gaze does not route and implicit refinement does not learn. Nothing here writes or
deletes the stored calibration.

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
    "OTHER_CAMERA_NOTE",
    "CameraBinding",
    "CameraRef",
    "calibration_camera_id",
    "camera_ref",
    "configured_gaze_camera_id",
]

#: The status line while the live camera is not the calibrated one.
OTHER_CAMERA_NOTE = (
    "Look-to-pane paused: gaze was calibrated on another camera. Switch back to use it."
)

_KEY_PREFIX = "dev:"


def calibration_camera_id(
    index: int,
    *,
    saved: SavedCamera | None,
    stored: str = "",
    listing: Listing | None = None,
) -> str:
    """The camera id to compare a calibration with (or, with no *stored*, to save in it).

    *index* is the camera gaze opens, *stored* the id in the existing calibration.

    * No saved camera: the index. Only a calibration that was bound to a physical camera
      (and so says ``dev:...``) makes this list the cameras, so ``camera use --clear``
      does not by itself invalidate it.
    * Saved camera found: its physical identity. A calibration made before identities
      were recorded holds the saved index and is still accepted.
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
    if saved.found and stored == str(saved.configured_index):
        return stored
    return camera_key(device, saved.devices)


def configured_gaze_camera_id(cfg: Any, data_dir: Any, listing: Listing | None = None) -> str:
    """:func:`calibration_camera_id` for a read-only report (``doctor``, the panel).

    Changes nothing in *cfg* and never raises.
    """
    index = getattr(getattr(cfg, "gaze", None), "camera_index", 0)
    try:
        saved = resolve_saved_camera(cfg, listing)
        if saved is not None:
            index = saved.index
        from yazses.gaze.store import load_calibration_record

        record = load_calibration_record(data_dir)
        context = None if record is None else record.context
        stored = "" if context is None else context.camera_id
        return calibration_camera_id(index, saved=saved, stored=stored, listing=listing)
    except Exception:
        return str(index)


@dataclass(frozen=True)
class CameraRef:
    """A camera as gaze sees it: the index it opens and, when listed, who it is."""

    index: int
    key: str | None = None

    def same_camera(self, other: CameraRef) -> bool:
        """By identity when both have one, else by index."""
        if self.key and other.key:
            return self.key == other.key
        return self.index == other.index


def camera_ref(index: int, devices: Sequence[CameraDevice] | None) -> CameraRef:
    """The :class:`CameraRef` of *index* in a listing (None = no listing)."""
    listed = list(devices or ())
    device = next((d for d in listed if d.index == index), None)
    return CameraRef(int(index), None if device is None else camera_key(device, listed))


class CameraBinding:
    """Whether the live gaze camera is the one the running calibration was accepted on."""

    def __init__(self, calibrated: CameraRef) -> None:
        self._lock = threading.Lock()
        self._calibrated = calibrated
        self._matches = True
        self._generation = 0

    def select(self, live: CameraRef) -> bool:
        """Gaze now opens *live*. Returns :meth:`matches`."""
        with self._lock:
            self._matches = self._calibrated.same_camera(live)
            self._generation += 1
            return self._matches

    def matches(self) -> bool:
        with self._lock:
            return self._matches

    def token(self) -> int | None:
        """None while another camera is live; else a number that changes with every switch.

        Read it before taking a sample and again after: a sample is the calibrated
        camera's only if both reads gave the same number.
        """
        with self._lock:
            return self._generation if self._matches else None

    def note(self) -> str:
        return "" if self.matches() else OTHER_CAMERA_NOTE
