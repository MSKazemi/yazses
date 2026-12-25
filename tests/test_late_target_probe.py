"""A background answer for an earlier burst must not overwrite a newer one."""
import threading
from types import SimpleNamespace

from yazses.core.daemon import Daemon, _DaemonState


class _Detector:
    last_block_reason = None

    def __init__(self, ok, app, role, release=None):
        self._answer = (ok, app, role)
        self._release = release
        self.asked = threading.Event()

    def resolve(self):
        self.asked.set()
        if self._release is not None:
            assert self._release.wait(5)
        return self._answer[0]

    def get_app_class(self):
        return self._answer[1]

    def get_field_role(self):
        return self._answer[2]


def _daemon():
    daemon = Daemon.__new__(Daemon)
    daemon._lock = threading.RLock()
    daemon._state = _DaemonState()
    daemon._command_mode = False
    return daemon


def _values(daemon):
    state = daemon._state
    return state.target_ok, state.app_class, state.field_role


def _late_probe(daemon, detector, release):
    """Start a burst whose probe blocks; return the thread running it."""
    daemon._target_detector = detector
    before = set(threading.enumerate())
    daemon._detect_target_async()
    assert detector.asked.wait(5)
    (thread,) = [
        t for t in set(threading.enumerate()) - before if t.name == "target-detect"
    ]
    return thread


def test_a_late_answer_does_not_replace_the_newer_bursts():
    daemon, release = _daemon(), threading.Event()
    old = _late_probe(daemon, _Detector(False, "editor", "entry", release), release)

    daemon._target_detector = None
    daemon._detect_target_async()  # the next burst
    daemon._probe_target(_Detector(True, "browser", "password text"))

    release.set()
    old.join(5)
    assert _values(daemon) == (True, "browser", "password text")


def test_a_late_answer_does_not_fill_in_a_burst_still_unknown():
    daemon, release = _daemon(), threading.Event()
    old = _late_probe(daemon, _Detector(False, "editor", "entry", release), release)

    daemon._target_detector = None
    daemon._detect_target_async()

    release.set()
    old.join(5)
    assert _values(daemon) == (None, "", "")


def test_the_current_bursts_answer_is_recorded():
    daemon, release = _daemon(), threading.Event()
    thread = _late_probe(
        daemon, _Detector(True, "browser", "password text", release), release
    )
    release.set()  # only now: a probe that could finish first might never be listed
    thread.join(5)
    assert _values(daemon) == (True, "browser", "password text")


def test_a_probe_overtaken_by_a_new_burst_still_reports_its_own_answer():
    daemon = _daemon()
    daemon._target_detector = None
    detector = _Detector(True, "browser", "password text")
    detector.resolve = lambda: daemon._detect_target_async() or True

    assert daemon._probe_target(detector) == (True, None, "password text")
    assert _values(daemon) == (None, "", "")


def test_field_aware_uses_the_role_it_is_given():
    daemon = _daemon()
    daemon._notify_spoken = lambda *_a, **_k: None
    daemon._config = SimpleNamespace()
    assert daemon._fieldaware_shape("hunter two", {}, "password text") is None


def test_one_post_pass_ending_leaves_the_other_reported():
    daemon = _daemon()
    daemon._meetings_in_post_pass = 2
    daemon._meeting_finalizing = True
    daemon._end_meeting_post_pass()
    assert daemon._meeting_finalizing is True
    daemon._end_meeting_post_pass()
    assert daemon._meeting_finalizing is False
