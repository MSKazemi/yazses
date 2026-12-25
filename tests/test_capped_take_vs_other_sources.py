"""A take kept by ``max_record_seconds`` is still the open hold for every other source.

The cap closes the microphone under a keyboard hold and keeps the clip for that key's
release (#1020). The state reads IDLE meanwhile, so the hold-owner check let a switch or
the other key start a recording, which discarded the whole kept take while its key was
still down, and then ignored that key's release as foreign.
"""
from __future__ import annotations

import pytest

from tests.test_recorder_cap_ends_hold import (  # noqa: F401 - fixtures
    _capped_key_hold,
    _cleanup,
    _daemon,
    _speak,
    sd,
)
from yazses.core import daemon as daemon_module
from yazses.platform.base import TrayState


@pytest.mark.parametrize("press, release", [
    (lambda d: d._on_switch_hold_start(0), lambda d: d._on_switch_hold_end()),
    (lambda d: d._on_command_hold_start(0), lambda d: d._on_command_hold_end()),
])
def test_another_source_does_not_discard_the_kept_take(sd, press, release):  # noqa: F811
    d = _daemon(sd)
    _capped_key_hold(d)

    press(d)  # the dictation key has not come up
    assert d._state.state is not TrayState.RECORDING
    release(d)
    assert d._engine.calls == 0

    d._on_hold_end()  # the key comes up
    assert d._engine.calls == 1
    assert len(d._injector.injected) == 1


def test_the_other_source_records_again_once_the_take_is_typed(sd):  # noqa: F811
    d = _daemon(sd)
    _capped_key_hold(d)
    d._on_hold_end()

    d._on_switch_hold_start(0)
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    d._on_switch_hold_end()
    assert d._engine.calls == 2


def test_a_lost_key_up_does_not_lock_a_switch_out_for_good(sd):  # noqa: F811
    d = _daemon(sd)
    _capped_key_hold(d)
    d._capped_at -= daemon_module._CAPPED_KEY_UP_WAIT_S  # the key-up never came

    d._on_switch_hold_start(0)
    assert d._state.state is TrayState.RECORDING
    _speak(d, 0.5)
    d._on_switch_hold_end()
    assert d._engine.calls == 1  # the switch's take only; the lost one is discarded
    assert d._capped_clip is False


def test_no_side_take_opens_while_the_key_up_is_still_awaited(sd):  # noqa: F811
    d = _daemon(sd)
    _capped_key_hold(d)
    d._capped_at -= daemon_module._CAPPED_KEY_UP_WAIT_S - 5

    assert d._start_side_recording() is None
    d._on_hold_end()
    assert d._engine.calls == 1  # the kept take survived


def test_a_lost_key_up_does_not_lock_a_side_take_out(sd, caplog):  # noqa: F811
    d = _daemon(sd)
    toasts = []
    d._notify_mic = lambda title, body, **kw: toasts.append(body)
    _capped_key_hold(d)
    d._capped_at -= daemon_module._CAPPED_KEY_UP_WAIT_S  # the key-up never came

    token = d._start_side_recording()
    assert token is not None
    assert d._capped_clip is False
    assert "discarded" in caplog.text
    assert len(toasts) == 1
    _speak(d, 0.5)

    d._on_hold_end()  # a very late key-up must not take the side take's audio
    assert d._engine.calls == 0
    audio = d._stop_side_recording(token)
    assert audio is not None and len(audio) == 8000  # 0.5 s, none of the lost take
