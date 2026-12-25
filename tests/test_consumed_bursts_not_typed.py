"""A burst that types nothing is not recorded as typed, nor read back by the edit watcher."""

from __future__ import annotations

import pytest

from tests.test_daemon_failed_injection import _daemon, _WorkingInjector


class _Says:
    def __init__(self, text: str) -> None:
        self.text = text

    def transcribe(self, *a, **k):
        return self.text


def _run(mocker, text: str, configure):
    mocker.patch("yazses.system.notify.notify")
    injector = _WorkingInjector()
    d = _daemon(injector)
    d._engine = _Says(text)
    configure(d)
    d._edit_watcher = mocker.MagicMock()
    d._corpus = mocker.MagicMock()
    d._on_hold_end()
    return d, injector, d._corpus.write.call_args.args[0]


def _revise(d):
    d._config.revise.enabled = True


def _sendto(d):
    d._config.sendto.enabled = True
    d._send_to = lambda target: {"ok": True}


def _verbatim(d):
    d._config.verbatim.enabled = True


def _cmdsafety(d):
    d._config.cmdsafety.enabled = True


def _no_target(d):
    d._recheck_input_block = lambda: None
    d._state.target_ok = False
    d._handle_no_target = lambda text: True


@pytest.mark.parametrize(
    ("text", "configure"),
    [
        ("scratch that", _revise),
        ("send to claude", _sendto),
        ("dictate verbatim", _verbatim),
        ("rm -rf build", _cmdsafety),
        ("hello world", _no_target),
    ],
)
def test_a_consumed_burst_is_not_recorded_as_typed(mocker, sandbox_paths, text, configure):
    d, injector, event = _run(mocker, text, configure)
    assert injector.typed == []
    assert event["injected"] is False
    d._edit_watcher.watch.assert_not_called()


def test_a_dispatched_command_is_still_recorded_as_delivered(mocker, sandbox_paths):
    def _commands(d):
        d._config.commands.enabled = True

    d, _, event = _run(mocker, "press enter", _commands)
    assert event["injected"] is True
    d._edit_watcher.watch.assert_not_called()
