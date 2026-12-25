"""The confirm/cancel/discard notifications name what is held."""

import pytest

from tests.test_checkdigit_confirm_without_cmdsafety import _checkdigit_only
from tests.test_checkdigit_guard import BAD_CARD


@pytest.mark.parametrize("answer", ["confirm", "cancel", "something else"])
def test_a_held_number_is_not_called_a_command(mocker, answer):
    d = _checkdigit_only(mocker)
    d._checkdigit_gate(BAD_CARD, {})
    d._notify_cmdsafety.reset_mock()
    d._cmdsafety_gate(answer, {})
    (message,), _ = d._notify_cmdsafety.call_args
    assert "held text" in message
    assert "command" not in message


@pytest.mark.parametrize("answer", ["confirm", "cancel", "something else"])
def test_a_held_command_is_still_called_one(mocker, answer):
    d = _checkdigit_only(mocker)
    d._cmdsafety.hold("rm -rf build")
    d._cmdsafety_intent = mocker.MagicMock()
    d._cmdsafety_dispatch_held = mocker.MagicMock(return_value=True)
    d._cmdsafety_gate(answer, {})
    (message,), _ = d._notify_cmdsafety.call_args
    assert "command" in message
