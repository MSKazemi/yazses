"""The two controls of ``[injection] target_guard`` agree after Apply.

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


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


@pytest.fixture
def window(qapp, tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[injection]\ntarget_guard = "clipboard"\n', encoding="utf-8")
    controller = SettingsController(
        lambda: load_config(path),
        lambda s, k, v, q: set_config_key(path, s, k, v, quote=q),
    )
    win = SettingsWindow(build_settings_model(load_config(path)), controller)
    win._offer_restart = lambda *_a: None  # type: ignore[method-assign]
    return win, path


def test_turning_the_capability_off_moves_the_box(window):
    win, path = window
    win._checkboxes["target-guard"].setChecked(False)
    win._on_apply()
    assert win._guard_box.currentData() == "off"
    assert not win._dirty_pages()

    win._guard_box.setCurrentIndex(win._guard_box.findData("clipboard"))
    win._on_apply()
    assert load_config(path).injection.target_guard == "clipboard"
    assert win._checkboxes["target-guard"].isChecked()


def test_turning_the_box_off_unticks_the_capability(window):
    win, _path = window
    win._guard_box.setCurrentIndex(win._guard_box.findData("off"))
    win._on_apply()
    assert not win._checkboxes["target-guard"].isChecked()
    assert not win._dirty_pages()
