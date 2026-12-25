"""Choosing Custom / advanced is settled by Apply, and the old profile can be chosen again.

Skipped without PySide6; runs offscreen.
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

from yazses.config import load_config  # noqa: E402
from yazses.settingsui.app import SettingsWindow  # noqa: E402
from yazses.settingsui.controller import SettingsController  # noqa: E402
from yazses.settingsui.model import build_settings_model  # noqa: E402
from yazses.system.configedit import set_config_key  # noqa: E402
from yazses.language.service import prepare_language_change  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


def test_custom_is_settled_by_apply_and_the_profile_can_be_chosen_again(qapp, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(
        '[stt]\nengine = "faster-whisper"\nmodel = "base.en"\nlanguage = "en"\n'
        'chinese_script = ""\n',
        encoding="utf-8",
    )

    def preview(profile, *, model=None):
        return prepare_language_change(
            path, profile, model=model,
            missing_modules_fn=lambda _mods: [],
            blocked_probe=lambda _packages: None,
            cache_probe=lambda _model: True,
        )

    controller = SettingsController(
        lambda: load_config(path),
        lambda s, k, v, q: set_config_key(path, s, k, v, quote=q),
        language_previewer=preview,
    )
    win = SettingsWindow(build_settings_model(load_config(path)), controller)
    win._offer_restart = lambda *_a: None  # type: ignore[method-assign]
    win._daemon_running = lambda: False  # type: ignore[method-assign]
    started: list[str] = []
    win._start_language_worker = lambda profile, _model: started.append(profile)  # type: ignore[method-assign]

    profiles = win._profile_box
    assert profiles.currentData() == "en"
    profiles.setCurrentIndex(profiles.findData(""))
    win._on_apply()
    assert "speech" not in win._dirty_pages()

    profiles.setCurrentIndex(profiles.findData("en"))
    assert "speech" in win._dirty_pages()
    win._on_apply()
    assert started == ["en"]
