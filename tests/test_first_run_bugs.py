"""First-run defects in `yazses setup` and `yazses enroll`."""
from __future__ import annotations

from unittest.mock import MagicMock

import numpy as np
import pytest

from yazses.accessibility.enroll import run_wizard
from yazses.system import setup


@pytest.mark.parametrize("has_daemon, expected", [(True, True), (False, False)])
def test_one_unknown_package_does_not_block_the_rest(has_daemon, expected):
    installed: list[str] = []

    def runner(argv, **_kwargs):
        names = argv[4:]
        if argv[:3] == ["sudo", "apt-get", "install"]:
            if "ydotoold" in names:
                return MagicMock(returncode=100)
            installed.extend(names)
        return MagicMock(returncode=0)

    plan = setup.SetupPlan(apt_packages=["libportaudio2", "ydotool", "ydotoold"])
    ok = setup.apply_plan(
        plan, runner=runner, echo=lambda *_: None, has_apt=lambda: True,
        which=lambda _name: "/usr/bin/ydotoold" if has_daemon else None,
    )

    assert installed == ["libportaudio2", "ydotool"]
    assert ok is expected


@pytest.mark.parametrize("clip", [
    np.zeros(48000, dtype=np.float32),  # silent microphone
    # spoke at once, then stopped: the "room" window is the loudest part
    np.concatenate([np.full(8000, 0.05), np.full(40000, 0.01)]).astype(np.float32),
])
def test_enroll_writes_nothing_that_would_discard_the_speech(tmp_path, monkeypatch, clip):
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr("time.sleep", lambda _: None)
    config = tmp_path / "config.toml"
    recorder = MagicMock()
    recorder.stop.return_value = clip

    result = run_wizard(
        config_path=config, recorder_factory=lambda: recorder, output_fn=lambda _: None
    )

    assert result == {}
    assert not config.exists()


def test_enroll_records_from_the_pinned_microphone(tmp_path, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: "")
    monkeypatch.setattr("time.sleep", lambda _: None)
    config = tmp_path / "config.toml"
    config.write_text('[audio]\ndevice = "Desk Mic"\n', encoding="utf-8")
    recorder = MagicMock()
    recorder.return_value.stop.return_value = np.zeros(0, dtype=np.float32)
    monkeypatch.setattr("yazses.audio.recorder.AudioRecorder", recorder)

    run_wizard(config_path=config, output_fn=lambda _: None)

    assert recorder.call_args.kwargs["device"] == "Desk Mic"
