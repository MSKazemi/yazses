"""Which configured inputs, other than the command key, put a burst in command mode.

Pure: reads only the config, opens no device and probes no dependency. Each check mirrors
the daemon's wiring of that route, so `features enable` does not tell a user who already
reaches command mode that they cannot.
"""
from __future__ import annotations


def other_command_routes(cfg) -> list[str]:
    """Names of the configured non-keyboard routes into command mode, or ``[]``."""
    checks = (
        ("[emg]", _emg),
        ("[facegesture]", _facegesture),
        ("[biosignal]", _biosignal),
        ("[whispermode]", _whisper),
    )
    return [name for name, check in checks if check(cfg)]


def _text(value: object) -> str:
    return str(value or "").strip()


def _emg(cfg) -> bool:
    """`Daemon._build_activation_sources`: a configured band in ``command`` mode."""
    emg = getattr(cfg, "emg", None)
    if emg is None:
        return False
    port = _text(emg.device_port)
    if not port and not _text(emg.ble_address):
        return False
    modality = getattr(cfg, "modality", None)
    if modality is not None and modality.enabled:
        # The router, not `[emg] mode`, decides (`Daemon._resolve_modality_roles`).
        from yazses.modality.router import ModalityPolicy, resolve_roles

        available = ["voice", "keyboard"]
        bio = getattr(cfg, "biosignal", None)
        bio_emg = bool(bio and bio.enabled and _text(bio.source) and bio.emg)
        if port or bio_emg:
            available.append("emg")
        policy = ModalityPolicy.from_preset(modality.preset, modality.priority)
        roles = resolve_roles(available, policy)
        if roles:
            return roles.get("command") == "emg"
    # Any value that is not a mode is run as `command`.
    return emg.mode != "full_text"


def _facegesture(cfg) -> bool:
    """A gesture bound to ``hold_to_command``, by ``mode`` or by ``switches``."""
    face = getattr(cfg, "facegesture", None)
    if face is None or not face.enabled:
        return False
    from yazses.facegesture.detector import DEFAULT_GESTURE, GESTURES
    from yazses.facegesture.switches import parse_bindings

    gesture = _text(face.gesture).lower()
    if gesture not in GESTURES:
        gesture = DEFAULT_GESTURE
    bindings, _problems = parse_bindings(face.switches, gesture, face.mode)
    return "hold_to_command" in bindings.values()


def _biosignal(cfg) -> bool:
    """A muscle squeeze that ``mode_map`` sends to ``command``.

    A blink or clench is a one-shot intent and never enters command mode.
    """
    bio = getattr(cfg, "biosignal", None)
    if bio is None or not bio.enabled or not _text(bio.source) or not bio.emg:
        return False
    from yazses.biosignal.runner import DEFAULT_MODE_MAP

    configured = dict(bio.mode_map or {})
    mode_map = {str(k).lower(): str(v) for k, v in (configured or DEFAULT_MODE_MAP).items() if v}
    # Without a "hard" entry the plain detector is built, which only ever says "on".
    graded = not configured or "hard" in {str(k).lower() for k in configured}
    levels = ("light", "hard", "on") if graded else ("on",)
    return any(
        _text(mode_map.get(level) or mode_map.get("on")).lower() == "command"
        for level in levels
    )


def _whisper(cfg) -> bool:
    """The sotto-voce channel: a whispered burst is a command."""
    wm = getattr(cfg, "whispermode", None)
    return bool(wm and wm.enabled and wm.command_channel)
