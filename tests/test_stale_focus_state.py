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
    tracker = _tracker_on(_Accessible("entry"))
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


def _window(app="editor"):
    window = _Accessible("frame", app=app)
    window.parent = _Accessible("application", app=app)
    return window


def _in(window, role):
    field = _Accessible(role)
    field._app = window.getApplication()
    field.parent = window
    return field


def _on_password():
    window = _window()
    return _tracker_on(_in(window, "password text")), window


def test_returning_to_the_window_brings_its_password_field_back():
    tracker, window = _on_password()
    tracker.on_window_deactivate(_event(window))
    _assert_unknown(tracker)
    tracker.on_window_activate(_event(window))
    assert tracker.get_role() == "password text"
    assert tracker.get_app_class() == "editor"


def test_a_password_field_survives_focus_out_and_in_with_no_new_focus_event():
    tracker, window = _on_password()
    tracker.on_focus_event(_event(tracker._source, gained=0), _EDITABLE)
    tracker.on_focus_event(_event(object()), _EDITABLE)
    assert tracker.get_role() == "password text"
    tracker.on_window_deactivate(_event(window))
    tracker.on_window_activate(_event(window))
    assert tracker.get_role() == "password text"


def test_the_password_is_not_carried_into_another_window():
    tracker, window = _on_password()
    other = _window(app="other")
    tracker.on_window_activate(_event(other))  # no deactivate was sent
    _assert_unknown(tracker)
    tracker.on_window_activate(_event(window))
    assert tracker.get_role() == "password text"


def test_a_new_focus_in_the_window_replaces_the_remembered_password():
    tracker, window = _on_password()
    tracker.on_focus_event(_event(_in(window, "entry")), _EDITABLE)
    tracker.on_window_deactivate(_event(window))
    tracker.on_window_activate(_event(window))
    _assert_unknown(tracker)


def test_a_late_deactivate_of_a_sibling_window_is_ignored():
    app_window, sibling = _window(), _window()
    sibling._app = app_window.getApplication()
    tracker = _tracker_on(_in(app_window, "password text"))
    tracker.on_window_deactivate(_event(sibling))
    assert tracker.get_role() == "password text"


def test_a_command_key_burst_still_sees_the_password_field(mocker):
    from tests.test_target_guard_daemon import _daemon

    daemon = _daemon(mocker)
    daemon._target_detector = SimpleNamespace(get_field_role=lambda: "password text")
    daemon._command_mode = True
    daemon._detect_target_async()
    assert daemon._state.field_role == "password text"


@pytest.mark.parametrize("role, typed", [("password text", False), ("entry", True)])
def test_a_switch_confirmed_held_item_is_not_typed_into_a_password_field(mocker, role, typed):
    from tests.test_target_guard_daemon import _daemon

    daemon = _daemon(mocker)
    daemon._config.fieldaware.enabled = True
    daemon._state.field_role = ""  # left by the burst that was held
    daemon._target_detector = mocker.MagicMock(**{"get_field_role.return_value": role})
    daemon._input_block_probe = None
    daemon._notify_cmdsafety = mocker.MagicMock()
    daemon._notify_spoken = mocker.MagicMock()
    mocker.patch.object(daemon, "_cmdsafety_dispatch_held", return_value=False)
    injector = mocker.MagicMock()
    mocker.patch.object(daemon, "_active_injector", return_value=injector)

    daemon._switch_release_held("rm -rf build")

    assert injector.inject.called is typed
