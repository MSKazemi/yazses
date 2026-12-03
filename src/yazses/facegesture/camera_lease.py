"""When the face switch should hold the webcam, and when it should hand it back (#922).

Pure and dependency-free: the policy takes the clock as an argument and knows nothing
of OpenCV, V4L2, threads or the camera on/off switch. The backend
(``facegesture/backend.py``) owns the open and the release and asks this object what to do.

The default is unchanged -- the camera is held for the daemon's whole life. With
``[facegesture] release_when_idle = true`` the camera is released once no face has been
seen for ``idle_timeout_s``, so a video-call app can open it. While released the policy
asks for a short **probe** every :data:`PROBE_INTERVAL_S`: the camera is reopened for
:data:`PROBE_WINDOW_S`, and kept (for the full ``idle_timeout_s``) only if a face shows
up in that window. A probe that cannot open the device -- another application holds it --
is simply tried again later, so YazSes yields to a call and resumes after it.

Three states, and only this module's own idleness moves between the first two:

* ``HELD``    -- the backend has the device open.
* ``IDLE``    -- the device was handed back (or a probe could not open it) and the next
  probe is scheduled.
* ``SUSPENDED`` -- somebody else decided: the user's ``camera off``, a covered camera, a
  lost device, or a failed reopen the user must retry. The policy never asks for a probe
  here, so an idle probe cannot reopen a camera the user turned off. A fresh policy
  starts here too: it holds nothing and decides nothing until :meth:`note_open`.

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

_DEFAULT_TIMEOUT_S = 60.0


class CameraLeasePolicy:
    """Idle-release decisions for one camera. Starts suspended; call :meth:`note_open`."""

    def __init__(self, idle_timeout_s: float) -> None:
        try:
            timeout = float(idle_timeout_s)
        except (TypeError, ValueError):
            timeout = float("nan")
        # A non-finite or non-positive timeout would release on the first frame, or never.
        self._idle_timeout_s = timeout if math.isfinite(timeout) and timeout > 0 else _DEFAULT_TIMEOUT_S
        self._held = False
        self._idle = False
        self._probing = False
        self._deadline = 0.0
        self._next_probe = 0.0

    @property
    def held(self) -> bool:
        return self._held

    @property
    def idle_released(self) -> bool:
        """The device is handed back for idleness and a probe is pending."""
        return self._idle and not self._held

    @property
    def probing(self) -> bool:
        """The current open is a probe that has not (yet) seen a face."""
        return self._held and self._probing

    def note_open(self, now: float, *, probe: bool = False) -> None:
        """The camera was opened. A probe gets the short window, a normal open the full timeout."""
        self._held = True
        self._idle = False
        self._probing = bool(probe)
        self._deadline = now + (PROBE_WINDOW_S if probe else self._idle_timeout_s)

    def note_open_failed(self, now: float) -> None:
        """A probe could not open the device (it is busy): stay idle, try again later."""
        self._held = False
        self._idle = True
        self._probing = False
        self._next_probe = now + PROBE_INTERVAL_S

    def note_face(self, now: float) -> None:
        """A face was seen: the camera is in use, restart the idle clock."""
        if self._held:
            self._probing = False
            self._deadline = now + self._idle_timeout_s

    def should_release(self, now: float) -> bool:
        return self._held and now >= self._deadline

    def note_released(self, now: float) -> None:
        """The camera was handed back for idleness; the next probe is one interval away."""
        self._held = False
        self._idle = True
        self._probing = False
        self._next_probe = now + PROBE_INTERVAL_S

    def note_suspended(self) -> None:
        """The user's switch, a covered or lost camera, or a failed reopen took over."""
        self._held = False
        self._idle = False
        self._probing = False

    def seconds_until_probe(self, now: float) -> float:
        """How long the backend may sleep before the next probe is due (0 when due)."""
        return max(0.0, self._next_probe - now)
