"""Stop-route reachability (S1) and the resume routes left after a voice stop (S6) -- #816.

Synthetic checks S1 and S6 of
``design/research/2026-11-05-emergency-stop-and-unintended-activation-threat-model.md``
(sections 8, 9 and invariants I4 / I6 of 9a). The hands-free area is under the ADR-030 freeze,
so the model lives here, in the test, and nothing under ``src/`` changes.

**S1 -- can a stop be reached?** :data:`STOP_ROUTES` lists every way to pause hands-free input
that the code wires today, each with the set of things it needs, drawn from
:data:`DEPENDENCIES`. :func:`enabled_routes` says which routes a *loaded* config sets up, using
the real config loader (so the hands-free preset is expanded exactly as the daemon sees it) and
the real parsers for face-switch and chord bindings. Every row is anchored to the code by
:func:`test_every_stop_route_is_anchored_to_the_code`, so a route that is renamed or removed fails
here instead of drifting silently.

**S6 -- what can undo a stop?** After a voice stop the gate is in one of
:class:`~yazses.handsfree.safety.SafetyState`'s states; :data:`RESUME_ROUTES` lists what can
re-arm it from each. The S6 tests **pin a deliberate design choice pending co-design question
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


def _pausable(cfg: Config) -> bool:
    """Does `handsfree pause` have anything to stop? Mirrors `Daemon._handle_handsfree`.

    The global gate, a Head-Pointer, or one of the mic-driven inputs it closes. With none of
    them the handler replies "nothing hands-free is running" and no stop route does anything.
    ``headpointer.enabled`` stands in for "running" (an upper bound: an enabled pointer with no
    camera has nothing to pause either).
    """
    return bool(
        cfg.handsfree_safety.enabled
        or cfg.headpointer.enabled
        or cfg.vocaljoystick.enabled
        or cfg.mouthswitch.enabled
        or cfg.morsevox.enabled
    )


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
    """The face-switch actions the daemon wires; ``pause_pointer`` only if something pauses."""
    return wired_switch_actions(cfg.handsfree_safety.enabled, cfg.headpointer.enabled)


@dataclass(frozen=True)
class StopRoute:
    id: str
    needs: frozenset[str]
    enabled: Callable[[Config], bool]
    #: Where in the code this route is decided (checked by the anchor test).
    where: str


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
)


def enabled_routes(cfg: Config) -> tuple[str, ...]:
    """The stop routes this config sets up, in table order. Pure."""
    return tuple(r.id for r in STOP_ROUTES if r.enabled(cfg))


def _routes(ids: tuple[str, ...]) -> list[StopRoute]:
    return [r for r in STOP_ROUTES if r.id in ids]


def avoiding(cfg: Config, failed: frozenset[str]) -> tuple[str, ...]:
    """Enabled routes whose dependencies exclude every component in ``failed``."""
    return tuple(r.id for r in _routes(enabled_routes(cfg)) if not (r.needs & failed))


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
    ),
    "preset_stop_phrase_off": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click", "chord_pause",
    ),
    "preset_no_chords": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "voice_stop_via_hotkey", "voice_stop_via_face_switch",
    ),
    "preset_no_chords_no_stop_phrase": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
    ),
    "preset_switch_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
        "voice_stop_via_hotkey", "voice_stop_via_face_switch",
    ),
    "face_switch_only": (),
    "face_switch_with_gate": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
    ),
    "face_switch_mapped_to_pause_with_gate": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click", "face_switch_pause",
    ),
    "gaze_only": (),
    "headpointer_only": (
        "cli_handsfree_pause", "panel_pause_keyboard", "panel_pause_click",
    ),
}

#: Configs that violate I4 today. Each is a finding, recorded rather than fixed (freeze).
I4_FINDINGS: dict[str, str] = {
    "face_switch_only": (
        "#816 S1: a face switch alone ([handsfree_safety] off, no Head-Pointer) has no stop "
        "route at all -- `handsfree pause` answers 'nothing hands-free is running' and "
        "pause_pointer stays unwired -- although the switch can hold the microphone open"
    ),
    "gaze_only": (
        "#816 S1: gaze alone with the global stop off has no stop route; `handsfree pause` "
        "has nothing to pause (whether gaze routing needs one is open)"
    ),
}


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
    handler = inspect.getsource(Daemon._handle_handsfree)
    for attr in ("_handsfree_safety", "_headpointer", "_vocaljoystick", "_mouthswitch",
                 "_morsevox"):
        assert attr in handler, attr  # what _pausable mirrors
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

    # face_switch_pause: a vocabulary action that bypasses the gate, wired only if pausable.
    assert "pause_pointer" in fg_switches.ACTIONS
    assert "pause_pointer" in fg_switches.SAFE_ACTIONS
    gated = Config()
    gated.handsfree_safety.enabled = True
    assert "pause_pointer" in fg_switches_wired(gated)
    assert "pause_pointer" not in fg_switches_wired(Config())

    # chord_pause: the chord action exists and the preset binds it.
    assert "pause_pointer" in chord_engine.ACTIONS
    assert preset.CHORDS_STOP in chord_engine.parse_chords({preset.CHORDS_STOP: "pause_pointer"})[0]


def test_nothing_pausable_means_the_real_handler_refuses():
    """The ground truth behind ``_pausable`` and the two I4 findings."""
    d = types.SimpleNamespace(_handsfree_safety=None, _headpointer=None, _config=Config())
    reply = Daemon._handle_handsfree(d, Request("handsfree", {"action": "pause"}))
    assert reply["ok"] is False and "nothing hands-free is running" in str(reply["reason"])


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
    voice stop and the chord, both camera-dependent.
    """
    cfg = _load(tmp_path, "preset")
    no_hands = avoiding(cfg, HANDS)
    assert no_hands == ("voice_stop_via_face_switch", "chord_pause")
    assert all("camera" in r.needs for r in _routes(no_hands))


@pytest.mark.xfail(strict=True, reason=(
    "#816 S1: under the preset a user with no hands has no stop once the camera is lost -- the "
    "voice stop needs a burst, and the only hands-free burst opener is the face switch (camera); "
    "the note's section 8 'Camera lost -> voice stop' holds only with the dictation key"
))
def test_preset_no_hands_stop_survives_camera_loss(tmp_path):
    cfg = _load(tmp_path, "preset")
    assert avoiding(cfg, HANDS | {"camera"})


# =============================================================================== S6 model


@dataclass(frozen=True)
class ResumeRoute:
    id: str
    needs: frozenset[str]
    where: str


RESUME_ROUTES: tuple[ResumeRoute, ...] = (
    ResumeRoute("cli_handsfree_resume", frozenset({"terminal", "keyboard"}),
                "cli.py handsfree resume -> Daemon._handle_handsfree -> gate.resume()"),
    ResumeRoute("cli_headpointer_resume", frozenset({"terminal", "keyboard"}),
                "cli.py headpointer resume -> HeadPointerController.resume -> gate.resume([hp])"),
    ResumeRoute("cli_gesture_resume", frozenset({"terminal", "keyboard"}),
                "cli.py gesture resume -> GestureRuntime.command -> gate.resume([chords])"),
    ResumeRoute("panel_resume_keyboard", frozenset({"window", "keyboard"}),
                "handsfree/panel.py Resume / Recover button, Alt+R (Tab on macOS)"),
    ResumeRoute("panel_resume_click", frozenset({"window", "pointer"}),
                "handsfree/panel.py Resume / Recover button, clicked"),
)

#: Which resume routes each gate state admits, read from the code: the gate's resume() is the
#: only way out of PAUSED or FAULTED (safety.py), and the panel enables Resume in both.
ADMITS: dict[SafetyState, tuple[str, ...]] = {
    SafetyState.PAUSED: tuple(r.id for r in RESUME_ROUTES),
    SafetyState.FAULTED: tuple(r.id for r in RESUME_ROUTES),
}

#: The files that re-arm the gate (``<gate>.resume(...)``), and the ones that ask for a resume
#: over IPC. Pinned: a new resume path -- spoken, tray, switch -- must show up here.
GATE_REARM_CALLERS = {"core/daemon.py", "headpointer/controller.py", "gesture/runtime.py"}
IPC_RESUME_SENDERS = {"cli.py", "handsfree/panel.py"}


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
    assert set(states.values()) <= set(ADMITS)


def test_resume_routes_are_anchored_to_the_code():
    from yazses.cli import gesture_app, handsfree_app, headpointer_app

    for typer_app in (handsfree_app, headpointer_app, gesture_app):
        assert "resume" in {c.name for c in typer_app.registered_commands}

    # The panel offers Resume (PAUSED) / Recover (FAULTED), enabled, over the handsfree IPC.
    for state in ADMITS:
        model = build_panel(_panel_inputs(state))
        resume = model.action("resume")
        assert resume is not None and resume.enabled, state
        assert resume.ipc == IpcCall("handsfree", (("action", "resume"),))
        assert resume.cli == "yazses handsfree resume"
    assert "Alt+R" in window_shortcuts_sentence("linux")

    for route in RESUME_ROUTES:
        assert route.needs <= DEPENDENCIES, route.id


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


def test_a_single_source_resume_also_lifts_the_global_pause():
    """What `headpointer resume` / `gesture resume` rely on: one source re-armed ends the pause.

    Characterisation: the other sources stay disarmed until they are resumed themselves.
    """
    clock = _Clock()
    gate = _armed(clock)
    gate.pause("paused by the user")
    assert gate.resume([CHORD_SOURCE]).ok
    assert gate.gate(CHORD_SOURCE).allowed
    assert not gate.gate(POINTER_SOURCE).allowed
    assert gate.status().user_paused is False


def test_g2_no_resume_route_after_a_voice_stop_avoids_hands(tmp_path, monkeypatch):
    """G2 lockout, pinned. A deliberate design choice pending co-design question Q1, not an
    endorsement: if a spoken, tray or switch resume is added, this is meant to fail."""
    by_id = {r.id: r for r in RESUME_ROUTES}
    for state in set(_post_stop_states(tmp_path, monkeypatch).values()):
        admitted = [by_id[i] for i in ADMITS[state]]
        assert admitted, state
        hands_free = [r.id for r in admitted if not (r.needs & HANDS)]
        assert hands_free == [], (state, hands_free)


def test_q1_there_is_no_spoken_resume():
    """Pinned pending Q1: the voice path can only pause."""
    assert not any("resume" in name for name in dir(stopword))
    tree = ast.parse(textwrap.dedent(inspect.getsource(Daemon._try_voice_stop)))
    strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
               and isinstance(n.value, str)}
    assert "pause" in strings and "resume" not in strings
    # No face-switch or chord action can resume or re-arm.
    for vocabulary in (fg_switches.ACTIONS, chord_engine.ACTIONS):
        assert not [a for a in vocabulary if "resume" in a or "arm" in a], vocabulary


def test_q1_the_tray_has_no_hands_free_item():
    """Pinned pending Q1 / Q4: the tray can neither pause nor resume hands-free input."""
    for path in sorted((SRC / "tray").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "handsfree" not in text and '"resume"' not in text, path.name


def test_q1_resume_call_sites_are_pinned():
    """Every place that re-arms the gate, or asks for a resume over IPC, is a known hands route."""
    rearm = re.compile(r"\b(?:self\.)?_?(?:safety|gate)\.resume\(")
    ipc = re.compile(
        r'_(?:handsfree_call|gesture_call|headpointer_do)\(\s*"resume"'
        r'|\(\(\s*"action",\s*"resume"\s*\),?\)'
        r'|action\s*=\s*"resume"'
    )
    found_rearm: set[str] = set()
    found_ipc: set[str] = set()
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel == "handsfree/safety.py":
            continue  # the gate itself (and its docstring example)
        text = path.read_text(encoding="utf-8")
        if rearm.search(text):
            found_rearm.add(rel)
        if ipc.search(text):
            found_ipc.add(rel)
    assert found_rearm == GATE_REARM_CALLERS
    assert found_ipc == IPC_RESUME_SENDERS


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
