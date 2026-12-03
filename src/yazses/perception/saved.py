"""Find the camera saved in ``[camera] device`` before any camera feature is built (#924).

``yazses camera use --save`` remembers a camera by a stable handle (the
``/dev/v4l/by-id/...`` path, else the name) beside the index it had. Indexes move after a
reboot or a replug, so the handle is looked up again at start and the index it has *now*
is what every camera feature opens. When it is missing, or two cameras answer to it, the
configured index applies as before, and the caller is given a sentence to say so.

With ``[camera] device`` unset nothing here runs. The lookup only ever uses a listing that
opens no camera (:func:`~yazses.perception.devices.list_without_opening`); where the system
has none, the saved index applies and the result says ``unchecked``.

Pure apart from the injected listing. No message built here contains the saved *path*: a
by-id path carries the camera's serial number, and these sentences reach the log, the
tray and a bug report.
"""
from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from yazses.perception.devices import (
    CameraDevice,
    list_without_opening,
    resolve_camera,
    stable_handle,
)

__all__ = [
    "SavedCamera",
    "apply_saved_camera",
    "camera_key",
    "resolve_saved_camera",
    "use_saved_camera",
]

log = logging.getLogger(__name__)

#: Returns the cameras, or None where they cannot be listed without opening them.
Listing = Callable[[], "list[CameraDevice] | None"]

#: ``problem`` values besides ``""`` (found).
MISSING = "missing"
AMBIGUOUS = "ambiguous"
UNREADABLE = "unreadable"
UNCHECKED = "unchecked"

_FEATURE_SECTIONS = ("gaze", "facegesture", "perception")


@dataclass(frozen=True)
class SavedCamera:
    """What became of ``[camera] device`` on this machine."""

    saved: str
    #: The index the config asks for, before the lookup.
    configured_index: int
    #: The index gaze opens: the found camera's, else the configured one.
    index: int
    problem: str = ""
    devices: tuple[CameraDevice, ...] = ()

    @property
    def found(self) -> bool:
        return self.problem == ""

    def device_at(self, index: int) -> CameraDevice | None:
        return next((d for d in self.devices if d.index == index), None)

    @property
    def name(self) -> str:
        """The name of the camera at :attr:`index`, or ``""`` when it is not listed."""
        device = self.device_at(self.index)
        return "" if device is None else device.name

    def note(self) -> str:
        """The sentence for a saved camera that was not used, else ``""``."""
        if self.problem in ("", UNCHECKED):
            return ""
        label = "" if _is_device_path(self.saved) else f" {self.saved!r}"
        using = f"using camera index {self.index}"
        if self.name:
            using += f" ({self.name})"
        if self.problem == AMBIGUOUS:
            head = f"More than one camera matches the saved camera{label}"
        elif self.problem == UNREADABLE:
            head = f"The saved camera{label} could not be looked up"
        else:
            head = f"The saved camera{label} was not found"
        return f"{head}; {using} instead. See: yazses camera list"


def _is_device_path(text: str) -> bool:
    return text.startswith(("/", "\\")) or os.path.isabs(text)


def camera_key(device: CameraDevice, devices: Sequence[CameraDevice]) -> str:
    """A short identity for the physical camera, stable across a change of index.

    Hashed, so a by-id serial number does not end up in a log through "the camera
    changed X -> Y". Two cameras that share a name and have no by-id path can only be
    told apart by index, so the index is then part of the identity.
    """
    handle = stable_handle(device)
    if handle != device.name:
        handle = os.path.basename(handle)
    elif sum(1 for d in devices if d.name == device.name) > 1:
        handle = f"{handle}#{device.index}"
    return "dev:" + hashlib.sha256(handle.encode("utf-8")).hexdigest()[:12]


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def resolve_saved_camera(cfg: Any, listing: Listing | None = None) -> SavedCamera | None:
    """Look up ``[camera] device``. None when no camera is saved. Changes nothing.

    Never raises: a listing that fails is reported as ``unreadable`` and the configured
    index applies.
    """
    saved = str(getattr(getattr(cfg, "camera", None), "device", "") or "").strip()
    if not saved:
        return None
    chosen = _int(getattr(cfg.camera, "index", -1), -1)
    configured = chosen if chosen >= 0 else _int(
        getattr(getattr(cfg, "gaze", None), "camera_index", 0), 0
    )
    try:
        listed = (listing or list_without_opening)()
        if listed is None:
            return SavedCamera(saved, configured, configured, UNCHECKED)
        devices = tuple(listed)
        found = resolve_camera(list(devices), saved)
    except Exception:
        log.debug("saved camera lookup raised", exc_info=True)
        return SavedCamera(saved, configured, configured, UNREADABLE)
    device = found.device
    # A name fragment is fine for `camera use`, where the user sees the answer. For a
    # saved camera it would quietly pick "USB Camera Pro" once "USB Camera" is gone.
    if device is not None and not _is_device_path(saved) \
            and device.name.casefold() != saved.casefold():
        device = None
    if device is None:
        problem = AMBIGUOUS if found.problem == AMBIGUOUS else MISSING
        return SavedCamera(saved, configured, configured, problem, devices)
    return SavedCamera(saved, configured, device.index, "", devices)


def apply_saved_camera(cfg: Any, saved: SavedCamera | None) -> None:
    """Point every camera feature at the found camera. Anything else changes nothing."""
    if saved is None or not saved.found:
        return
    for section in _FEATURE_SECTIONS:
        target = getattr(cfg, section, None)
        if target is not None:
            target.camera_index = saved.index


def use_saved_camera(cfg: Any, listing: Listing | None = None) -> SavedCamera | None:
    """:func:`resolve_saved_camera` then :func:`apply_saved_camera`."""
    saved = resolve_saved_camera(cfg, listing)
    apply_saved_camera(cfg, saved)
    return saved
