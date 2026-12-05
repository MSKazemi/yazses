"""A cover belongs to a camera, not to an index (#924).

A replug while a camera is covered renumbers cameras. The covered-camera probe, the
hardware signal and the face switch's idle probe went by index, so each could look at a
different camera and resume a camera feature on it.

The daemon, the camera switch, the cover watch and the face switch's ``run()`` loop are
real; the device listing, the probe, the signal, the clocks and ``cv2`` are fakes. No
camera is touched.
"""
from __future__ import annotations

import dataclasses
import logging

import pytest

from tests.test_camera_binding_reestablished import (
    A_PATH,
    KEY_A,
    _camera,
    cam_a,
    cam_b,
    rig,  # noqa: F401 - the daemon fixture
)
from tests.test_facegesture_camera_lease import _rig
from yazses.facegesture import backend as backend_module
from yazses.perception.cover import (
    PROBE_BLANK,
    PROBE_CLEAR,
    PROBE_MAX_DELAY_S,
    PROBE_UNCLEAR,
    PROBE_UNKNOWN,
    UNREADABLE_AFTER,
)
from yazses.perception.coverwatch import CoverWatch
from yazses.perception.devices import CameraDevice
from yazses.perception.switch import CameraConsumer, CameraSwitch

DARK_SHAPE = (48, 64, 3)


def twin(index: int) -> CameraDevice:
    """One of two identical cameras with no by-id path."""
    return CameraDevice(index, "USB Camera", (f"/dev/video{index}",))


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Owner:
    """A camera owner on one index that holds the device until paused."""

    def __init__(self, switch, index=0, name="shared camera"):
        self.index, self.held, self.resumed = index, True, 0
        self.consumer = CameraConsumer(
            name, self._pause, self._resume,
            holders=lambda: (name,) if self.held else (),
            set_index=self._point,
            camera_index=lambda: self.index,
        )
        switch.register(self.consumer)

    def _pause(self):
        self.held = False

    def _resume(self):
        self.held = True
        self.resumed += 1

    def _point(self, index):
        self.index = index


class _Cover:
    """The daemon's own wiring of the cover watch, ticked by hand over fakes."""

    def __init__(
        self, monkeypatch, rig, devices, *, activations=(), signal=None,  # noqa: F811
        verdict=PROBE_CLEAR, **build,
    ):
        build.setdefault("stored", "0")
        self.probes: list[int] = []
        self.verdict = verdict
        self.during_probe = lambda: None

        def probe(index, cancelled):
            self.probes.append(index)
            self.during_probe()
            return self.verdict

        monkeypatch.setattr("yazses.perception.camera.probe_camera_cover", probe)
        monkeypatch.setattr(CoverWatch, "start", lambda self: None)
        self.daemon, self.listing = rig.build(devices, activations=activations, **build)
        factory = None
        if signal is not None:
            factory = lambda: type("Signal", (), {"covered": staticmethod(signal)})()  # noqa: E731
        self.daemon._platform = dataclasses.replace(
            self.daemon._platform, camera_cover_factory=factory
        )
        self.daemon._config.camera.cover_detection = True
        self.switch = self.daemon._camera_switch
        self.daemon._start_cover_watch(self.switch, None, [])
        self.watch = self.daemon._cover_watch
        self.clock = self.watch._clock = _Clock()

    def later(self, ticks=1):
        for _ in range(ticks):
            self.clock.now += PROBE_MAX_DELAY_S
            self.watch.tick()

    def notes(self) -> str:
        return " ".join(_camera(self.daemon, "status").get("notes", []))


def _covered(monkeypatch, rig, devices, **kwargs):  # noqa: F811
    cover = _Cover(monkeypatch, rig, devices, **kwargs)
    owner = _Owner(cover.switch)
    assert cover.switch.cover(0)
    assert not owner.held
    cover.watch.tick()  # schedules the first probe
    return cover, owner


# --------------------------------------------------------------------------- another camera


@pytest.mark.parametrize("now", [
    [cam_b(0), cam_a(2)],   # swapped
    [cam_b(0)],             # the covered one unplugged, another at its index
])
def test_another_camera_at_the_covered_index_is_neither_probed_nor_resumed(
    monkeypatch, rig, now, caplog  # noqa: F811
):
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)])
    cover.listing[:] = now
    with caplog.at_level(logging.WARNING):
        cover.later(ticks=UNREADABLE_AFTER + 2)
    assert cover.probes == [], "the probe opened another camera"
    assert not owner.held and owner.resumed == 0
    reply = _camera(cover.daemon, "status")
    assert reply["covered"] == [0] and reply["unreadable"] == [0]
    assert "camera index 0" in cover.notes().lower() and "yazses camera on" in cover.notes()
    said = [r for r in caplog.records if "no longer holds" in r.getMessage()]
    assert len(said) == 1, "every probe repeated the warning"
    assert "SERIAL" not in str(reply) + caplog.text


def test_an_unplugged_covered_camera_is_not_opened_and_resumes_when_it_is_back(
    monkeypatch, rig  # noqa: F811
):
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)])
    cover.listing[:] = [cam_b(2)]
    cover.later(ticks=UNREADABLE_AFTER)
    assert cover.probes == [] and cover.switch.unreadable == (0,)
    cover.listing[:] = [cam_a(0), cam_b(2)]  # back where it was
    cover.later()
    assert cover.probes == [0] and owner.held and cover.switch.covered == ()
    assert cover.notes() == ""


@pytest.mark.parametrize("verdict", [PROBE_CLEAR, PROBE_BLANK])
def test_a_replug_during_the_probe_discards_its_verdict(monkeypatch, rig, verdict):  # noqa: F811
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)], verdict=verdict)
    cover.during_probe = lambda: cover.listing.__setitem__(slice(None), [cam_b(0), cam_a(2)])
    cover.later()
    assert cover.probes == [0]
    assert not owner.held and cover.switch.covered == (0,)


@pytest.mark.parametrize("reading", [False, True])
def test_another_cameras_hardware_signal_says_nothing(monkeypatch, rig, reading):  # noqa: F811
    says = [True]
    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], signal=lambda _index: says[0])
    owner = _Owner(cover.switch)
    cover.watch.tick()  # the shutter reports closed
    assert not owner.held and cover.switch.covered == (0,)
    cover.listing[:] = [cam_b(0), cam_a(2)]
    says[0] = reading
    cover.later(ticks=UNREADABLE_AFTER)
    assert not owner.held and cover.probes == []
    assert cover.switch.unreadable == (0,), "another camera's signal counted as an answer"


@pytest.mark.parametrize("now", [
    [cam_b(0), cam_a(2)],   # swapped
    [cam_b(2)],             # nothing listed at the covered index
])
def test_the_signal_of_a_covered_index_holding_another_camera_is_not_read(
    monkeypatch, rig, now  # noqa: F811
):
    asked: list[int] = []
    says = [True]

    def signal(index):  # the Linux reader opens /dev/video<index> to answer
        asked.append(index)
        return says[0]

    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], signal=signal)
    owner = _Owner(cover.switch)
    cover.watch.tick()
    assert asked == [0] and not owner.held
    cover.listing[:] = now
    asked.clear()
    cover.later(ticks=UNREADABLE_AFTER + 2)
    assert asked == [], "reading the signal opens whatever is at the index now"
    assert cover.probes == [] and not owner.held
    cover.listing[:] = [cam_a(0), cam_b(2)]  # back where it was
    says[0] = False
    cover.watch.tick()
    assert asked == [0] and owner.held and cover.switch.covered == ()


def test_a_signal_reading_the_camera_was_swapped_under_is_dropped(monkeypatch, rig):  # noqa: F811
    swap = [False]

    def signal(_index):
        if swap[0]:
            cover.listing[:] = [cam_b(0), cam_a(2)]
        return True

    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], signal=signal)
    _Owner(cover.switch)
    cover.watch.tick()
    assert cover.switch.set_unreadable(0, True)
    swap[0] = True
    cover.watch.tick()
    assert cover.switch.unreadable == (0,), "another camera's answer counted"


def test_the_signal_of_the_same_camera_still_uncovers_at_once(monkeypatch, rig):  # noqa: F811
    says = [True]
    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], signal=lambda _index: says[0])
    owner = _Owner(cover.switch)
    cover.watch.tick()
    says[0] = False
    cover.watch.tick()
    assert owner.held and cover.switch.covered == () and cover.probes == []


@pytest.mark.parametrize("verdict", [PROBE_CLEAR, PROBE_UNCLEAR, PROBE_UNKNOWN])
def test_a_sparse_check_overtaken_by_a_replug_gives_nothing_back(
    monkeypatch, rig, verdict  # noqa: F811
):
    np = pytest.importorskip("numpy")
    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], verdict=verdict)
    owner = _Owner(cover.switch)
    cover.during_probe = lambda: cover.listing.__setitem__(slice(None), [cam_b(0)])
    for _ in range(6):
        cover.watch.observe_sparse(0, np.zeros(DARK_SHAPE, dtype=np.uint8))
        cover.clock.now += 2.0
    cover.watch.tick()
    assert cover.probes == [0]
    assert not owner.held and cover.switch.covered == (0,)
    assert "camera index 0" in cover.notes().lower()


@pytest.mark.parametrize("answer", ["other", None])  # a replug, one failed listing
@pytest.mark.parametrize("verdict", [PROBE_CLEAR, PROBE_UNCLEAR, PROBE_UNKNOWN])
def test_a_sparse_check_refused_at_the_uncover_is_kept_covered_and_probed_again(
    verdict, answer
):
    np = pytest.importorskip("numpy")
    # Lookups after the probe: its own last one agrees, the one inside `uncover` does not.
    queued: list[str | None] = []
    probes: list[int] = []

    def who(_index):
        return queued.pop(0) if queued else "covered one"

    def probe(index, _cancelled):
        probes.append(index)
        if len(probes) == 1:
            queued.extend(["covered one", answer])
            return verdict
        return PROBE_CLEAR

    switch, clock = CameraSwitch(), _Clock()
    switch.set_identity(who)
    owner = _Owner(switch)
    watch = CoverWatch(switch, probe=probe, clock=clock)
    for _ in range(6):
        watch.observe_sparse(0, np.zeros(DARK_SHAPE, dtype=np.uint8))
        clock.now += 2.0
    watch.tick()
    assert probes == [0] and queued == [], "the refusal was not at the uncover"
    assert not owner.held
    assert switch.covered == (0,), "released, not covered: nothing would look again"
    clock.now += PROBE_MAX_DELAY_S
    watch.tick()
    assert probes == [0, 0]
    assert owner.held and switch.released == ()


def test_the_covered_camera_moved_elsewhere_is_not_followed_until_camera_on(
    monkeypatch, rig  # noqa: F811
):
    cover = _Cover(monkeypatch, rig, [cam_a(0), cam_b(2)], stored=KEY_A, saved=A_PATH)
    assert cover.switch.cover(0)
    cover.watch.tick()
    cover.listing[:] = [cam_b(0), cam_a(2)]
    cover.later(ticks=UNREADABLE_AFTER)
    assert cover.probes == []
    assert _camera(cover.daemon, "status")["indexes"] == [0]
    reply = _camera(cover.daemon, "on")  # the user's own word is the way out
    assert reply["covered"] == [] and reply["indexes"] == [2]
    assert "cover was detected" not in cover.notes()


@pytest.mark.parametrize("command", [["on"], ["off", "on"]])
def test_a_user_command_forgets_who_was_covered(monkeypatch, rig, command):  # noqa: F811
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)])
    cover.listing[:] = [cam_b(0)]
    cover.later()
    for action in command:
        _camera(cover.daemon, action)
    assert owner.held and "cover was detected" not in cover.notes()
    assert cover.switch.cover(0)  # covering the camera now there starts afresh
    cover.watch.tick()
    cover.later()
    assert cover.probes == [0] and owner.held


def test_a_lookup_that_fails_after_a_known_camera_keeps_it_released(monkeypatch, rig):  # noqa: F811
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)])
    working = cover.daemon._camera_listing_fn

    def broken():
        raise OSError("sysfs went away")

    cover.daemon._camera_listing_fn = broken
    cover.later(ticks=2)
    assert cover.probes == [] and not owner.held
    cover.daemon._camera_listing_fn = working
    cover.later()
    assert cover.probes == [0] and owner.held


# --------------------------------------------------------------------------- unchanged, unknown


def test_an_unchanged_camera_is_probed_and_resumes(monkeypatch, rig):  # noqa: F811
    cover, owner = _covered(monkeypatch, rig, [cam_a(0), cam_b(2)])
    cover.listing[:] = [cam_a(0), cam_b(5)]  # something else moved
    cover.later()
    assert cover.probes == [0] and owner.held and cover.switch.covered == ()
    assert cover.notes() == ""


@pytest.mark.parametrize("case", ["no listing", "not listed", "lookup raises"])
def test_where_the_camera_cannot_be_told_the_index_decides_as_before(
    monkeypatch, rig, case  # noqa: F811
):
    devices = [cam_b(2)] if case == "not listed" else [cam_a(0), cam_b(2)]
    cover = _Cover(monkeypatch, rig, devices, no_listing=case == "no listing")
    owner = _Owner(cover.switch)
    if case == "lookup raises":
        def broken():
            raise OSError("no")

        cover.daemon._camera_listing_fn = broken
    assert cover.switch.cover(0)
    if case != "no listing":
        cover.daemon._camera_listing_fn = lambda: [cam_b(0)]
    cover.watch.tick()
    cover.later()
    assert cover.probes == [0] and owner.held and cover.switch.covered == ()
    assert "cover was detected" not in cover.notes()


def test_identical_cameras_that_swap_places_cannot_be_told_apart(monkeypatch, rig):  # noqa: F811
    cover, owner = _covered(monkeypatch, rig, [twin(0), twin(2)])
    cover.listing[:] = [twin(0), twin(2)]  # physically swapped: the listing is the same
    cover.later()
    assert cover.probes == [0] and owner.held


@pytest.mark.parametrize(("before", "after"), [
    ([twin(0), twin(2)], [twin(0)]),  # one of two left: which one cannot be said
    ([twin(0)], [twin(0), twin(2)]),
])
def test_a_changed_number_of_identical_cameras_keeps_it_released(
    monkeypatch, rig, before, after  # noqa: F811
):
    cover, owner = _covered(monkeypatch, rig, before)
    cover.listing[:] = after
    cover.later()
    assert cover.probes == [] and not owner.held


def test_a_switch_with_no_identity_lookup_behaves_as_before():
    switch = CameraSwitch()
    owner = _Owner(switch)
    assert switch.cover(0) and switch.same_camera(0)
    assert switch.uncover(0) and owner.held


def test_uncover_itself_refuses_another_camera():
    switch, who = CameraSwitch(), {0: "a"}
    switch.set_identity(who.get)
    owner = _Owner(switch)
    assert switch.cover(0)
    who[0] = "b"
    assert not switch.uncover(0, switch.generation)
    assert not owner.held and switch.released == (0,)
    who[0] = "a"
    assert switch.uncover(0) and owner.held and switch.status().notes == ()


# --------------------------------------------------------------------------- idle probes


def _idle_probes(monkeypatch, rig, during_first_wait, *, count=3, **build):  # noqa: F811
    """The face switch with ``release_when_idle`` under the daemon, over a simulated clock."""
    monkeypatch.setattr(backend_module, "_RESUME_WAIT_S", 0.0)  # resumed on its own thread
    sim, face = _rig(monkeypatch)
    build.setdefault("devices", [cam_a(0), cam_b(2)])
    devices = build.pop("devices")
    cover = _Cover(monkeypatch, rig, devices, activations=(face,), **build)
    waits: list[float | None] = []

    def hook(s, name, timeout):
        if name != "wake":
            return
        waits.append(timeout)
        if len(waits) == 1:
            during_first_wait(cover)
        if len(waits) > count or (timeout is None and not face._wake.is_set()):
            face.stop()

    sim.hook = hook
    return sim, face, cover


def test_an_idle_released_switch_stays_released_when_its_covered_index_changed(
    monkeypatch, rig  # noqa: F811
):
    def covered_then_replugged(cover):
        assert cover.switch.cover(0)  # another feature, or the shutter's signal, saw it
        cover.watch.tick()
        cover.listing[:] = [cam_b(0), cam_a(2)]
        cover.later(ticks=UNREADABLE_AFTER)

    sim, face, cover = _idle_probes(monkeypatch, rig, covered_then_replugged)
    face.run()
    assert cover.probes == []
    assert [c.index for c in sim.caps] == [0], "the face switch resumed on another camera"


def test_an_idle_released_switch_resumes_when_the_same_camera_is_uncovered(
    monkeypatch, rig  # noqa: F811
):
    def covered_then_uncovered(cover):
        assert cover.switch.cover(0)
        cover.watch.tick()
        cover.later()

    sim, face, cover = _idle_probes(monkeypatch, rig, covered_then_uncovered, count=2)
    face.run()
    assert cover.probes == [0]
    assert len(sim.caps) >= 2 and {c.index for c in sim.caps} == {0}


def _beside_a_cover(replug):
    def during_first_wait(cover):
        _Owner(cover.switch, index=1, name="other")
        assert cover.switch.cover(1)
        replug(cover.listing)

    return during_first_wait


def cam_c(index: int) -> CameraDevice:
    return CameraDevice(index, "Camera C", ("/dev/v4l/by-id/usb-C-video-index0",))


@pytest.mark.parametrize("build", [{"stored": KEY_A, "saved": A_PATH}, {"stored": "0"}])
def test_an_idle_probe_beside_a_cover_never_opens_a_camera_that_changed(
    monkeypatch, rig, build  # noqa: F811
):
    def replug(listing):
        listing[:] = [cam_b(0), cam_c(1), cam_a(2)]

    sim, face, cover = _idle_probes(
        monkeypatch, rig, _beside_a_cover(replug),
        devices=[cam_a(0), cam_c(1), cam_b(2)], **build,
    )
    face.run()
    assert [c.index for c in sim.caps] == [0], "an idle probe opened another camera"
    assert "camera index 0" in cover.notes().lower()


@pytest.mark.parametrize("no_listing", [False, True])
def test_an_idle_probe_beside_a_cover_goes_on_when_nothing_is_known_to_have_changed(
    monkeypatch, rig, no_listing  # noqa: F811
):
    def replug(listing):
        if no_listing:
            listing[:] = [cam_b(0)]  # a change nobody can see

    sim, face, cover = _idle_probes(
        monkeypatch, rig, _beside_a_cover(replug), no_listing=no_listing,
        devices=[cam_a(0), cam_c(1)],
    )
    face.run()
    assert [c.index for c in sim.caps] == [0] * 4
    assert "cover was detected" not in cover.notes()


def test_idle_probes_follow_again_once_no_camera_is_covered(monkeypatch, rig):  # noqa: F811
    def replug(listing):
        listing[:] = [cam_b(0), cam_c(1), cam_a(2)]

    during = _beside_a_cover(replug)

    def covered_then_uncovered(cover):
        during(cover)
        assert cover.switch.uncover(1)

    sim, face, _cover = _idle_probes(
        monkeypatch, rig, covered_then_uncovered, count=1,
        devices=[cam_a(0), cam_c(1), cam_b(2)], stored=KEY_A, saved=A_PATH,
    )
    face.run()
    assert [c.index for c in sim.caps] == [0, 2]
