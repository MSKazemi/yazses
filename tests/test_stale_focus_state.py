"""State from a window the user has left must not decide the next burst."""
from types import SimpleNamespace

import pytest

from yazses.inject.target import AtspiFocusTracker
from yazses.system import context_read

_EDITABLE = object()


class _Accessible:
    def __init__(self, role, app="editor", editable=False):
        self._role = role
        self._editable = editable
        self._app = SimpleNamespace(getName=lambda: app)

    def getRoleName(self):
        return self._role

    def getState(self):
        return SimpleNamespace(contains=lambda _state: self._editable)

    def getApplication(self):
        return self._app


def _event(source, gained=1, kind="object:state-changed:focused"):
    return SimpleNamespace(source=source, detail1=gained, type=kind)


def _tracker_on(source):
    tracker = AtspiFocusTracker()
    tracker.on_focus_event(_event(source), _EDITABLE)
    return tracker


def _assert_unknown(tracker):
    assert tracker.has_text_target() is None
    assert tracker.get_role() == ""
    assert tracker.get_app_class() == ""


def test_gaining_focus_caches_the_field():
    tracker = _tracker_on(_Accessible("password text"))
    assert tracker.has_text_target() is True
    assert tracker.get_role() == "password text"
    assert tracker.get_app_class() == "editor"


def test_the_focused_element_losing_focus_is_forgotten():
    button = _Accessible("push button")
    tracker = _tracker_on(button)
    tracker.on_focus_event(_event(button, gained=0), _EDITABLE)
    _assert_unknown(tracker)


def test_a_late_loss_from_the_previous_element_is_ignored():
    old, new = _Accessible("push button"), _Accessible("entry")
    tracker = _tracker_on(old)
    tracker.on_focus_event(_event(new), _EDITABLE)
    tracker.on_focus_event(_event(old, gained=0), _EDITABLE)
    assert tracker.get_role() == "entry"


def test_the_legacy_focus_event_is_not_read_as_a_loss():
    entry = _Accessible("entry")
    tracker = _tracker_on(entry)
    tracker.on_focus_event(_event(entry, gained=0, kind="focus:"), _EDITABLE)
    assert tracker.get_role() == "entry"


def test_the_window_deactivating_forgets_its_field():
    field = _Accessible("password text")
    tracker = _tracker_on(field)
    window = _Accessible("frame")
    window._app = field.getApplication()
    tracker.on_window_deactivate(_event(window, kind="window:deactivate"))
    _assert_unknown(tracker)


def test_another_applications_late_deactivate_is_ignored():
    tracker = _tracker_on(_Accessible("entry"))
    tracker.on_window_deactivate(_event(_Accessible("frame", app="other")))
    assert tracker.get_role() == "entry"


def test_focus_on_an_unreadable_element_is_unknown():
    tracker = _tracker_on(_Accessible("password text"))
    tracker.on_focus_event(_event(object()), _EDITABLE)
    _assert_unknown(tracker)


def test_a_new_burst_starts_with_no_field_role_or_application(mocker):
    from tests.test_target_guard_daemon import _daemon

    daemon = _daemon(mocker)
    daemon._target_detector = None  # no probe: nothing will overwrite the old values
    daemon._state.field_role = "password text"
    daemon._state.app_class = "keepassxc"
    daemon._detect_target_async()
    assert daemon._state.field_role == ""
    assert daemon._state.app_class == ""


@pytest.mark.parametrize(
    "wayland, tool", [("wayland-0", "wl-paste"), ("", "xclip")]
)
@pytest.mark.parametrize("reader", ["selection_text", "clipboard_text"])
def test_context_reads_with_the_sessions_own_tool(monkeypatch, reader, wayland, tool):
    calls = []
    monkeypatch.setenv("WAYLAND_DISPLAY", wayland)
    monkeypatch.setattr(context_read.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(context_read, "_run", lambda cmd: calls.append(cmd[0]) or "")
    getattr(context_read, reader)()
    assert set(calls) == {tool}
