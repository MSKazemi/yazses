"""With [cmdsafety] off, [checkdigit]'s hold still answers to "confirm"."""

from tests.test_checkdigit_guard import BAD_CARD, _daemon
from tests.test_consumed_bursts_not_typed import _Says
from tests.test_daemon_failed_injection import _daemon as _daemon_with_injector
from tests.test_daemon_failed_injection import _WorkingInjector


def _checkdigit_only(mocker):
    d = _daemon(mocker)
    d._config.cmdsafety.enabled = False
    return d


def test_confirm_releases_the_held_number(mocker):
    d = _checkdigit_only(mocker)
    assert d._checkdigit_gate(BAD_CARD, {}) is None
    event: dict = {}
    assert d._cmdsafety_gate("confirm", event) == BAD_CARD
    assert event["cmdsafety_action"] == "confirm"


def test_answering_a_hold_does_not_turn_command_safety_on(mocker):
    d = _checkdigit_only(mocker)
    d._checkdigit_gate(BAD_CARD, {})
    assert d._cmdsafety_gate("rm -rf build", {}) == "rm -rf build"
    assert d._cmdsafety.pending is None


def test_the_dictation_key_types_the_number_not_the_word(mocker, sandbox_paths):
    mocker.patch("yazses.system.notify.notify")
    injector = _WorkingInjector()
    d = _daemon_with_injector(injector)
    d._config.checkdigit.enabled = True
    for said in (BAD_CARD, "confirm"):
        d._engine = _Says(said)
        d._on_hold_end()
    assert "".join(injector.typed).strip() == BAD_CARD


def test_confirm_with_nothing_held_is_typed(mocker, sandbox_paths):
    mocker.patch("yazses.system.notify.notify")
    injector = _WorkingInjector()
    d = _daemon_with_injector(injector)
    d._config.checkdigit.enabled = True
    d._engine = _Says("confirm")
    d._on_hold_end()
    assert "".join(injector.typed).strip().lower() == "confirm"


def test_the_command_key_releases_the_held_number_too(mocker, sandbox_paths):
    mocker.patch("yazses.system.notify.notify")
    injector = _WorkingInjector()
    d = _daemon_with_injector(injector)
    d._config.checkdigit.enabled = True
    d._engine = _Says(BAD_CARD)
    d._on_hold_end()
    d._engine = _Says("confirm")
    d._command_mode = True
    d._on_hold_end()
    assert "".join(injector.typed).strip() == BAD_CARD
