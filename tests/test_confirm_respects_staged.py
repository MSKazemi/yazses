"""A confirmed held dictation is delivered the way dictation is delivered."""

import pytest

from tests.test_target_guard_daemon import _daemon


def _setup(mocker, *, staged=False, suggest=False):
    d = _daemon(mocker)
    d._config.staged.enabled = staged
    d._config.suggestmode.enabled = suggest
    d._state.target_ok = True
    d._input_block_probe = None
    d._notify_cmdsafety = mocker.MagicMock()
    d._notify_staged = mocker.MagicMock()
    injector = mocker.MagicMock()
    mocker.patch.object(d, "_active_injector", return_value=injector)
    return d, injector


def test_a_confirmed_dictation_is_staged_not_typed(mocker):
    d, injector = _setup(mocker, staged=True)
    d._cmdsafety_dictated = "rm -rf build"
    d._switch_release_held("rm -rf build")
    injector.inject.assert_not_called()
    assert d._staged.text == "rm -rf build"


def test_a_confirmed_dictation_is_not_lost_to_a_full_buffer(mocker):
    d, injector = _setup(mocker, staged=True)
    d._config.staged.max_chunks = 1
    d._staged.stage("first")
    d._cmdsafety_dictated = "rm -rf build"
    d._switch_release_held("rm -rf build")
    injector.inject.assert_not_called()
    assert "rm -rf build" in d._staged.text


def test_a_confirmed_dictation_is_typed_as_a_suggestion(mocker):
    d, injector = _setup(mocker, suggest=True)
    d._cmdsafety_dictated = "rm -rf build"
    d._switch_release_held("rm -rf build")
    injector.inject.assert_called_once_with("{++rm -rf build++}")


@pytest.mark.parametrize("dictated", [None, "something else"])
def test_text_held_from_the_command_key_still_types_directly(mocker, dictated):
    d, injector = _setup(mocker, staged=True, suggest=True)
    d._cmdsafety_dictated = dictated
    d._switch_release_held("rm -rf build")
    injector.inject.assert_called_once_with("rm -rf build")
    assert d._staged.is_empty
