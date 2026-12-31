"""`handsfree pause` reaches a face switch and gaze with the global stop off (#1017).

With `[handsfree_safety]` off and nothing else running, `yazses handsfree pause` used to refuse
with "nothing hands-free is running" while a face switch or gaze ran, and so did every route
through it: the Settings Pause button, the spoken stop phrase. A face switch's `pause_pointer`
stayed unwired. The maintainer's decision on #1017: the pause stops them through the camera
switch, as `camera off` does but on their own account, and `pause_pointer` is wired.

Pinned here, with the real handler, the real camera switch, a real face-switch backend and a
real gaze targeter (only the camera, the landmarker and the desktop are stand-ins):

* pause and resume reach the face switch and gaze, and the reply names them;
* an open face-switch hold ends at the pause, and no frame acts until the resume;
* `camera off` and `handsfree pause` are independent both ways round;
* with the gate on nothing changes: the gate is paused and the cameras are not touched;
* the panel and the daemon agree that `pause_pointer` is wired, and on what it pauses.
"""
from __future__ import annotations

import threading
import types
from dataclasses import replace

from yazses.config import Config, FacegestureConfig
from yazses.core.daemon import Daemon
from yazses.facegesture.backend import FaceGestureBackend
from yazses.gaze.targeter import GazeTargeter
from yazses.handsfree.observability import HandsFreeFacts, as_payload, facts_from_payload
from yazses.handsfree.panel import (
    FeatureFact,
    Overall,
    PanelInputs,
    build_panel,
    pause_pointer_scope,
    wired_switch_actions,
)
from yazses.handsfree.safety import HandsFreeSafety, SafetyState
from yazses.ipc.protocol import Request
from yazses.perception import FaceSignal
from yazses.perception.switch import CameraConsumer, CameraSwitch

# ============================================================================ stand-ins


class _Lease:
    """A shared-camera lease that never delivers: frames are fed by hand."""

    def start(self):
        pass

    def stop(self):
        pass

    def latest(self):
        return None


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Sample:
    point = (0.0, 0.0)
    confidence = 0.9


class _GazeBackend:
    """Counts samples; has its own camera, like the mediapipe backend."""

    def __init__(self) -> None:
        self.samples = 0
        self.paused = 0
        self.resumed = 0
        self.camera_index = 0
        self.camera_held = True
        self.camera_failure = ""

    def estimate_sample(self):
        self.samples += 1
        return _Sample()

    def pause_camera(self):
        self.paused += 1
        self.camera_held = False

    def resume_camera(self):
        self.resumed += 1
        self.camera_held = True


class _Calibration:
    def predict(self, _yaw, _pitch):
        return (10.0, 10.0)


class _Desktop:
    def focused_window(self):
        return "focused"

    def list_windows(self):
        return []

    def activate(self, _window):
        raise AssertionError("nothing may be focused here")


def _face_backend(clock):
    events: list[str] = []
    backend = FaceGestureBackend(
        replace(FacegestureConfig(enabled=True), fps=10),
        lambda _n: events.append("start"),
        lambda: events.append("end"),
        perception=_Lease(),
        clock=clock,
    )
    return backend, events


def _feed(backend, clock, jaw, frames=5):
    for _ in range(frames):
        clock.now += 0.1
        backend._feed_face(FaceSignal(clock.now, 0.9, {"jawOpen": jaw}), clock.now)


def _daemon(*, gate=None):
    """The daemon state the handler and the camera registration see: a real face switch on
    the shared-camera path and a real gaze targeter with its own camera, on a real switch."""
    clock = _Clock()
    face, events = _face_backend(clock)
    gaze_backend = _GazeBackend()
    targeter = GazeTargeter(gaze_backend, _Calibration(), _Desktop())
    d = types.SimpleNamespace(
        _config=Config(), _handsfree_safety=gate, _headpointer=None, _vocaljoystick=None,
        _mouthswitch=None, _morsevox=None, _biosignal=None, _perception=None,
        _saved_camera=None, _gaze_camera_start_note="",
        _extra_activations=[face], _gaze_targeter=targeter, _camera_switch=CameraSwitch(),
    )
    d._describe_cameras = lambda *_a: None
    d._start_cover_watch = lambda *_a: None
    Daemon._register_camera_consumers(d)
    return d, face, events, clock, targeter, gaze_backend


def _call(d, action, method="handsfree"):
    handler = Daemon._handle_handsfree if method == "handsfree" else Daemon._handle_camera
    return handler(d, Request(method, {"action": action}))


# ====================================================================== the camera switch


class _Owner:
    def __init__(self, name, index=0):
        self.name = name
        self.index = index
        self.calls: list[str] = []

    def consumer(self):
        return CameraConsumer(
            name=self.name, pause=lambda: self.calls.append("pause"),
            resume=lambda: self.calls.append("resume"), camera_index=lambda: self.index,
        )


def test_withhold_and_restore_drive_only_the_named_owners():
    switch = CameraSwitch()
    face, gaze, other = _Owner("facegesture"), _Owner("gaze"), _Owner("shared camera")
    for owner in (face, gaze, other):
        switch.register(owner.consumer())
    assert switch.withhold(["facegesture", "gaze", "absent"]) == ("facegesture", "gaze")
    assert switch.withheld == ("facegesture", "gaze")
    assert face.calls == gaze.calls == ["pause"] and other.calls == []
    assert switch.is_on, "a hands-free pause is not `camera off`"
    assert switch.restore(["facegesture", "gaze"]) == ("facegesture", "gaze")
    assert face.calls == gaze.calls == ["pause", "resume"] and other.calls == []
    assert switch.withheld == ()
    assert switch.restore(["facegesture"]) == (), "nothing withheld, nothing to restore"


def test_camera_on_does_not_undo_a_withhold():
    switch = CameraSwitch()
    face = _Owner("facegesture")
    switch.register(face.consumer())
    switch.withhold(["facegesture"])
    switch.set(False)
    switch.set(True)
    assert face.calls == ["pause", "pause"], "ON must not reopen a withheld owner"
    switch.set(True)  # the "retry" form of on
    assert face.calls == ["pause", "pause"]
    switch.use_camera(1, "other")
    assert "resume" not in face.calls


def test_restore_does_not_undo_camera_off_or_a_cover():
    switch = CameraSwitch()
    face = _Owner("facegesture")
    switch.register(face.consumer())
    switch.set(False)
    switch.withhold(["facegesture"])
    assert switch.restore(["facegesture"]) == ("facegesture",)
    assert "resume" not in face.calls, "the user's `camera off` stands"
    switch.set(True)
    assert face.calls[-1] == "resume", "and `camera on` reopens it as before"

    switch.withhold(["facegesture"])
    assert switch.cover(0) is True
    switch.restore(["facegesture"])
    assert face.calls[-1] == "pause", "a covered camera is not reopened by a resume"
    assert switch.uncover(0) is True
    assert face.calls[-1] == "resume", "the uncover reopens it, as it would have anyway"


def test_an_uncover_and_an_idle_probe_leave_a_withheld_owner_released():
    switch = CameraSwitch()
    face = _Owner("facegesture")
    consumer = face.consumer()
    switch.register(consumer)
    assert switch.cover(0) is True
    switch.withhold(["facegesture"])
    assert switch.uncover(0) is True
    assert face.calls == ["pause", "pause"], "an uncover must not reopen a withheld owner"
    assert switch.prepare_probe(consumer) is False
    switch.restore(["facegesture"])
    assert face.calls[-1] == "resume"
    assert switch.prepare_probe(consumer) is True


def _covered_then_replugged():
    """A withheld face switch on index 1, a covered camera on index 0, then the two swap."""
    listed = {0: "covered cam", 1: "other cam"}
    switch = CameraSwitch()
    switch.set_identity(listed.get)
    gaze, face = _Owner("gaze", 0), _Owner("facegesture", 1)
    switch.register(gaze.consumer())
    switch.register(face.consumer())
    assert switch.cover(0) is True
    switch.withhold(["facegesture"])
    listed.update({0: "other cam", 1: "covered cam"})
    return switch, listed, face


def test_restore_does_not_open_an_index_the_covered_camera_may_have_moved_to():
    switch, _listed, face = _covered_then_replugged()
    assert switch.restore(["facegesture"]) == ("facegesture",)
    assert face.calls == ["pause"]
    assert switch.parked == ("facegesture",)
    assert any("index 1" in note for note in switch.status().notes)
    switch.set(True)
    assert face.calls == ["pause", "resume"], "`camera on` looks again"
    assert switch.parked == ()


def test_the_uncover_reopens_an_owner_the_restore_left_closed():
    switch, listed, face = _covered_then_replugged()
    switch.restore(["facegesture"])
    listed.update({0: "covered cam", 1: "other cam"})
    assert switch.uncover(0) is True
    assert face.calls == ["pause", "resume"]
    assert switch.parked == ()


def test_an_owner_registered_while_withheld_is_paused_at_once():
    switch = CameraSwitch()
    first = _Owner("facegesture")
    switch.register(first.consumer())
    switch.withhold(["facegesture"])
    second = _Owner("facegesture")
    switch.register(second.consumer())
    assert second.calls == ["pause"]


# ============================================================================ the handler


def test_pause_with_the_gate_off_stops_the_face_switch_and_gaze_and_names_them():
    d, face, _events, _clock, targeter, gaze_backend = _daemon()
    reply = _call(d, "pause")
    assert reply == {"ok": True, "scope": ["Face switch", "Gaze"]}
    assert face._paused.is_set()
    assert gaze_backend.paused == 1 and not gaze_backend.camera_held
    before = gaze_backend.samples
    assert targeter.retarget().used_gaze is False
    assert gaze_backend.samples == before, "a paused gaze takes no sample"


def test_resume_reopens_them_and_names_them():
    d, face, events, clock, targeter, gaze_backend = _daemon()
    _call(d, "pause")
    reply = _call(d, "resume")
    assert reply == {"ok": True, "scope": ["Face switch", "Gaze"]}
    assert not face._paused.is_set()
    assert gaze_backend.resumed == 1
    before = gaze_backend.samples
    targeter.retarget()
    assert gaze_backend.samples == before + 1
    _feed(face, clock, 0.9)
    assert events == ["start"], "the face switch acts again"


def test_an_open_face_switch_hold_ends_at_the_pause_and_nothing_acts_until_resume():
    d, face, events, clock, _t, _g = _daemon()
    _feed(face, clock, 0.9)
    assert events == ["start"], "a hold is open: the microphone would be recording"
    _call(d, "pause")
    assert events == ["start", "end"], "the pause ends the hold at once"
    _feed(face, clock, 0.9, frames=30)
    assert events == ["start", "end"], "a paused face switch reads nothing"
    _call(d, "resume")
    _feed(face, clock, 0.0, frames=3)
    _feed(face, clock, 0.9)
    assert events == ["start", "end", "start"]


def test_a_second_pause_is_harmless_and_still_names_the_scope():
    d, *_ = _daemon()
    _call(d, "pause")
    assert _call(d, "pause") == {"ok": True, "scope": ["Face switch", "Gaze"]}


def test_handsfree_resume_does_not_reopen_a_camera_the_user_switched_off():
    d, face, _e, _c, _t, gaze_backend = _daemon()
    assert _call(d, "off", "camera")["state"] == "off"
    _call(d, "pause")
    reply = _call(d, "resume")
    assert reply["ok"] is True
    assert all("the camera is off" in s for s in reply["scope"]), reply
    assert face._paused.is_set() and gaze_backend.resumed == 0, "`camera off` stands"
    assert _call(d, "on", "camera")["state"] == "on"
    assert not face._paused.is_set() and gaze_backend.resumed == 1


def test_camera_on_does_not_undo_a_handsfree_pause_and_status_says_why():
    d, face, _e, _c, _t, gaze_backend = _daemon()
    _call(d, "pause")
    status = _call(d, "on", "camera")
    assert face._paused.is_set() and gaze_backend.resumed == 0
    notes = " ".join(status.get("notes", []))
    assert "Paused by `yazses handsfree pause`: Face switch, Gaze" in notes
    _call(d, "off", "camera")
    _call(d, "on", "camera")
    assert face._paused.is_set(), "off and on again still leaves the pause in place"
    _call(d, "resume")
    assert not face._paused.is_set() and gaze_backend.resumed == 1
    assert "handsfree pause" not in " ".join(_call(d, "status", "camera").get("notes", []))


def test_with_the_gate_on_the_cameras_are_not_touched():
    gate = HandsFreeSafety(("facegesture",))
    gate.sample("facegesture")
    assert gate.resume().ok
    d, face, _e, _c, _t, gaze_backend = _daemon(gate=gate)
    assert _call(d, "pause") == {"ok": True, "scope": ["all hands-free input"]}
    assert gate.status().state is SafetyState.PAUSED
    assert not face._paused.is_set() and gaze_backend.paused == 0
    assert d._camera_switch.withheld == ()


def test_with_no_camera_input_the_refusal_is_unchanged():
    d = types.SimpleNamespace(
        _config=Config(), _handsfree_safety=None, _headpointer=None, _vocaljoystick=None,
        _mouthswitch=None, _morsevox=None, _biosignal=None, _camera_switch=CameraSwitch(),
    )
    reply = _call(d, "pause")
    assert reply["ok"] is False and "nothing hands-free is running" in reply["reason"]


# ======================================================================= pause_pointer


def _built_switch(*, gate=None, pointer=None):
    cfg = replace(
        Config(),
        facegesture=replace(
            FacegestureConfig(), enabled=True,
            switches=[{"gesture": "smile", "intent": "pause_pointer"}],
        ),
    )
    from yazses.platform import get_platform

    daemon = Daemon(config=cfg, platform=get_platform())
    daemon._handsfree_safety = gate
    daemon._headpointer = pointer
    return daemon, daemon._build_face_gesture_source(cfg)[0]


def test_pause_pointer_with_the_gate_off_and_no_pointer_runs_handsfree_pause(monkeypatch):
    daemon, source = _built_switch()
    assert "pause_pointer" not in source._mapper.unwired()
    seen: list[tuple[dict, threading.Thread]] = []
    done = threading.Event()

    def handler(request):
        seen.append((dict(request.params), threading.current_thread()))
        done.set()
        return {"ok": True, "scope": ["Face switch"]}

    monkeypatch.setattr(daemon, "_handle_handsfree", handler)
    source._mapper._handlers["pause_pointer"].press()  # as the camera thread presses it
    assert done.wait(5.0)
    assert [params for params, _t in seen] == [{"action": "pause"}]
    assert seen[0][1] is not threading.current_thread(), "never on the camera thread itself"


def test_the_panel_and_the_daemon_agree_on_what_pause_pointer_pauses():
    """Drift guard: in every configuration the daemon wires it, and pressing it pauses what
    `pause_pointer_scope` (which the panel's mapping note shows) says it pauses."""
    assert "pause_pointer" in wired_switch_actions()

    gate = HandsFreeSafety(("facegesture",))
    gate.sample("facegesture")
    assert gate.resume().ok
    _d, gated = _built_switch(gate=gate)
    gated._mapper._handlers["pause_pointer"].press()
    assert gate.status().state is SafetyState.PAUSED
    assert pause_pointer_scope(True) == "every hands-free input"

    class _Pointer:
        active = True

        def __init__(self):
            self.commands: list[str] = []

        def command(self, action, params=None):
            self.commands.append(action)
            return {"ok": True}

    pointer = _Pointer()
    _d, with_pointer = _built_switch(pointer=pointer)
    with_pointer._mapper._handlers["pause_pointer"].press()
    assert pointer.commands == ["pause"]
    assert pause_pointer_scope(False, pointer_running=True) == "the Head-Pointer only"

    daemon, alone = _built_switch()
    assert alone._mapper._handlers["pause_pointer"].press == daemon._switch_pause_all
    scope = pause_pointer_scope(False, pointer_running=False)
    assert "face switch" in scope and "gaze" in scope


# ============================================================================ the panel


def _panel_inputs(**facts) -> PanelInputs:
    return PanelInputs(
        daemon_reachable=True,
        features=(FeatureFact("facegesture", "Face switch", True),),
        safety_configured=False,
        facts=HandsFreeFacts(features_requested=("facegesture",), **facts),
    )


def test_the_status_payload_carries_what_the_pause_holds():
    facts = HandsFreeFacts(features_requested=("facegesture",), paused_inputs=("Face switch",))
    payload = as_payload(facts)
    assert payload is not None and payload["paused_inputs"] == ["Face switch"]
    assert facts_from_payload(payload).paused_inputs == ("Face switch",)


def test_the_panel_offers_pause_for_a_face_switch_running_alone_without_the_gate():
    model = build_panel(_panel_inputs(face_built=True))
    assert model.banner.state is Overall.UNGATED
    pause = model.action("pause")
    assert pause is not None and pause.enabled
    assert "face switch" in pause.help and "gaze" in pause.help


def test_the_panel_shows_the_pause_and_offers_resume():
    model = build_panel(_panel_inputs(face_built=True, paused_inputs=("Face switch", "Gaze")))
    assert model.banner.state is Overall.PAUSED
    assert "Face switch, Gaze" in model.banner.headline
    resume = model.action("resume")
    assert resume is not None and resume.enabled
    assert model.primary is resume


def test_the_daemon_status_reports_the_held_inputs():
    from yazses.core.daemon import _handsfree_paused_inputs

    d, *_ = _daemon()
    assert _handsfree_paused_inputs(d._camera_switch) == ()
    _call(d, "pause")
    assert _handsfree_paused_inputs(d._camera_switch) == ("Face switch", "Gaze")
    _call(d, "resume")
    assert _handsfree_paused_inputs(d._camera_switch) == ()


_HP_LIVE = {"ok": True, "active": True}
_HP_PAUSED = {"ok": True, "active": True, "paused": True, "state": "paused"}


def test_a_running_pointer_beside_a_paused_face_switch_keeps_pause_enabled():
    """`handsfree pause` (gate off), then `yazses headpointer resume`: the pointer runs again,
    so Pause must still be offered, and Resume too, for the face switch still held."""
    inputs = replace(
        _panel_inputs(face_built=True, paused_inputs=("Face switch",)), headpointer=_HP_LIVE
    )
    model = build_panel(inputs)
    assert model.banner.state is Overall.UNGATED
    pause, resume = model.action("pause"), model.action("resume")
    assert pause is not None and pause.enabled
    assert resume is not None and resume.enabled
    assert "Face switch" in model.banner.detail


def test_a_paused_pointer_beside_a_running_face_switch_keeps_pause_enabled():
    """A face `pause_pointer` with the Head-Pointer running pauses the pointer only: the face
    switch still runs, so the banner must not say everything is paused."""
    inputs = replace(_panel_inputs(face_built=True), headpointer=_HP_PAUSED)
    model = build_panel(inputs)
    assert model.banner.state is Overall.UNGATED
    pause, resume = model.action("pause"), model.action("resume")
    assert pause is not None and pause.enabled
    assert resume is not None and resume.enabled


def test_everything_paused_without_the_gate_is_paused():
    inputs = replace(
        _panel_inputs(face_built=True, paused_inputs=("Face switch",)), headpointer=_HP_PAUSED
    )
    model = build_panel(inputs)
    assert model.banner.state is Overall.PAUSED
    assert "Head-Pointer" in model.banner.headline and "Face switch" in model.banner.headline
    pause, resume = model.action("pause"), model.action("resume")
    # Still offered: the microphone inputs are not in the panel's facts (#1036).
    assert pause is not None and pause.enabled
    assert resume is not None and resume.enabled


def test_pause_stays_enabled_while_paused_with_the_gate_off_because_mic_inputs_are_unseen():
    """#1036: the panel has no facts about the microphone inputs, so with the gate off a
    "Paused" banner cannot prove none of them runs (a per-input resume may have started one).
    A stop is never disabled on incomplete facts; at worst Pause is a no-op."""
    for inputs in (
        replace(_panel_inputs(), headpointer=_HP_PAUSED),
        _panel_inputs(face_built=True, paused_inputs=("Face switch",)),
    ):
        model = build_panel(inputs)
        assert model.banner.state is Overall.PAUSED
        pause = model.action("pause")
        assert pause is not None and pause.enabled and not pause.why_disabled



def test_pause_stays_enabled_with_the_gate_off_when_no_camera_control_is_running():
    """#1036: "no camera control runs" says nothing about the microphone inputs, so the
    NOT_RUNNING and OFF states must not disable Pause or claim it has nothing to act on."""
    not_running = build_panel(_panel_inputs())
    off = build_panel(PanelInputs(daemon_reachable=True))
    assert not_running.banner.state is Overall.NOT_RUNNING
    assert off.banner.state is Overall.OFF
    for model in (not_running, off):
        pause = model.action("pause")
        assert pause is not None and pause.enabled
    assert "nothing to act on" not in not_running.banner.detail


def test_pause_is_disabled_when_the_daemon_cannot_be_reached():
    pause = build_panel(PanelInputs(daemon_reachable=False)).action("pause")
    assert pause is not None and not pause.enabled
    assert pause.why_disabled == "YazSes is not running."


def test_a_disabled_resume_with_the_gate_off_says_how_to_resume_the_microphone_inputs():
    """#1036 offers Pause in these states, and Pause stops the unseen microphone inputs. Resume
    stays disabled (it would start inputs this page cannot see), so it must not claim nothing
    is running: it names the command that undoes the pause."""
    for model in (build_panel(_panel_inputs()), build_panel(PanelInputs(daemon_reachable=True))):
        resume = model.action("resume")
        assert resume is not None and not resume.enabled
        assert "`yazses handsfree resume`" in resume.why_disabled
        assert "Nothing hands-free is running" not in resume.why_disabled
