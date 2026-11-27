"""When the face switch should hold the webcam, and when it should hand it back (#922).

Pure and dependency-free: the policy takes the clock as an argument and knows nothing
of OpenCV or V4L2. The backend (``facegesture/backend.py``) owns the open and release
and asks this object what to do.

The default is unchanged -- the camera is held for the daemon's whole life. With
``[facegesture] release_when_idle = true`` the camera is released once no face has been
seen for ``idle_timeout_s``, so a video-call app can open it. While released the policy
asks for a short **probe** every :data:`PROBE_INTERVAL_S`: the camera is reopened for
:data:`PROBE_WINDOW_S`, and kept (for the full ``idle_timeout_s``) only if a face shows
up in that window. A probe that cannot open the device -- another application holds it --
is simply tried again later, so YazSes yields to a call and resumes after it.

The two constants are chosen, not measured, and are module constants rather than config
keys on purpose (a new key is a public-interface change; see ``perception/camera.py``).
"""
from __future__ import annotations

import math

__all__ = ["PROBE_INTERVAL_S", "PROBE_WINDOW_S", "CameraLeasePolicy"]

#: Seconds between probes while the camera is released. PROVISIONAL.
PROBE_INTERVAL_S = 10.0

#: Seconds a probe keeps the camera open waiting for a face. It must outlast a webcam's
#: warm-up (auto exposure settles in ~1-2 s). PROVISIONAL.
PROBE_WINDOW_S = 3.0


class CameraLeasePolicy:
    """Idle-release decisions for one camera. Starts released; call :meth:`note_open`."""

    def __init__(self, idle_timeout_s: float) -> None:
        timeout = float(idle_timeout_s)
        # A non-finite or non-positive timeout would release on the first frame, or never.
        self._idle_timeout_s = timeout if math.isfinite(timeout) and timeout > 0 else 60.0
        self._held = False
        self._deadline = 0.0
        self._next_probe = 0.0

    @property
    def held(self) -> bool:
        return self._held

    @property
    def idle_timeout_s(self) -> float:
        return self._idle_timeout_s

    def note_open(self, now: float, *, probe: bool = False) -> None:
        """The camera was opened. A probe gets the short window, a normal open the full timeout."""
        self._held = True
        self._deadline = now + (PROBE_WINDOW_S if probe else self._idle_timeout_s)

    def note_open_failed(self, now: float) -> None:
        """A reopen failed (the device is busy): stay released, try again after the interval."""
        self._held = False
        self._next_probe = now + PROBE_INTERVAL_S

    def note_face(self, now: float) -> None:
        """A face was seen: the camera is in use, restart the idle clock."""
        if self._held:
            self._deadline = now + self._idle_timeout_s

    def should_release(self, now: float) -> bool:
        return self._held and now >= self._deadline

    def note_released(self, now: float) -> None:
        self._held = False
        self._next_probe = now + PROBE_INTERVAL_S

    def should_probe(self, now: float) -> bool:
        return not self._held and now >= self._next_probe
