"""One overlay at a time, and Settings judging a speech pair against the live config."""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

from yazses.config import Config
from yazses.overlay import app as overlay_app
from yazses.settingsui.app import SettingsWindow
from yazses.settingsui.controller import SettingsController
from yazses.system.single_instance import SingleInstanceLock


def test_a_second_overlay_exits_without_polling(monkeypatch, tmp_path):
    def _module(name, *attrs):
        module = ModuleType(name)
        for attr in attrs:
            setattr(module, attr, object)
        monkeypatch.setitem(sys.modules, name, module)

    _module("PySide6")
    _module("PySide6.QtCore", "QTimer")
    _module("PySide6.QtGui", "QCursor", "QGuiApplication")
    _module("PySide6.QtWidgets", "QApplication")
    _module("yazses.overlay.widget", "SonarWidget")

    clients: list = []
    platform = SimpleNamespace(
        paths=SimpleNamespace(data_dir=tmp_path, ipc_socket=tmp_path / "s"),
        ipc_client_factory=clients.append,
    )
    monkeypatch.setattr("yazses.platform.get_platform", lambda: platform)
    monkeypatch.setattr(overlay_app, "load_config", Config)

    held = SingleInstanceLock(tmp_path / "overlay.lock")
    assert held.acquire()
    try:
        overlay_app.run()
    finally:
        held.release()
    assert clients == []


class _Box:
    def __init__(self, value):
        self.value = value

    def currentText(self):
        return self.value

    def currentData(self):
        return self.value


def _apply(cfg, *, model, language):
    """Apply a window that opened on base.en / en and now shows *model* / *language*."""
    writes: list = []

    def _write(section, key, value, quote):
        writes.append((key, value))

    window = SimpleNamespace(
        _controller=SettingsController(load_config=lambda: cfg, writer=_write),
        _model_box=_Box(model),
        _model_baseline="base.en",
        _language_box=_Box(language),
        _language_baseline="en",
    )
    changed, errors = SettingsWindow._apply_speech(window)
    return writes, errors


def test_a_model_change_is_judged_against_a_language_set_elsewhere():
    cfg = Config()
    cfg.stt.language = "de"  # `yazses` in a terminal, after the window opened
    writes, errors = _apply(cfg, model="small.en", language="en")
    assert writes == []
    assert errors


def test_a_language_change_is_judged_against_a_model_set_elsewhere():
    cfg = Config()
    cfg.stt.model = "small"
    writes, errors = _apply(cfg, model="base.en", language="de")
    assert writes == [("language", "de")]
    assert errors == []
