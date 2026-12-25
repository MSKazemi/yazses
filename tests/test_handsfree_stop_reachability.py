"""Stop-route reachability (S1) and the resume routes left after a voice stop (S6) -- #816.

Synthetic checks S1 and S6 of
``design/research/2026-11-05-emergency-stop-and-unintended-activation-threat-model.md``
(sections 8, 9 and invariants I4 / I6 of 9a). The hands-free area is under the ADR-030 freeze,
so the model lives here, in the test, and nothing under ``src/`` changes.

**S1 -- can a stop be reached?** :data:`STOP_ROUTES` lists every way to pause hands-free input
that the code wires today, each with the set of things it needs, drawn from
:data:`DEPENDENCIES`. :func:`enabled_routes` says which routes a *loaded* config sets up, using
the real config loader (so the hands-free preset is expanded exactly as the daemon sees it) and
the real parsers for face-switch and chord bindings; whether ``handsfree pause`` has anything to
stop at all is asked of the real ``Daemon._handle_handsfree``, and what ``camera off`` releases is
asked of the real ``Daemon._register_camera_consumers``. ``camera off`` is not a gate pause, but a
camera input with no camera stops, so it counts. ``yazses stop`` is listed as a last resort (it
ends dictation too) and is not counted towards I4. Every row is anchored to the code by
:func:`test_every_stop_route_is_anchored_to_the_code`, so a route that is renamed or removed fails
here instead of drifting silently.

**S6 -- what can undo a stop?** After a voice stop the gate is in one of
:class:`~yazses.handsfree.safety.SafetyState`'s states; :func:`derive_resume_routes` finds what
can re-arm it by walking the code -- the real CLI tree, every ``.resume(`` call and ``"resume"``
token under ``src/yazses``, the switch and chord vocabularies, and the spoken grammars -- so a
new resume route fails a test instead of needing someone to add it to a table. The S6 tests **pin a deliberate design choice pending co-design question
Q1** (no spoken resume, no tray item: resume is CLI or Settings only, gap G2). They are a
characterisation of the current design, *not* an endorsement of it: if Q1 is decided the other
way, these tests are meant to fail, so the change shows up as a visible diff here.

Dependency semantics (an honest model, not a measurement): ``terminal`` and ``window`` each need
a way to drive them, so a CLI route needs ``keyboard`` too, and a Settings-window route needs the
``keyboard`` (Alt+P / Tab) or the ``pointer`` (click) -- they appear as two rows. A voice stop is
evaluated on a finished dictation burst, so it also needs whatever opens the burst: the
dictation key (``keyboard``) or a face-switch hold (``camera``). EMG / biosignal hold triggers
and the mic-driven inputs (mouth switch, Morse, vocal joystick) are outside this dependency
vocabulary and are not modelled as triggers.

Pure: no camera, no microphone, no socket, no daemon thread. The daemon's stop and resume
handlers run for real against a bare namespace and a real gate on a fabricated clock; only the
desktop notification (feedback, not what is checked) is replaced.
"""
from __future__ import annotations

import ast
import functools
import inspect
import re
import textwrap
import types
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import yazses
from yazses.config import Config, HandsfreeSafetyConfig, HotkeyConfig, load_config_checked
from yazses.core.daemon import Daemon
from yazses.facegesture import switches as fg_switches
from yazses.gesture import engine as chord_engine
from yazses.gesture.runtime import SOURCE_NAME as CHORD_SOURCE
from yazses.gesture.runtime import GestureRuntime
from yazses.handsfree import preset, stopword
from yazses.handsfree.observability import HandsFreeFacts
from yazses.handsfree.panel import (
    FeatureFact,
    IpcCall,
    PanelInputs,
    build_panel,
    stop_without_state,
    window_shortcuts_sentence,
    wired_switch_actions,
)
from yazses.handsfree.safety import HandsFreeSafety, SafetyState, SafetyStatus
from yazses.headpointer.controller import SOURCE_NAME as POINTER_SOURCE
from yazses.ipc.protocol import Request

SRC = Path(yazses.__file__).resolve().parent

DEPENDENCIES = frozenset({"camera", "mic_open", "pointer", "keyboard", "window", "terminal"})
HANDS = frozenset({"pointer", "keyboard"})


# =============================================================================== the S1 model


class _LiveRuntime:
    """Stand-in for a running Head-Pointer: ``active`` and a ``command`` that succeeds."""

    active = True

    def command(self, _action: str, _params: object = None) -> dict:
        return {"ok": True}


class _OpenMicInput:
    """Stand-in for a mic-driven input (Vocal Joystick, Mouth Switch, Vocal Morse) whose
    microphone is open: a pause adds it to the scope, as the real ``toggle`` does then."""

    def __init__(self, name: str) -> None:
        self.name = name

    def toggle(self, _action: str, scope: list[str], _reasons: list[str]) -> bool:
        scope.append(self.name)
        return True


#: Every attribute ``Daemon._handle_handsfree`` reads off the daemon, and so every one
#: :func:`_daemon_for` must supply. Checked against the handler's source by
#: :func:`test_the_handler_reads_only_what_the_stand_in_daemon_supplies`, so a new pausable
#: input added to the handler fails there instead of silently reading ``None``.
HANDLER_READS = frozenset({
    "_handsfree_safety", "_headpointer", "_vocaljoystick", "_mouthswitch", "_morsevox",
    "_mousegrid", "_biosignal", "_biosignal_check_gate", "_biosignal_release_governor",
    "_biosignal_heartbeat", "_camera_switch", "_emg_hold", "_handsfree_switches_paused",
    "_gesture", "_handsfree_paused_gesture",
})


def _chord_runtime(cfg: Config) -> GestureRuntime | None:
    """The real chord runtime and engine, running when a chord is bound; no camera."""
    if not cfg.gesture.enabled:
        return None
    bound, _problems = chord_engine.parse_chords(cfg.gesture.chords)
    if not bound:
        return None
    runner = types.SimpleNamespace(engine=chord_engine.ChordEngine(bound, {}))
    return GestureRuntime(runner=runner)


def _daemon_for(cfg: Config) -> types.SimpleNamespace:
    """The daemon state `handsfree pause` sees under ``cfg``.

    The gate comes from the daemon's own builder (``None`` while ``[handsfree_safety]`` is
    off). The Head-Pointer and the mic-driven inputs are stand-ins, present when their section
    is enabled -- an upper bound: an enabled pointer with no camera, or a mouth switch whose
    microphone is closed, has nothing to pause either. The camera switch is the one the
    daemon's real registration fills (:func:`_camera_daemon_for`): with the gate off the
    handler stops the face switch and gaze through it (#1017).
    """
    d = types.SimpleNamespace(_config=cfg, _biosignal=None, _handsfree_switches_paused=False,
                              _handsfree_paused_gesture=False)
    d._gesture = _chord_runtime(cfg)
    held = types.SimpleNamespace(release=lambda: False)  # nothing squeezed
    d._emg_hold = held if (cfg.emg.device_port or cfg.emg.ble_address) else None
    d._camera_switch = _camera_daemon_for(cfg)._camera_switch
    d._handsfree_safety = Daemon._build_handsfree_safety(d, cfg)
    d._headpointer = _LiveRuntime() if cfg.headpointer.enabled else None
    d._vocaljoystick = _OpenMicInput("Vocal Joystick") if cfg.vocaljoystick.enabled else None
    d._mouthswitch = _OpenMicInput("Mouth-Sound Switch") if cfg.mouthswitch.enabled else None
    d._morsevox = _OpenMicInput("Vocal Morse") if cfg.morsevox.enabled else None
    # The Voice Mouse Grid only reads the gate's flag; any object stands in for it (#1022).
    d._mousegrid = object() if cfg.mousegrid.enabled else None
    return d


def _pause_reply(cfg: Config) -> dict:
    return Daemon._handle_handsfree(_daemon_for(cfg), Request("handsfree", {"action": "pause"}))


def _pausable(cfg: Config) -> bool:
    """Does `handsfree pause` have anything to stop? Asks the real ``Daemon._handle_handsfree``.

    With nothing to pause the handler replies "nothing hands-free is running" and no stop
    route does anything.
    """
    return _pause_reply(cfg)["ok"] is True


def _stop_phrase_on(cfg: Config) -> bool:
    phrase = cfg.handsfree_safety.stop_phrase
    return bool(phrase.strip()) and stopword.problem(phrase) is None


def _switch_bindings(cfg: Config) -> dict[str, str]:
    if not cfg.facegesture.enabled:
        return {}
    bindings, _problems = fg_switches.parse_bindings(
        cfg.facegesture.switches, cfg.facegesture.gesture, cfg.facegesture.mode
    )
    return bindings


def _chord_bindings(cfg: Config) -> dict[str, str]:
    if not cfg.gesture.enabled:
        return {}
    bound, _problems = chord_engine.parse_chords(cfg.gesture.chords)
    return bound


def fg_switches_wired(cfg: Config) -> tuple[str, ...]:
    """The face-switch actions the daemon wires: all of them, ``pause_pointer`` included,
    since the face switch it is bound on is always something to pause (#1017)."""
    return wired_switch_actions()


class _CameraOwner:
    """Stand-in for a camera owner with its own capture (the face switch, the gaze targeter):
    the attributes ``Daemon._register_camera_consumers`` reads, and a ``pause_camera`` that
    records it was called."""

    camera_held = True
    camera_failure = ""
    camera_index = 0

    def __init__(self, name: str) -> None:
        self.name = name
        self.paused = 0

    def pause_camera(self) -> None:
        self.paused += 1

    def resume_camera(self) -> None:
        pass


def _camera_daemon_for(cfg: Config) -> types.SimpleNamespace:
    """The daemon state ``Daemon._register_camera_consumers`` sees under ``cfg``.

    The shared camera comes from the daemon's own builder (lazy: it opens nothing). The face
    switch and the gaze targeter are stand-ins, present under the conditions their builders
    check first (``_build_face_gesture_source``, ``_build_gaze_targeter``; pinned by the
    anchor test) -- an upper bound, as in :func:`_daemon_for`: a gaze targeter with no
    calibration is never built.
    """
    from yazses.perception.switch import CameraSwitch

    d = types.SimpleNamespace(_config=cfg, _saved_camera=None, _gaze_camera_start_note="")
    d._perception = Daemon._build_perception_source(d, cfg)
    d._extra_activations = [_CameraOwner("facegesture")] if cfg.facegesture.enabled else []
    gaze_built = cfg.gaze.enabled and (cfg.gaze.route_dictation or cfg.gaze.deixis)
    d._gaze_targeter = _CameraOwner("gaze") if gaze_built else None
    d._camera_switch = CameraSwitch()
    d._describe_cameras = lambda *_a: None
    d._start_cover_watch = lambda *_a: None
    Daemon._register_camera_consumers(d)
    return d


def _camera_consumers(cfg: Config) -> tuple[str, ...]:
    """What `yazses camera off` would release under ``cfg``: the consumers the daemon's real
    registration code puts on a real :class:`~yazses.perception.switch.CameraSwitch`."""
    return tuple(c.name for c in _camera_daemon_for(cfg)._camera_switch._consumers)


@dataclass(frozen=True)
class StopRoute:
    id: str
    needs: frozenset[str]
    enabled: Callable[[Config], bool]
    #: Where in the code this route is decided (checked by the anchor test).
    where: str
    #: A stop that also ends dictation. Listed so the table is complete, but not counted
    #: towards I4: a stop that takes everything down is not a hands-free stop.
    last_resort: bool = False


STOP_ROUTES: tuple[StopRoute, ...] = (
    StopRoute(
        "cli_handsfree_pause", frozenset({"terminal", "keyboard"}), _pausable,
        "cli.py handsfree pause -> IPC handsfree -> Daemon._handle_handsfree",
    ),
    StopRoute(
        "panel_pause_keyboard", frozenset({"window", "keyboard"}), _pausable,
        "handsfree/panel.py Pause button, Alt+P (Tab on macOS)",
    ),
    StopRoute(
        "panel_pause_click", frozenset({"window", "pointer"}), _pausable,
        "handsfree/panel.py Pause button, clicked",
    ),
    StopRoute(
        "voice_stop_via_hotkey", frozenset({"mic_open", "keyboard"}),
        lambda cfg: _pausable(cfg) and _stop_phrase_on(cfg),
        "Daemon._try_voice_stop on a burst opened by the [hotkey] dictation key",
    ),
    StopRoute(
        "voice_stop_via_face_switch", frozenset({"mic_open", "camera"}),
        lambda cfg: _pausable(cfg) and _stop_phrase_on(cfg) and any(
            a in fg_switches.HOLD_ACTIONS for a in _switch_bindings(cfg).values()
        ),
        "Daemon._try_voice_stop on a burst opened by a face-switch hold",
    ),
    StopRoute(
        "face_switch_pause", frozenset({"camera"}),
        lambda cfg: "pause_pointer" in _switch_bindings(cfg).values()
        and "pause_pointer" in fg_switches_wired(cfg),
        "facegesture pause_pointer (switches.SAFE_ACTIONS), wired in the daemon",
    ),
    StopRoute(
        "chord_pause", frozenset({"camera"}),
        lambda cfg: "pause_pointer" in _chord_bindings(cfg).values()
        and bool(cfg.handsfree_safety.enabled or cfg.headpointer.enabled),
        "gesture/runtime.py pause_pointer handler (gate, else a live Head-Pointer)",
    ),
    StopRoute(
        # Not a gate pause: it releases every camera consumer, and a camera input with no
        # camera stops -- the face switch's capture loop ends any open hold (``_drain``).
        "camera_off", frozenset({"terminal", "keyboard"}),
        lambda cfg: bool(_camera_consumers(cfg)),
        "cli.py camera off -> IPC camera -> Daemon._handle_camera -> CameraSwitch.set(False), "
        "over the consumers Daemon._register_camera_consumers registers",
    ),
    StopRoute(
        "daemon_stop", frozenset({"terminal", "keyboard"}), lambda _cfg: True,
        "cli.py stop: stops the daemon, and dictation with it",
        last_resort=True,
    ),
)


def enabled_routes(cfg: Config) -> tuple[str, ...]:
    """The stop routes this config sets up, in table order. Pure."""
    return tuple(r.id for r in STOP_ROUTES if r.enabled(cfg))


def _routes(ids: tuple[str, ...]) -> list[StopRoute]:
    return [r for r in STOP_ROUTES if r.id in ids]


def avoiding(
    cfg: Config, failed: frozenset[str], *, last_resort: bool = False
) -> tuple[str, ...]:
    """Enabled routes whose dependencies exclude every component in ``failed``.

    Last-resort routes (``yazses stop``) count only when ``last_resort`` is set.
    """
    return tuple(
        r.id for r in _routes(enabled_routes(cfg))
        if not (r.needs & failed) and (last_resort or not r.last_resort)
    )


# =========================================================================== configs (S1)

CONFIGS: dict[str, str] = {
    "preset": "[handsfree]\nenabled = true\n",
    "preset_stop_phrase_off": "[handsfree]\nenabled = true\nvoice_stop = false\n",
    "preset_no_chords": "[handsfree]\nenabled = true\nchords = false\n",
    "preset_no_chords_no_stop_phrase": (
        "[handsfree]\nenabled = true\nchords = false\nvoice_stop = false\n"
    ),
    "preset_switch_only": (
        "[handsfree]\nenabled = true\ngaze = false\npointer = false\nchords = false\n"
    ),
    "face_switch_only": "[facegesture]\nenabled = true\n",
    "face_switch_with_gate": (
        "[facegesture]\nenabled = true\n[handsfree_safety]\nenabled = true\n"
    ),
    "face_switch_mapped_to_pause_with_gate": (
        "[handsfree_safety]\nenabled = true\n[facegesture]\nenabled = true\n"
        '[[facegesture.switches]]\ngesture = "brow_raise"\nintent = "pause_pointer"\n'
    ),
    "gaze_only": "[gaze]\nenabled = true\n",
    "headpointer_only": "[headpointer]\nenabled = true\n",
}

#: The characterisation: which stop routes each config sets up today. A change here is a
#: change in who can stop hands-free input, and should be read as one.
EXPECTED_ROUTES: dict[str, tuple[str, ...]] = {
    "preset": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "voice_stop_via_hotkey", "voice_stop_via_face_switch", "chord_pause",
        "camera_off", "daemon_stop",
    ),
    "preset_stop_phrase_off": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click", "chord_pause",
        "camera_off", "daemon_stop",
    ),
    "preset_no_chords": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "voice_stop_via_hotkey", "voice_stop_via_face_switch", "camera_off", "daemon_stop",
    ),
    "preset_no_chords_no_stop_phrase": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "camera_off", "daemon_stop",
    ),
    "preset_switch_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "voice_stop_via_hotkey", "voice_stop_via_face_switch", "camera_off", "daemon_stop",
    ),
    # #1017: with no gate, `handsfree pause` stops a face switch or gaze running alone.
    "face_switch_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "camera_off", "daemon_stop",
    ),
    "face_switch_with_gate": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "camera_off", "daemon_stop",
    ),
    "face_switch_mapped_to_pause_with_gate": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click", "face_switch_pause",
        "camera_off", "daemon_stop",
    ),
    "gaze_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "camera_off", "daemon_stop",
    ),
    "headpointer_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "camera_off", "daemon_stop",
    ),
}

#: Configs that violate I4 today. Each is a finding, recorded rather than fixed (freeze), and
#: marks its case of :func:`test_i4_some_stop_route_avoids_camera_and_pointer` as a strict
#: xfail. Empty: every config below has a non-last-resort stop that needs neither the camera
#: nor the pointer -- for a face switch or gaze alone, `yazses handsfree pause` (since #1017)
#: and `yazses camera off`.
I4_FINDINGS: dict[str, str] = {}


def _load(tmp_path: Path, name: str) -> Config:
    path = tmp_path / f"{name}.toml"
    path.write_text(CONFIGS[name], encoding="utf-8")
    loaded = load_config_checked(path)
    refusals = [p for p in loaded.problems if p.section == "handsfree"]
    assert not refusals, refusals
    return loaded.config


# ============================================================================== S1 tests


def test_dependency_sets_use_only_the_named_vocabulary():
    for route in STOP_ROUTES:
        assert route.needs and route.needs <= DEPENDENCIES, route.id
    assert len({r.id for r in STOP_ROUTES}) == len(STOP_ROUTES)


def test_every_stop_route_is_anchored_to_the_code():
    """Each row of STOP_ROUTES names something that exists and still does what the row says."""
    from yazses.cli import handsfree_app

    # cli_handsfree_pause: the command exists and the panel's terminal spelling matches it.
    assert {"pause", "resume"} <= {c.name for c in handsfree_app.registered_commands}
    assert stop_without_state().cli == "yazses handsfree pause"
    assert 'server.register("handsfree", self._handle_handsfree)' in inspect.getsource(
        Daemon._start_ipc_server
    )

    # panel_pause_*: the button takes no position, and the keyboard spelling is promised.
    pause = stop_without_state()
    assert pause.ipc == IpcCall("handsfree", (("action", "pause"),)) and pause.enabled
    assert "Alt+P" in window_shortcuts_sentence("linux")
    assert "Tab reaches Pause" in window_shortcuts_sentence("darwin")

    # voice_stop_*: the phrase is a config key, the default matches, the daemon pauses on it.
    assert "stop_phrase" in HandsfreeSafetyConfig.__dataclass_fields__
    assert stopword.matches("Pause hands-free.", stopword.DEFAULT_STOP_PHRASE)
    assert '{"action": "pause"}' in inspect.getsource(Daemon._try_voice_stop)
    # ... evaluated on a dictation burst, opened by the dictation key or a face-switch hold.
    assert {"key", "mode"} <= set(HotkeyConfig.__dataclass_fields__)
    assert fg_switches.legacy_action("full_text") in fg_switches.HOLD_ACTIONS

    # face_switch_pause: a vocabulary action that bypasses the gate, wired in every
    # configuration -- with neither the gate nor a running Head-Pointer it runs the handler.
    assert "pause_pointer" in fg_switches.ACTIONS
    assert "pause_pointer" in fg_switches.SAFE_ACTIONS
    gated = Config()
    gated.handsfree_safety.enabled = True
    assert "pause_pointer" in fg_switches_wired(gated)
    assert "pause_pointer" in fg_switches_wired(Config())
    assert '{"action": "pause"}' in inspect.getsource(Daemon._switch_pause_all)
    assert "self._switch_pause_all" in inspect.getsource(Daemon._build_face_gesture_source)

    # chord_pause: the chord action exists and the preset binds it.
    assert "pause_pointer" in chord_engine.ACTIONS
    assert preset.CHORDS_STOP in chord_engine.parse_chords({preset.CHORDS_STOP: "pause_pointer"})[0]

    # camera_off: the command, the IPC registration, and the handler switching every
    # consumer off ...
    from yazses.cli import camera_app

    assert "off" in {c.name for c in camera_app.registered_commands}
    assert 'server.register("camera", self._handle_camera)' in inspect.getsource(
        Daemon._start_ipc_server
    )
    assert "switch.set(False)" in inspect.getsource(Daemon._handle_camera)
    # ... the stand-ins in _camera_daemon_for exist under the builders' own conditions ...
    assert "not cfg.facegesture.enabled" in inspect.getsource(Daemon._build_face_gesture_source)
    assert "cfg.gaze.enabled and (cfg.gaze.route_dictation or cfg.gaze.deixis)" in (
        inspect.getsource(Daemon._build_gaze_targeter)
    )
    # ... and have the method the registration looks for ...
    from yazses.facegesture.backend import FaceGestureBackend
    from yazses.gaze.targeter import GazeTargeter

    for real in (FaceGestureBackend, GazeTargeter):
        assert callable(getattr(real, "pause_camera", None)), real
    # ... and the face switch's capture loop, once paused, ends every open hold.
    run = inspect.getsource(FaceGestureBackend.run)
    assert "self._paused.is_set()" in run and "self._drain()" in run
    assert "self._paused.set()" in inspect.getsource(FaceGestureBackend.pause_camera)
    assert "switch.reset()" in inspect.getsource(FaceGestureBackend._drain)
    # A default install owns no camera, so there is nothing for `camera off` to release.
    assert _camera_consumers(Config()) == ()

    # daemon_stop: the command exists.
    from yazses.cli import app

    assert "stop" in {c.name or c.callback.__name__ for c in app.registered_commands}


def _attrs_read_off_self(fn: Callable) -> set[str]:
    """``self.x`` and ``getattr(self, "x", ...)`` names in ``fn``'s body."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    names: set[str] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "self"):
            names.add(node.attr)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "getattr" and len(node.args) >= 2
              and isinstance(node.args[0], ast.Name) and node.args[0].id == "self"
              and isinstance(node.args[1], ast.Constant)):
            names.add(str(node.args[1].value))
    return names


def test_the_handler_reads_only_what_the_stand_in_daemon_supplies():
    """``_pausable`` asks the real handler; this keeps the namespace it asks with complete."""
    assert _attrs_read_off_self(Daemon._handle_handsfree) <= HANDLER_READS
    supplied = set(vars(_daemon_for(Config())))
    # The biosignal helpers are only reached with ``_biosignal`` set, which it never is here.
    assert HANDLER_READS - supplied == {
        "_biosignal_check_gate", "_biosignal_release_governor", "_biosignal_heartbeat",
    }


def test_nothing_pausable_means_the_real_handler_refuses():
    """The ground truth behind ``_pausable``: an all-default config has nothing to pause."""
    reply = _pause_reply(Config())
    assert reply["ok"] is False and "nothing hands-free is running" in str(reply["reason"])


@pytest.mark.parametrize(("name", "owner", "label"), [
    ("face_switch_only", "facegesture", "Face switch"), ("gaze_only", "gaze", "Gaze"),
])
def test_with_the_global_stop_off_handsfree_pause_and_camera_off_both_stop(
    tmp_path, name, owner, label
):
    """A face switch (or gaze) on and ``[handsfree_safety]`` off (#1017).

    `handsfree pause` -- and so every route that goes through it -- stops the input through
    the camera switch the daemon's real registration fills, and names it. `yazses camera
    off` still stops it too. (For the face switch, the pause ends any open hold:
    ``tests/test_handsfree_pause_camera_inputs.py``.)
    """
    cfg = _load(tmp_path, name)
    assert getattr(cfg, owner).enabled and not cfg.handsfree_safety.enabled
    d = _daemon_for(cfg)
    assert d._handsfree_safety is None
    switch = d._camera_switch
    reply = Daemon._handle_handsfree(d, Request("handsfree", {"action": "pause"}))
    assert reply == {"ok": True, "scope": [label]}
    assert switch.withheld == (owner,) and switch.is_on

    d = _camera_daemon_for(cfg)
    owners = [*d._extra_activations, *([d._gaze_targeter] if d._gaze_targeter else [])]
    assert [o.name for o in owners] == [owner]
    assert d._camera_switch.set(False) is True
    assert owners[0].paused == 1
    assert enabled_routes(cfg) == EXPECTED_ROUTES[name]


@pytest.mark.parametrize("name", sorted(CONFIGS))
def test_enabled_routes_per_config_are_pinned(tmp_path, name):
    assert enabled_routes(_load(tmp_path, name)) == EXPECTED_ROUTES[name]


def test_the_model_agrees_with_the_presets_own_stop_list(tmp_path):
    """`yazses handsfree explain` lists CLI, panel, voice (if on) and chord (if on); so do we."""
    for name in ("preset", "preset_stop_phrase_off", "preset_no_chords",
                 "preset_no_chords_no_stop_phrase"):
        cfg = _load(tmp_path, name)
        listed = preset.stop_paths(cfg.handsfree)
        ours = enabled_routes(cfg)
        assert any("voice" in r for r in ours) == any("stop phrase" in p for p in listed), name
        assert ("chord_pause" in ours) == any("chord" in p for p in listed), name
        assert "cli_handsfree_pause" in ours and any("yazses handsfree pause" in p for p in listed)


def test_preset_has_a_stop_route_avoiding_camera_and_pointer(tmp_path):
    """I4 for the hands-free preset: some stop survives a lost camera and a runaway pointer."""
    cfg = _load(tmp_path, "preset")
    assert avoiding(cfg, frozenset({"camera", "pointer"}))


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(n, marks=pytest.mark.xfail(strict=True, reason=I4_FINDINGS[n]))
        if n in I4_FINDINGS else n
        for n in sorted(CONFIGS)
    ],
)
def test_i4_some_stop_route_avoids_camera_and_pointer(tmp_path, name):
    cfg = _load(tmp_path, name)
    assert avoiding(cfg, frozenset({"camera", "pointer"})), (
        f"{name}: no enabled stop route avoids both camera and pointer; "
        f"enabled = {enabled_routes(cfg)}"
    )


def test_preset_no_hands_stop_routes_all_need_the_camera(tmp_path):
    """For a user with no usable hands, every stop the preset gives them runs through the camera.

    Characterisation: the routes avoiding pointer *and* keyboard are exactly the face-switch
    voice stop and the chord, both camera-dependent. `camera off` and `yazses stop` are typed
    commands, so they need the keyboard and are not among them even counting the last resort.
    """
    cfg = _load(tmp_path, "preset")
    no_hands = avoiding(cfg, HANDS, last_resort=True)
    assert no_hands == ("voice_stop_via_face_switch", "chord_pause")
    assert all("camera" in r.needs for r in _routes(no_hands))


@pytest.mark.xfail(strict=True, reason=(
    "#816 S1: under the preset a user with no hands has no stop once the camera is lost -- the "
    "voice stop needs a burst, and the only hands-free burst opener is the face switch (camera); "
    "`camera off`, `handsfree pause` and `yazses stop` all need a keyboard; "
    "the note's section 8 'Camera lost -> voice stop' holds only with the dictation key"
))
def test_preset_no_hands_stop_survives_camera_loss(tmp_path):
    cfg = _load(tmp_path, "preset")
    assert avoiding(cfg, HANDS | {"camera"}, last_resort=True)


# =============================================================================== S6 model


# The S6 resume routes are *derived from the code*, not listed here. Four enumerations feed
# :func:`derive_resume_routes`, and each is falsifiable on its own:
#
# 1. **CLI** -- every leaf of the real Typer/Click command tree whose name says resume or
#    re-arm (:func:`_cli_resume_commands`). An unclassified one fails.
# 2. **Code sites** -- an AST walk over every module under ``src/yazses``
#    (:func:`_resume_sites`) finds every ``<anything>.resume(...)`` call whatever the receiver
#    is called, every non-docstring string constant equal to ``"resume"`` (the IPC action
#    token and the runtimes' command word), every IPC ``.call("<method>", ...)`` to a method
#    whose handler can resume, and every caller of ``_handle_handsfree``. Each (file, enclosing
#    function, kind) must be in :data:`RESUME_SITES`, both ways round.
# 3. **Switch and chord vocabularies** -- any face-switch or chord action whose name says
#    resume / arm becomes a route needing only the camera.
# 4. **Spoken grammars** -- any rule of any registered command grammar whose action says
#    resume / arm, or that classifies a resume phrase as a command, becomes a route needing
#    only an open microphone.
#
# What this does *not* catch: a resume reached through a computed action string (no literal
# ``"resume"`` anywhere on the path) or an IPC call whose method name is itself computed --
# the tray's generic ``_call(method)`` is one. :func:`test_q1_the_tray_has_no_hands_free_item`
# covers the tray's menus separately. Nor a *second* ``.resume()`` call or ``"resume"`` token
# inside a function already listed: sites are grouped per (file, function, kind), so a new
# resume added next to an existing one in, say, ``Daemon._handle_handsfree`` adds no new key.

#: The routes a person can start a resume with, and what each needs. Only routes found by
#: the derivation are used; an entry here that nothing finds fails the pin test.
RESUME_ROUTE_NEEDS: dict[str, frozenset[str]] = {
    "cli_handsfree_resume": frozenset({"terminal", "keyboard"}),
    "cli_headpointer_resume": frozenset({"terminal", "keyboard"}),
    "cli_gesture_resume": frozenset({"terminal", "keyboard"}),
    "panel_resume_keyboard": frozenset({"window", "keyboard"}),
    "panel_resume_click": frozenset({"window", "pointer"}),
}

#: The CLI command paths that resume, by route.
CLI_RESUME_ROUTES: dict[tuple[str, ...], str] = {
    ("handsfree", "resume"): "cli_handsfree_resume",
    ("headpointer", "resume"): "cli_headpointer_resume",
    ("gesture", "resume"): "cli_gesture_resume",
}

_PANEL = ("panel_resume_keyboard", "panel_resume_click")
_CALL, _WORD, _IPC, _HANDLER = ".resume()", '"resume"', "ipc", "_handle_handsfree()"

#: Every resume site under ``src/yazses`` (see 2. above). A tuple value names the routes the
#: site is the entry point of; a string says why it is not an entry point. A new site --
#: a spoken resume, a tray item, a switch action wired to the gate -- fails until it is read
#: and classified here.
RESUME_SITES: dict[tuple[str, str, str], tuple[str, ...] | str] = {
    # --- entry points
    ("cli.py", "handsfree_resume", _WORD): ("cli_handsfree_resume",),
    ("cli.py", "headpointer_resume", _WORD): ("cli_headpointer_resume",),
    ("cli.py", "gesture_resume", _WORD): ("cli_gesture_resume",),
    ("handsfree/panel.py", "_actions", _WORD): _PANEL,
    # --- hops on the routes above
    ("cli.py", "_handsfree_call", _IPC): "the CLI's IPC helper (pause and resume)",
    ("cli.py", "_headpointer_call", _IPC): "the CLI's IPC helper (every headpointer action)",
    ("cli.py", "_gesture_call", _IPC): "the CLI's IPC helper (every gesture action)",
    ("core/daemon.py", "Daemon._handle_handsfree", _WORD):
        "the `handsfree` IPC handler: validates and dispatches the action",
    ("core/daemon.py", "Daemon._handle_handsfree", _CALL):
        "the `handsfree` IPC handler re-arming the gate",
    ("gesture/runtime.py", "GestureRuntime.command", _WORD): "the `gesture` IPC action",
    ("gesture/runtime.py", "GestureRuntime.command", _CALL): "re-arms the chord source only",
    ("headpointer/runtime.py", "HeadPointerRuntime.command", _WORD):
        "the `headpointer` IPC action",
    ("headpointer/runtime.py", "HeadPointerRuntime.command", _CALL):
        "calls HeadPointerController.resume",
    ("headpointer/controller.py", "HeadPointerController.resume", _CALL):
        "re-arms the Head-Pointer source only",
    ("handsfree/panel.py", "PanelModel.primary", _WORD): "which panel button is primary",
    ("settingsui/handsfree_panel.py", "", _WORD): "the Alt+R mnemonic table",
    ("settingsui/handsfree_panel.py", "HandsFreePanel.__init__", _WORD):
        "the Qt button for the panel model's Resume action",
    ("settingsui/handsfree_panel.py", "HandsFreePanel._set_tab_order", _WORD): "tab order",
    ("settingsui/handsfree_panel.py", "HandsFreePanel.render", _WORD): "button rendering",
    ("settingsui/handsfree_panel.py", "HandsFreePanel._mark_primary", _WORD): "styling",
    ("vocaljoystick/runtime.py", "VocalJoystickRuntime.command", _WORD):
        "reached only through toggle, from Daemon._handle_handsfree",
    ("vocaljoystick/runtime.py", "VocalJoystickRuntime.toggle", _WORD):
        "called by Daemon._handle_handsfree",
    ("mouthswitch/runtime.py", "MouthSwitchRuntime.command", _WORD):
        "reached only through toggle, from Daemon._handle_handsfree",
    ("mouthswitch/runtime.py", "MouthSwitchRuntime.toggle", _WORD):
        "called by Daemon._handle_handsfree",
    ("morsevox/runtime.py", "MorseRunner.toggle", _WORD): "called by Daemon._handle_handsfree",
    # --- not a resume at all
    ("core/daemon.py", "Daemon._try_voice_stop", _HANDLER):
        "the voice stop: sends {'action': 'pause'} only (test_q1_there_is_no_spoken_resume)",
    ("core/daemon.py", "Daemon._switch_pause_all._pause", _HANDLER):
        "a face switch's pause_pointer with the gate off: sends {'action': 'pause'} only",
    ("cli.py", "handsfree_disable", _IPC): "sends action='pause' before turning the preset off",
    ("cli.py", "facegesture_status", _IPC): "status only",
    ("system/doctor.py", "_headpointer_daemon_view", _IPC): "status only",
    ("core/daemon.py", "Daemon._biosignal_set_accounting", _WORD):
        "the biosignal exposure clock (pause/resume accounting), not the gate",
    ("biosignal/fprate.py", "BudgetGovernor.__init__", _WORD):
        "release_word: display text in explain(), bound to nothing",
    ("perception/switch.py", "CameraSwitch._resume_one", _CALL):
        "the camera on/off switch reopening a camera consumer, not re-arming the gate",
}

#: IPC methods whose handler can resume something (registered in Daemon._start_ipc_server).
RESUME_CAPABLE_METHODS = frozenset({"handsfree", "headpointer", "gesture", "facegesture"})

_RESUMEISH = re.compile(r"resum|re-?arm|(?:^|_)arm(?:$|_)|unpause", re.IGNORECASE)


def _cli_resume_commands() -> set[tuple[str, ...]]:
    """Every leaf command of the real CLI whose name says resume or re-arm."""
    import typer

    from yazses.cli import app

    def leaves(cmd, path: tuple[str, ...]):
        subs = getattr(cmd, "commands", None)
        if subs:
            for name, sub in subs.items():
                yield from leaves(sub, (*path, name))
        else:
            yield path

    all_paths = list(leaves(typer.main.get_command(app), ()))
    assert len(all_paths) > 50, "the CLI walk found too few commands to be the real tree"
    return {p for p in all_paths if _RESUMEISH.search(p[-1])}


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out: set[int] = set()
    for node in ast.walk(tree):
        if (isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and node.body and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)):
            out.add(id(node.body[0].value))
    return out


@functools.lru_cache(maxsize=None)
def _resume_sites(root: Path = SRC) -> frozenset[tuple[str, str, str]]:
    """(file, enclosing qualname, kind) for every resume site under ``root`` (``src/yazses``).

    Cached: it parses every module, and the source does not change during a run.
    """
    found: set[tuple[str, str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_nodes(tree)

        def walk(node: ast.AST, qual: tuple[str, ...], rel=rel, docstrings=docstrings) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    walk(child, (*qual, child.name))
                    continue
                where = ".".join(qual)
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute):
                    attr = child.func.attr
                    if attr == "resume":
                        found.add((rel, where, _CALL))
                    elif attr == "_handle_handsfree":
                        found.add((rel, where, _HANDLER))
                    elif (attr == "call" and child.args
                          and isinstance(child.args[0], ast.Constant)
                          and child.args[0].value in RESUME_CAPABLE_METHODS):
                        found.add((rel, where, _IPC))
                if (isinstance(child, ast.Constant) and child.value == "resume"
                        and id(child) not in docstrings):
                    found.add((rel, where, _WORD))
                walk(child, qual)

        walk(tree, ())
    return frozenset(found)


def _vocabulary_resume_actions() -> set[str]:
    return {a for a in (*fg_switches.ACTIONS, *chord_engine.ACTIONS) if _RESUMEISH.search(a)}


#: Phrases a spoken resume would plausibly use; each must stay plain dictation.
SPOKEN_RESUME_PHRASES = (
    "resume", "resume hands-free", "resume hands free", "re-arm hands-free", "rearm",
    "unpause", "start hands-free", "继续",
)


def _spoken_resume_rules() -> set[str]:
    from yazses.commands.grammar import classify
    from yazses.commands.grammars.registry import get_grammar, registered_languages
    from yazses.commands.types import IntentType

    hits: set[str] = set()
    for lang in registered_languages():
        for rule in get_grammar(lang).rules:
            if _RESUMEISH.search(rule.action):
                hits.add(f"{lang}:{rule.action}")
        for phrase in SPOKEN_RESUME_PHRASES:
            intent = classify(phrase, language=lang)
            if intent.intent is not IntentType.DICTATE:
                hits.add(f"{lang}:{phrase!r}->{intent.action}")
    return hits


def _unclassified_message(sites: set[tuple[str, str, str]]) -> str:
    return (
        f"classify {sorted(sites)} in RESUME_SITES ({__file__}): for each, a tuple of route "
        "ids (from RESUME_ROUTE_NEEDS) if it is an entry point a person can start a resume "
        "from, else a reason string saying why it is not"
    )


def _stale_message(sites: set[tuple[str, str, str]]) -> str:
    return (
        f"remove {sorted(sites)} from RESUME_SITES ({__file__}): the walk no longer finds them "
        "-- if the code moved, re-key the entry to its new (file, function, kind); if it was "
        "deleted, drop the entry"
    )


def derive_resume_routes() -> dict[str, frozenset[str]]:
    """Every resume route the code offers, with what it needs. See the comment above."""
    routes: dict[str, frozenset[str]] = {}
    for path in sorted(_cli_resume_commands()):
        assert path in CLI_RESUME_ROUTES, (
            f"classify the CLI command {path} in CLI_RESUME_ROUTES ({__file__}): "
            "map it to a route id in RESUME_ROUTE_NEEDS"
        )
        rid = CLI_RESUME_ROUTES[path]
        routes[rid] = RESUME_ROUTE_NEEDS[rid]
    for site in sorted(_resume_sites()):
        assert site in RESUME_SITES, _unclassified_message({site})
        entry = RESUME_SITES[site]
        if isinstance(entry, tuple):
            for rid in entry:
                routes[rid] = RESUME_ROUTE_NEEDS[rid]
    for action in sorted(_vocabulary_resume_actions()):
        routes[f"switch_or_chord:{action}"] = frozenset({"camera"})
    for rule in sorted(_spoken_resume_rules()):
        routes[f"spoken:{rule}"] = frozenset({"mic_open"})
    return routes


#: Which gate states a resume route can lift. The gate's resume() is the only way out of
#: PAUSED or FAULTED (safety.py), and every route above ends in it; the panel's admission is
#: checked from the real panel model in test_resume_routes_are_anchored_to_the_code.
RESUMABLE_STATES = frozenset({SafetyState.PAUSED, SafetyState.FAULTED})


class _Clock:
    def __init__(self) -> None:
        self.ms = 10_000.0

    def __call__(self) -> float:
        return self.ms


class _Earcon:
    def play(self, _name: str) -> None:
        pass


SOURCES = (POINTER_SOURCE, fg_switches.SAFETY_SOURCE, CHORD_SOURCE)


def _armed(clock: _Clock) -> HandsFreeSafety:
    gate = HandsFreeSafety(SOURCES, clock=clock)
    for s in SOURCES:
        gate.sample(s)
    assert gate.resume().ok
    return gate


def _pre_stop_states() -> dict[str, tuple[HandsFreeSafety, _Clock]]:
    """Every gate state a voice stop can arrive in, built with the real gate."""
    out: dict[str, tuple[HandsFreeSafety, _Clock]] = {}

    c = _Clock()
    out["active"] = (_armed(c), c)

    c = _Clock()
    g = _armed(c)
    g.fault(fg_switches.SAFETY_SOURCE, "camera lost")
    out["faulted"] = (g, c)

    c = _Clock()
    g = _armed(c)
    c.ms += 5_000
    out["stale"] = (g, c)

    c = _Clock()
    out["never_armed"] = (HandsFreeSafety(SOURCES, clock=c), c)

    c = _Clock()
    g = _armed(c)
    g.pause("paused by the user")
    out["already_paused"] = (g, c)

    c = _Clock()
    g = HandsFreeSafety(SOURCES, clock=c)
    g.allow_auto_rearm(fg_switches.SAFETY_SOURCE, fg_switches.REARM_AFTER_MS)
    for s in SOURCES:
        g.sample(s)
    assert g.resume().ok
    c.ms += 5_000
    g.poll()  # a staleness disarm: the one kind auto re-arm may undo
    out["hold_only_stale"] = (g, c)

    for name, (gate, _clk) in out.items():
        assert isinstance(gate.status().state, SafetyState), name
    return out


def _voice_stop(tmp_path: Path, gate: HandsFreeSafety, monkeypatch) -> dict:
    """Run the daemon's real voice-stop path, on the preset's real config, against ``gate``."""
    monkeypatch.setattr("yazses.system.notify.notify", lambda *a, **k: None)
    cfg = _load(tmp_path, "preset")
    d = types.SimpleNamespace(
        _config=cfg, _handsfree_safety=gate, _headpointer=None, _earcon=_Earcon(),
        _gaze_targeter=None, _extra_activations=[],
    )
    d._handle_handsfree = lambda request: Daemon._handle_handsfree(d, request)
    event: dict = {}
    assert Daemon._try_voice_stop(d, cfg.handsfree_safety.stop_phrase, event) is True
    return event


def _post_stop_states(tmp_path: Path, monkeypatch) -> dict[str, SafetyState]:
    out: dict[str, SafetyState] = {}
    for name, (gate, clock) in _pre_stop_states().items():
        _voice_stop(tmp_path, gate, monkeypatch)
        # Let every camera come back, for longer than any auto re-arm window. A stop that
        # undid itself here would be a resume route that needs nobody.
        for _ in range(40):
            clock.ms += 100
            for s in SOURCES:
                gate.sample(s)
        out[name] = gate.status().state
        assert not any(gate.gate(s).allowed for s in SOURCES), name
    return out


# ============================================================================== S6 tests


def test_states_reachable_after_a_voice_stop(tmp_path, monkeypatch):
    """Whatever state the gate was in, a voice stop leaves it PAUSED, and it stays there."""
    states = _post_stop_states(tmp_path, monkeypatch)
    assert set(states.values()) == {SafetyState.PAUSED}, states


def test_resume_routes_are_anchored_to_the_code():
    # The panel offers Resume (PAUSED) / Recover (FAULTED), enabled, over the handsfree IPC.
    for state in RESUMABLE_STATES:
        model = build_panel(_panel_inputs(state))
        resume = model.action("resume")
        assert resume is not None and resume.enabled, state
        assert resume.ipc == IpcCall("handsfree", (("action", "resume"),))
        assert resume.cli == "yazses handsfree resume"
    assert "Alt+R" in window_shortcuts_sentence("linux")
    # The resume-capable IPC methods are the ones the daemon registers.
    registrations = inspect.getsource(Daemon._start_ipc_server)
    for method in RESUME_CAPABLE_METHODS:
        assert f'server.register("{method}",' in registrations, method

    for rid, needs in RESUME_ROUTE_NEEDS.items():
        assert needs <= DEPENDENCIES, rid


def test_the_real_handler_resumes_from_the_post_stop_state(tmp_path, monkeypatch):
    """CLI/Settings resume really is a way out (the routes exist, not just their buttons)."""
    clock = _Clock()
    gate = _armed(clock)
    _voice_stop(tmp_path, gate, monkeypatch)
    clock.ms += 100
    for s in SOURCES:
        gate.sample(s)
    d = types.SimpleNamespace(_handsfree_safety=gate, _headpointer=None, _config=Config())
    reply = Daemon._handle_handsfree(d, Request("handsfree", {"action": "resume"}))
    assert reply["ok"] is True
    assert gate.status().state is SafetyState.ACTIVE


def test_q1_resume_routes_derived_from_the_code_are_pinned():
    """The derivation finds exactly the routes we know of -- no more, no fewer."""
    assert _cli_resume_commands() == set(CLI_RESUME_ROUTES)
    assert set(derive_resume_routes()) == set(RESUME_ROUTE_NEEDS)


def test_a_single_source_resume_does_not_lift_the_global_pause():
    """`headpointer resume` / `gesture resume` re-arm their own source and nothing else (#816).

    The named source may act; the pause stays in force for every other source and for the
    consumers that read only ``user_paused``, until `handsfree resume` lifts it.
    """
    clock = _Clock()
    gate = _armed(clock)
    gate.pause("paused by the user")
    assert gate.resume([CHORD_SOURCE]).ok
    assert gate.gate(CHORD_SOURCE).allowed
    assert not gate.gate(POINTER_SOURCE).allowed
    status = gate.status()
    assert status.user_paused is True
    assert status.state is SafetyState.PAUSED


def test_g2_no_resume_route_after_a_voice_stop_avoids_hands(tmp_path, monkeypatch):
    """G2 lockout, pinned. A deliberate design choice pending co-design question Q1, not an
    endorsement: if a spoken, tray or switch resume is added, this is meant to fail.

    Falsifiable because the routes come from :func:`derive_resume_routes`, not from a table:
    a switch or chord action that resumes arrives needing only the camera, a grammar rule
    that resumes arrives needing only the microphone, and a new CLI command or code site
    fails the derivation until it is classified. What it cannot see is listed in the comment
    above :data:`RESUME_ROUTE_NEEDS`.
    """
    # The routes do not depend on the state, but every post-stop state must be one they
    # can lift -- else the question would be moot, not answered.
    post_stop = set(_post_stop_states(tmp_path, monkeypatch).values())
    assert post_stop <= RESUMABLE_STATES, post_stop
    routes = derive_resume_routes()
    assert routes
    hands_free = sorted(rid for rid, needs in routes.items() if not (needs & HANDS))
    assert hands_free == [], hands_free


def test_g2_the_derivation_would_see_a_hands_free_resume(monkeypatch):
    """The guard has teeth: a switch action named for resuming shows up as a camera-only route."""
    monkeypatch.setattr(fg_switches, "ACTIONS", (*fg_switches.ACTIONS, "resume_handsfree"))
    routes = derive_resume_routes()
    assert routes["switch_or_chord:resume_handsfree"] == frozenset({"camera"})
    assert not (routes["switch_or_chord:resume_handsfree"] & HANDS)


def test_q1_there_is_no_spoken_resume():
    """Pinned pending Q1: the voice path can only pause, and no grammar rule resumes."""
    assert not any("resume" in name for name in dir(stopword))
    tree = ast.parse(textwrap.dedent(inspect.getsource(Daemon._try_voice_stop)))
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
               and isinstance(n.value, str)}
    assert "pause" in strings and "resume" not in strings
    assert _spoken_resume_rules() == set()
    # No face-switch or chord action can resume or re-arm.
    assert _vocabulary_resume_actions() == set()


def _tray_modules() -> list[Path]:
    trays = sorted((SRC / "tray").glob("*.py"))
    trays += sorted((SRC / "platform").glob("*/tray.py"))
    assert len(trays) >= 4, trays
    return trays


#: A menu label or IPC token that would offer hands-free pause/resume from the tray.
_HANDS_FREE_ITEM = re.compile(r"hands[- ]?free|\bresum|re-?arm", re.IGNORECASE)


def test_q1_the_tray_has_no_hands_free_item():
    """Pinned pending Q1 / Q4: the tray can neither pause nor resume hands-free input.

    Reads code, not text: every string constant outside a docstring (comments are not in the
    AST) in the shared tray model and the three platform trays -- the menu labels -- and every
    literal IPC method a tray calls. Then the real menu model, built from a status that says
    hands-free input is paused, must not mention it either.
    """
    from yazses.tray.menu import build_menu_model

    for path in _tray_modules():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = _docstring_nodes(tree)
        labels = {
            n.value for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in docstrings and _HANDS_FREE_ITEM.search(n.value)
        }
        assert labels == set(), (path.name, labels)
        methods = {
            n.args[0].value for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
            and n.func.attr == "call" and n.args and isinstance(n.args[0], ast.Constant)
        }
        assert not (methods & RESUME_CAPABLE_METHODS), (path.name, methods)

    # The model reads no hands-free key today; the status carries one anyway, so a model
    # that starts reading it and grows an item for it is caught here.
    status = {"state": "idle", "handsfree": {"state": "paused", "user_paused": True}}
    model = build_menu_model(status, [], "")
    rendered = repr(model)
    assert not _HANDS_FREE_ITEM.search(rendered), rendered


def test_q1_resume_call_sites_are_pinned():
    """Every resume site under src/yazses, whatever the receiver is called, is classified.

    Both ways round: a new ``hfs.resume(...)``, ``self._handsfree_safety.resume(...)``, a new
    ``"resume"`` action token or a new IPC caller fails as unclassified; a site that has gone
    fails as stale.
    """
    found = _resume_sites()
    unclassified = found - set(RESUME_SITES)
    assert not unclassified, _unclassified_message(unclassified)
    stale = set(RESUME_SITES) - found
    assert not stale, _stale_message(stale)
    # The ``.resume()`` calls, pinned on their own: the gate, its two single-source callers,
    # the Head-Pointer runtime's hop to its controller, and the camera switch.
    rearms = {(f, q) for f, q, kind in found if kind == _CALL}
    assert rearms == {
        ("core/daemon.py", "Daemon._handle_handsfree"),
        ("gesture/runtime.py", "GestureRuntime.command"),
        ("headpointer/runtime.py", "HeadPointerRuntime.command"),
        ("headpointer/controller.py", "HeadPointerController.resume"),
        ("perception/switch.py", "CameraSwitch._resume_one"),
    }
    for entry in RESUME_SITES.values():
        if isinstance(entry, tuple):
            assert entry and set(entry) <= set(RESUME_ROUTE_NEEDS), entry


def test_the_site_walk_sees_any_receiver_name(tmp_path):
    """Regression for the old regex, which matched only ``safety`` / ``gate`` receivers."""
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "x.py").write_text(
        "def spoken(hfs, self):\n"
        "    hfs.resume()\n"
        "    self._handsfree_safety.resume(['chords'])\n",
        encoding="utf-8",
    )
    assert _resume_sites(pkg) == {("x.py", "spoken", _CALL)}


def test_q1_auto_rearm_is_only_for_staleness_and_only_the_daemon_enables_it():
    """The one self-resume in the gate cannot undo a stop (also exercised above)."""
    callers = {
        p.relative_to(SRC).as_posix()
        for p in SRC.rglob("*.py")
        if "allow_auto_rearm(" in p.read_text(encoding="utf-8")
    }
    assert callers == {"core/daemon.py", "handsfree/safety.py"}


def _panel_inputs(state: SafetyState) -> PanelInputs:
    feats = (
        FeatureFact("headpointer", "Head-Pointer", True),
        FeatureFact("facegesture", "Face switch", True),
        FeatureFact("gaze", "Gaze", False),
    )
    status = SafetyStatus(state, "", False, state is SafetyState.PAUSED, 1, ())
    return PanelInputs(
        daemon_reachable=True,
        features=feats,
        safety_configured=True,
        facts=HandsFreeFacts(
            features_requested=("headpointer", "facegesture"),
            camera_ready=True, safety_configured=True, safety=status,
            head_wired=True, face_wired=True,
        ),
        headpointer={"ok": True, "active": True, "state": "paused", "backend": "x11"},
        stop_phrase=stopword.DEFAULT_STOP_PHRASE,
    )
