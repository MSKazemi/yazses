"""Optional-model downloads: whole-or-nothing, bounded, and thread-safe (#932). Offline."""
from __future__ import annotations

import hashlib
import os
import threading
from types import SimpleNamespace

import pytest

from yazses.recimport import download as diar
from yazses.system import hfcache
from yazses.system.partfile import STALE_AFTER_S, part_file
from yazses.tts import download as tts


def test_part_file_installs_on_success(tmp_path):
    dest = tmp_path / "m.bin"
    with part_file(dest) as part:
        part.write_bytes(b"whole")
        assert not dest.exists()
    assert dest.read_bytes() == b"whole"
    assert not list(tmp_path.glob("*.part"))


def test_part_file_keeps_the_old_file_on_failure(tmp_path):
    dest = tmp_path / "m.bin"
    dest.write_bytes(b"old")

    def fail_midway() -> None:
        with part_file(dest) as part:
            part.write_bytes(b"ha")
            raise OSError("disk full")

    with pytest.raises(OSError):
        fail_midway()
    assert dest.read_bytes() == b"old"
    assert not list(tmp_path.glob("*.part"))


def test_concurrent_downloads_get_separate_part_files(tmp_path):
    dest = tmp_path / "m.bin"
    with part_file(dest) as first, part_file(dest) as second:
        assert first != second
        first.write_bytes(b"a")
        second.write_bytes(b"b")


def test_only_stale_part_files_are_swept(tmp_path):
    dest = tmp_path / "m.bin"
    stale, live = tmp_path / "m.bin.part", tmp_path / "m.bin.1-ab.part"
    stale.write_bytes(b"x")
    live.write_bytes(b"x")
    old = stale.stat().st_mtime - STALE_AFTER_S - 60
    os.utime(stale, (old, old))
    with part_file(dest) as part:
        part.write_bytes(b"y")
    assert not stale.exists()
    assert live.exists()


def test_an_interrupted_diarization_write_leaves_no_model(tmp_path, monkeypatch):
    monkeypatch.setattr(diar, "model_dir", lambda config: tmp_path)
    monkeypatch.setattr(diar, "_fetch_seg_from_tarball", lambda url, out: out.write_bytes(b"s"))
    monkeypatch.setattr(diar, "_get", lambda url: b"embedding")
    monkeypatch.setattr(diar, "_EMB_SHA256", hashlib.sha256(b"embedding").hexdigest())

    def fail(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr("yazses.system.partfile.os.replace", fail)
    with pytest.raises(OSError, match="disk full"):
        diar.download_models(None, echo=lambda m: None)
    assert not (tmp_path / diar._EMB_MODEL).exists()


class _Resp:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b"data"


@pytest.mark.parametrize("module", [tts, diar])
def test_the_request_has_a_timeout(module, tmp_path, monkeypatch):
    seen: dict = {}

    def opener(url, timeout=None):
        seen["timeout"] = timeout
        return _Resp()

    monkeypatch.setattr(module.urllib.request, "urlopen", opener)
    if module is tts:
        tts._fetch("https://example.invalid/m", tmp_path / "m")
    else:
        diar._get("https://example.invalid/m")
    assert seen["timeout"] == module.TIMEOUT_S


def _backend(model_path="", voices_path=""):
    from yazses.tts.kokoro import KokoroTtsBackend

    backend = object.__new__(KokoroTtsBackend)
    backend._config = SimpleNamespace(model_path=model_path, voices_path=voices_path)
    return backend


def test_a_missing_configured_voice_path_downloads_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "model_paths", lambda: (tmp_path / "m", tmp_path / "v"))
    monkeypatch.setattr(tts, "download_models", lambda **kw: pytest.fail("must not download"))
    with pytest.raises(FileNotFoundError, match="nowhere"):
        _backend(model_path=str(tmp_path / "nowhere"))._resolve_models()


def test_a_supplied_model_is_not_downloaded_again(tmp_path, monkeypatch):
    own = tmp_path / "own.onnx"
    own.write_bytes(b"x")
    monkeypatch.setattr(tts, "model_paths", lambda: (tmp_path / "m", tmp_path / "v"))
    urls: list[str] = []
    monkeypatch.setattr(tts, "_fetch", lambda url, out: urls.append(url))
    _backend(model_path=str(own))._resolve_models()
    assert urls == [tts._VOICES_URL]


def test_overlapping_cache_first_windows_do_not_stick_offline(monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    inside, release = threading.Event(), threading.Event()

    def slow() -> None:
        inside.set()
        release.wait(5)

    first = threading.Thread(target=lambda: hfcache.load_cache_first(slow, what="a"))
    second = threading.Thread(target=lambda: hfcache.load_cache_first(lambda: None, what="b"))
    first.start()
    assert inside.wait(5)
    second.start()
    second.join(0.2)
    assert second.is_alive()  # waits instead of saving the first one's "1"
    release.set()
    first.join(5)
    second.join(5)
    assert "HF_HUB_OFFLINE" not in os.environ


def test_a_diarization_file_with_another_checksum_is_not_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(diar, "model_dir", lambda config: tmp_path)
    monkeypatch.setattr(diar, "_fetch_seg_from_tarball", lambda url, out: out.write_bytes(b"s"))
    monkeypatch.setattr(diar, "_get", lambda url: b"other bytes")
    with pytest.raises(RuntimeError, match="checksum"):
        diar.download_models(None, echo=lambda m: None)
    assert not (tmp_path / diar._EMB_MODEL).exists()
