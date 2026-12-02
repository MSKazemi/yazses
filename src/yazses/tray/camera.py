"""The tray's Camera switch: the pure menu entry and the one IPC call behind it (#924).

A webcam is an exclusive device, so the user needs a switch at the icon that releases it
*now* -- ``yazses camera off`` in a terminal is not what you have open when a video call
asks for the camera. The daemon owns the state (``perception/switch.py``) and publishes
it in ``status["camera"]``; the tray only reads that and calls the ``camera`` IPC method.

Split like ``meeting.py``: this module is Qt-free and importable on its own, so the three
trays (Qt, rumps, pystray) share one decision about what the entry says and does.

Two rules carried over from ``meeting.py``: never raise (a menu click has no handler above
it), and never paraphrase the daemon (its failure reasons are passed through).

The camera's name comes from the status the daemon already sends. A listing of cameras,
for the name of an unchosen one and for the Linux submenu, is passed in by the caller and
must come from :func:`yazses.perception.devices.list_without_opening`: building a menu
must never open a camera.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass

from yazses.ipc.client import IpcTimeoutError
from yazses.perception.devices import CameraDevice

log = logging.getLogger(__name__)

CAMERA_LABEL = "Camera"
RETRY_LABEL = "Retry camera"
CHOOSE_LABEL = "Choose camera (until restart)"
#: The IPC method, and the actions the tray sends it.
METHOD = "camera"
ON = "on"
OFF = "off"
USE = "use"
#: Seconds to wait for a switch; the IPC default (2 s) is too short. Same as the CLI's.
CAMERA_SWITCH_WAIT_S = 15.0
STILL_SWITCHING = ("The daemon is still switching the camera. It is running; "
                   "check the result with: yazses camera status")


@dataclass(frozen=True)
class CameraEntry:
    """The Camera menu toggle, derived purely from the daemon status."""

    label: str        # "Camera"
    checked: bool     # True = ON
    action: str       # what a click asks for: "on" or "off"
    indicator: str    # one line: held / released / covered / failing
    holders: tuple[str, ...] = ()
    covered: bool = False  # a camera looks covered and was released (#923)
    name_line: str = ""  # "Using: <camera>", or "" when there is no one camera to name
    notes: tuple[str, ...] = ()  # the daemon's sentences (saved camera not found, ...)
    retry: bool = False  # a reopen failed: offer "on" again in one click
    index: int | None = None  # the camera the features are set to, when it is one


@dataclass(frozen=True)
class CameraChoice:
    """One camera in the choose-a-camera submenu."""

    label: str
    target: str  # what to pass to the ``use`` action
    checked: bool


def camera_entry(status: dict, devices: Sequence[CameraDevice] = ()) -> CameraEntry | None:
    """The Camera toggle for *status*, or ``None`` when there is nothing to switch.

    ``None`` on an older daemon (no ``camera`` key) and when no camera feature is
    enabled (no registered consumer): a switch with nothing behind it is the greyed-out
    placeholder the tray menus have already dropped once ("Pause hotkey"). A daemon note
    keeps the block even then: a saved camera that was not found can leave gaze off, and
    that must not be silent.

    *devices*, when the caller has a listing, only supplies the name of a camera the
    daemon gave an index for.
    """
    raw = status.get("camera")
    if not isinstance(raw, dict):
        return None
    holders = _names(raw.get("holders"))
    notes = _names(raw.get("notes"))
    if not _names(raw.get("consumers")) and not holders and not notes:
        return None
    on = str(raw.get("state", "on")).lower() != "off"
    failures = raw.get("failures")
    failed = sorted(failures) if isinstance(failures, dict) else []
    # Indexes, so not `_names`: camera 0 is a camera.
    raw_covered = raw.get("covered")
    covered = on and isinstance(raw_covered, (list, tuple)) and len(raw_covered) > 0
    if not on:
        indicator = "Camera off: released for other applications"
    elif covered and raw.get("unreadable"):
        indicator = "Camera covered, cannot be checked: it is not readable"
    elif covered:
        indicator = "Camera covered: released until it is uncovered"
    elif holders:
        indicator = "Camera held by: " + ", ".join(holders)
        if failed:
            indicator += "; could not be opened: " + ", ".join(failed)
    elif failed:
        indicator = "Camera could not be opened: " + ", ".join(failed)
    else:
        indicator = "Camera on: not held right now"
    index, name_line = _selected(raw, on, devices)
    return CameraEntry(
        label=CAMERA_LABEL,
        checked=on,
        action=OFF if on else ON,
        indicator=indicator,
        holders=holders,
        covered=covered,
        name_line=name_line,
        notes=notes,
        retry=on and bool(failed),
        index=index,
    )


def _selected(raw: dict, on: bool, devices: Sequence[CameraDevice]) -> tuple[int | None, str]:
    """The index the camera features are set to, and the line naming that camera."""
    active = raw.get("active")
    active = active if isinstance(active, dict) else {}
    index = _index(active.get("index"))
    if index is None:
        indexes = raw.get("indexes")
        if isinstance(indexes, (list, tuple)) and len(indexes) == 1:
            index = _index(indexes[0])
    if index is None:
        return None, ""
    name = str(active.get("name") or "") or next(
        (d.name for d in devices if d.index == index), "") or f"camera {index}"
    line = f"{'Using' if on else 'Selected'}: {name}"
    if active.get("fallback"):
        line += " (not the saved camera)"
    return index, line


def _index(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def camera_choices(entry: CameraEntry, devices: Sequence[CameraDevice]) -> list[CameraChoice]:
    """The submenu rows for *devices*, the one in use checked. Pure."""
    names = [d.name for d in devices]
    return [
        CameraChoice(
            label=d.name if names.count(d.name) == 1 else f"{d.name} (index {d.index})",
            target=d.paths[0] if d.paths else str(d.index),
            checked=d.index == entry.index,
        )
        for d in devices
    ]


def _names(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    return tuple(str(v) for v in value if str(v))


def call_camera(action: str, client=None, target: str = "") -> dict:
    """Ask the daemon to switch the camera ``on`` or ``off``, or to ``use`` *target*.

    Never raises. An unreachable daemon comes back as ``{"ok": False, "reason": ...}``,
    the same shape as a refusal, so the caller has one thing to check.
    """
    if action not in (ON, OFF, USE):  # pragma: no cover - caller bug
        return {"ok": False, "reason": f"{action!r} is not a camera action."}
    extra = {"target": target} if action == USE else {}
    try:
        if client is None:
            from yazses.platform import get_platform

            platform = get_platform()
            client = platform.ipc_client_factory(platform.paths.ipc_socket)
        result = client.call(METHOD, action=action, wait_s=CAMERA_SWITCH_WAIT_S, **extra)
    except IpcTimeoutError as exc:
        # The daemon answered the connection but the switch is still running (a slow
        # pause or resume); it is not unreachable, so do not say so.
        log.warning("tray camera %s call timed out: %s", action, exc)
        return {"ok": False, "reason": STILL_SWITCHING}
    except Exception as exc:
        log.warning("tray camera %s call failed: %s", action, exc)
        return {"ok": False, "reason": f"Could not reach YazSes: {exc}"}
    return dict(result) if isinstance(result, dict) else {"ok": True}


def describe(action: str, result: dict) -> tuple[str, str]:
    """The ``(title, body)`` notification for *result*. Pure."""
    if not result.get("ok"):
        if action == USE and result.get("problem") in ("missing", "ambiguous", "empty"):
            # The daemon's reason repeats the target and lists every camera with its
            # /dev/v4l/by-id path, which carries the serial number; a desktop
            # notification is no place for that, and the menu chose by path (#924).
            return "YazSes", ("That camera is no longer connected, or cannot be told apart "
                              "from another. See: yazses camera list")
        return "YazSes", str(result.get("reason") or result.get("error") or "That did not work.")
    if action == OFF:
        return "YazSes", "Camera off: released for other applications."
    lines = [_chosen(result) if action == USE else "Camera on."]
    failures = result.get("failures")
    if isinstance(failures, dict) and failures:
        lines += [f"{k}: {v}" for k, v in sorted(failures.items())]
    if action == USE:
        lines += _names(result.get("notes"))
        lines.append("Not saved. To keep a camera after a restart: "
                     "yazses camera use <name-or-path> --save")
    return "YazSes", "\n".join(lines)


def _chosen(result: dict) -> str:
    active = result.get("active")
    name = str(active.get("name") or "") if isinstance(active, dict) else ""
    name = name or "the chosen camera"
    if str(result.get("state", "on")).lower() == "off":
        return f"Selected {name}. It is used when the camera is turned on."
    return f"Camera selected: {name}."


def run_camera_action(action: str, client=None) -> tuple[str, str]:
    """Do *action* and return the ``(title, body)`` to show. Never raises."""
    return describe(action, call_camera(action, client=client))
