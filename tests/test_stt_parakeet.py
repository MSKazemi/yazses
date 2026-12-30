"""ParakeetEngine (stt/parakeet.py) against a fake onnx_asr module.

The real onnx-asr package is never required in CI: a stub module is injected
into sys.modules, mirroring the API the engine codes against
(``load_model(name, quantization=...)`` → adapter with
``recognize(waveform, sample_rate=...)`` → str).
"""
from __future__ import annotations

import logging
import sys
import types

import numpy as np
import pytest

from yazses.config import SttConfig

_CPU = ["CPUExecutionProvider"]
_GPU_BUILD = ["CUDAExecutionProvider", "AzureExecutionProvider", "CPUExecutionProvider"]


def _install_fake_onnxruntime(monkeypatch, available):
    fake = types.ModuleType("onnxruntime")
    fake.get_available_providers = lambda: list(available)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake)


class _FakeAdapter:
    def __init__(self, text: str = " hello world ") -> None:
        self.text = text
        self.calls: list[dict] = []

    def recognize(self, waveform, sample_rate=16000):
        self.calls.append({"waveform": waveform, "sample_rate": sample_rate})
        return self.text


def _install_fake_onnx_asr(monkeypatch, adapter: _FakeAdapter, *, int8_fails=False):
    loads: list[tuple[str, dict]] = []
    fake = types.ModuleType("onnx_asr")

    def load_model(name, **kwargs):
        loads.append((name, kwargs))
        if int8_fails and kwargs.get("quantization"):
            raise ValueError("no int8 files for this model")
        return adapter

    fake.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake)
    return loads


def _engine(monkeypatch, adapter=None, config=None, **fake_kw):
    from yazses.stt.parakeet import ParakeetEngine

    adapter = adapter or _FakeAdapter()
    loads = _install_fake_onnx_asr(monkeypatch, adapter, **fake_kw)
    eng = ParakeetEngine(config or SttConfig(engine="parakeet"))
    return eng, adapter, loads


def test_transcribe_returns_text(monkeypatch):
    eng, adapter, loads = _engine(monkeypatch)
    text = eng.transcribe(np.zeros(16000, dtype=np.float32), 16000)
    assert text == "hello world"
    # 16 kHz native rate: audio passes through unresampled.
    assert adapter.calls[0]["waveform"].size == 16000


def test_default_model_and_int8_quantization(monkeypatch):
    from yazses.stt.parakeet import DEFAULT_MODEL

    _eng, _adapter, loads = _engine(monkeypatch)
    # SttConfig.model defaults to a Whisper name (base.en) — never handed to onnx-asr.
    assert loads == [(DEFAULT_MODEL, {"quantization": "int8", "providers": _CPU})]


@pytest.mark.parametrize("device", ["cpu", "CPU", "", "gpu-typo"])
def test_a_gpu_build_of_onnxruntime_stays_on_the_cpu_unless_asked(monkeypatch, device):
    _install_fake_onnxruntime(monkeypatch, _GPU_BUILD)
    cfg = SttConfig(engine="parakeet", device=device)
    _eng, _adapter, loads = _engine(monkeypatch, config=cfg, int8_fails=True)
    assert [kwargs["providers"] for _name, kwargs in loads] == [_CPU, _CPU]


@pytest.mark.parametrize("device", ["cuda", "auto", " CUDA "])
def test_a_configured_gpu_is_offered_to_onnx_asr(monkeypatch, device):
    _install_fake_onnxruntime(monkeypatch, _GPU_BUILD)
    cfg = SttConfig(engine="parakeet", device=device)
    _eng, _adapter, loads = _engine(monkeypatch, config=cfg)
    assert loads[0][1]["providers"] == ["CUDAExecutionProvider", "CPUExecutionProvider"]


def test_cuda_without_a_gpu_provider_says_so(monkeypatch, caplog):
    _install_fake_onnxruntime(monkeypatch, ["AzureExecutionProvider", *_CPU])
    cfg = SttConfig(engine="parakeet", device="cuda")
    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        _eng, _adapter, loads = _engine(monkeypatch, config=cfg)
    assert loads[0][1]["providers"] == _CPU
    assert "no GPU provider" in caplog.text


def test_parakeet_model_name_in_config_is_honoured(monkeypatch):
    cfg = SttConfig(engine="parakeet", model="nemo-parakeet-tdt-0.6b-v3")
    _eng, _adapter, loads = _engine(monkeypatch, config=cfg)
    assert loads[0][0] == "nemo-parakeet-tdt-0.6b-v3"


def test_quantization_failure_falls_back_to_default_precision(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        _eng, _adapter, loads = _engine(monkeypatch, int8_fails=True)
    # First attempt with int8, then a plain load — the engine still comes up.
    assert loads[0][1] == {"quantization": "int8", "providers": _CPU}
    assert loads[1][1] == {"providers": _CPU}


def test_an_uncached_model_is_not_accused_of_lacking_int8_weights(monkeypatch, caplog):
    """The cache probe must not produce a warning about the checkpoint's contents.

    `_load` runs the whole precision decision twice when the model is not yet on disk —
    once against the local cache, once online (see `system/hfcache.py`). On that first
    pass the int8 attempt fails because the hub is blocked, and the earlier code warned
    "int8 weights unavailable" about a checkpoint that then loaded in int8 perfectly
    well. A log line that is false on every first run is worse than no log line.
    """
    adapter = _FakeAdapter()
    loads: list[tuple[str, dict]] = []
    fake = types.ModuleType("onnx_asr")
    offline_attempts = []

    def load_model(name, **kwargs):
        import os

        loads.append((name, kwargs))
        if os.environ.get("HF_HUB_OFFLINE") == "1":
            # Nothing cached yet: every request is refused while offline.
            offline_attempts.append(kwargs)
            raise OSError("offline mode is enabled")
        return adapter

    fake.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    # The hub's import-time copy of HF_HUB_OFFLINE: a shell that exported it makes
    # `offline_requested()` true and the cache-first pass is (correctly) skipped.
    constants = sys.modules.get("huggingface_hub.constants")
    if constants is not None:
        monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False, raising=False)

    from yazses.stt.parakeet import ParakeetEngine

    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        ParakeetEngine(SttConfig(engine="parakeet"))

    assert offline_attempts, "the cache was never tried first"
    assert loads[-1][1] == {"quantization": "int8", "providers": _CPU}, (
        "the online retry must still get the preferred precision"
    )
    assert not [r for r in caplog.records if "int8 weights unavailable" in r.message], (
        "the cache probe's failure was reported as a missing quantized checkpoint"
    )


def _install_revision_aware_onnx_asr(monkeypatch, *, cached):
    """A fake onnx-asr 0.13 over a fake Hub cache.

    *cached* holds the revisions on disk (``None`` is the default branch). Loading any
    other one fails while offline and "downloads" it otherwise.
    """
    from yazses.system.hfcache import offline_requested

    loads: list[str | None] = []
    downloads: list[str | None] = []
    fake = types.ModuleType("onnx_asr")

    def load_model(name, *, quantization=None, revision=None, providers=None):
        loads.append(revision)
        if revision not in cached:
            if offline_requested():
                raise OSError("not in the local cache")
            downloads.append(revision)
            cached.add(revision)
        return _FakeAdapter()

    fake.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake)
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)
    constants = sys.modules.get("huggingface_hub.constants")
    if constants is not None:
        monkeypatch.setattr(constants, "HF_HUB_OFFLINE", False, raising=False)
    return loads, downloads


def test_first_download_is_pinned_to_a_full_commit_sha(monkeypatch):
    from yazses.stt.parakeet import DEFAULT_MODEL, PINNED_REVISIONS, ParakeetEngine

    pin = PINNED_REVISIONS[DEFAULT_MODEL]
    assert len(pin) == 40 and set(pin) <= set("0123456789abcdef")
    _loads, downloads = _install_revision_aware_onnx_asr(monkeypatch, cached=set())
    ParakeetEngine(SttConfig(engine="parakeet"))
    assert downloads == [pin]


@pytest.mark.parametrize("user_offline", [False, True])
def test_a_model_cached_before_the_pin_is_not_downloaded_again(monkeypatch, user_offline):
    from yazses.stt.parakeet import ParakeetEngine

    loads, downloads = _install_revision_aware_onnx_asr(monkeypatch, cached={None})
    if user_offline:
        monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    ParakeetEngine(SttConfig(engine="parakeet"))
    assert downloads == []
    assert loads[-1] is None


def test_a_cached_pinned_revision_wins_over_the_default_branch(monkeypatch):
    from yazses.stt.parakeet import DEFAULT_MODEL, PINNED_REVISIONS, ParakeetEngine

    pin = PINNED_REVISIONS[DEFAULT_MODEL]
    loads, downloads = _install_revision_aware_onnx_asr(monkeypatch, cached={None, pin})
    ParakeetEngine(SttConfig(engine="parakeet"))
    assert loads == [pin] and downloads == []


@pytest.mark.parametrize(
    "model", ["nemo-parakeet-tdt-0.6b-v2", "istupakov/parakeet-tdt-0.6b-v2-onnx"]
)
def test_a_former_pin_loads_without_a_download_after_the_pin_moves(monkeypatch, model):
    from yazses.stt.parakeet import ParakeetEngine
    from yazses.system import model_pins

    former = "c" * 40
    monkeypatch.setattr(
        model_pins, "FORMER_REVISIONS", {"istupakov/parakeet-tdt-0.6b-v2-onnx": (former,)}
    )
    loads, downloads = _install_revision_aware_onnx_asr(monkeypatch, cached={former})
    ParakeetEngine(SttConfig(engine="parakeet", model=model))
    assert loads[-1] == former and downloads == []


def test_another_checkpoint_is_not_given_a_revision(monkeypatch):
    from yazses.stt.parakeet import ParakeetEngine

    loads, _downloads = _install_revision_aware_onnx_asr(monkeypatch, cached=set())
    ParakeetEngine(SttConfig(engine="parakeet", model="nemo-parakeet-rnnt-0.6b"))
    assert set(loads) == {None}


def test_v3_is_pinned_under_both_of_its_names():
    from yazses.stt.parakeet import PINNED_REVISIONS

    pin = PINNED_REVISIONS["nemo-parakeet-tdt-0.6b-v3"]
    assert pin == PINNED_REVISIONS["istupakov/parakeet-tdt-0.6b-v3-onnx"]
    assert len(pin) == 40 and set(pin) <= set("0123456789abcdef")


def test_an_old_onnx_asr_still_loads_and_says_it_cannot_pin(monkeypatch, caplog):
    fake = types.ModuleType("onnx_asr")
    loads: list[str] = []

    def load_model(name, path=None, *, quantization=None, providers=None):  # 0.12
        loads.append(name)
        return _FakeAdapter()

    fake.load_model = load_model
    monkeypatch.setitem(sys.modules, "onnx_asr", fake)
    from yazses.stt.parakeet import ParakeetEngine

    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        ParakeetEngine(SttConfig(engine="parakeet"))
    assert loads
    assert any("cannot pin" in r.message for r in caplog.records)


def test_empty_audio_short_circuits(monkeypatch):
    eng, adapter, _loads = _engine(monkeypatch)
    assert eng.transcribe(np.array([], dtype=np.float32)) == ""
    assert adapter.calls == []


def test_translate_task_is_ignored_with_a_single_log(monkeypatch, caplog):
    eng, _adapter, _loads = _engine(monkeypatch)
    audio = np.zeros(16000, dtype=np.float32)
    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        assert eng.transcribe(audio, 16000, task="translate") == "hello world"
        assert eng.transcribe(audio, 16000, task="translate") == "hello world"
    warnings = [r for r in caplog.records if "translate" in r.message]
    assert len(warnings) == 1  # warned once, not per burst


def test_non_english_language_warns_that_parakeet_cannot_honour_it(monkeypatch, caplog):
    """Parakeet TDT v2 is English-only; `[stt] language = "de"` must not look applied."""
    cfg = SttConfig(model="nemo-parakeet-tdt-0.6b-v2", language="de")
    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        _engine(monkeypatch, config=cfg)
    assert "English-only" in caplog.text
    assert "faster-whisper" in caplog.text


def test_english_language_does_not_warn(monkeypatch, caplog):
    cfg = SttConfig(model="nemo-parakeet-tdt-0.6b-v2", language="en")
    with caplog.at_level(logging.WARNING, logger="yazses.stt.parakeet"):
        _engine(monkeypatch, config=cfg)
    assert "English-only" not in caplog.text


def test_initial_prompt_is_accepted_and_ignored(monkeypatch):
    eng, adapter, _loads = _engine(monkeypatch)
    audio = np.zeros(16000, dtype=np.float32)
    assert eng.transcribe(audio, 16000, initial_prompt="YazSes jargon") == "hello world"
    assert adapter.calls  # decode happened; no prompt kwarg exists to forward


def test_non_16k_audio_is_resampled(monkeypatch):
    eng, adapter, _loads = _engine(monkeypatch)
    eng.transcribe(np.zeros(8000, dtype=np.float32), sample_rate=8000)  # 1 s @ 8 kHz
    sent = adapter.calls[0]["waveform"]
    assert sent.size == 16000  # linearly upsampled to 1 s @ 16 kHz
    assert sent.dtype == np.float32


def test_transcribe_words_returns_text_and_empty_words(monkeypatch):
    """(text, []) is the documented 'no word timestamps' degradation — daemon
    callers guard with `if prosody_words` and skip prosody/confidence."""
    eng, _adapter, _loads = _engine(monkeypatch)
    text, words = eng.transcribe_words(np.zeros(16000, dtype=np.float32), 16000)
    assert text == "hello world"
    assert words == []


def test_decode_window_batch_decodes(monkeypatch):
    eng, _adapter, _loads = _engine(monkeypatch)
    assert eng.decode_window(np.zeros(16000, dtype=np.float32)) == "hello world"


def test_satisfies_the_stt_engine_protocol(monkeypatch):
    from yazses.stt.base import SttEngine

    eng, _adapter, _loads = _engine(monkeypatch)
    assert isinstance(eng, SttEngine)


def test_recognize_tolerates_adapters_without_sample_rate_kw(monkeypatch):
    class _OldAdapter:
        def __init__(self):
            self.calls = 0

        def recognize(self, waveform):  # no sample_rate kw (older onnx-asr)
            self.calls += 1
            return "ok"

    adapter = _OldAdapter()
    _install_fake_onnx_asr(monkeypatch, adapter)
    from yazses.stt.parakeet import ParakeetEngine

    eng = ParakeetEngine(SttConfig(engine="parakeet"))
    assert eng.transcribe(np.zeros(1600, dtype=np.float32)) == "ok"
    assert adapter.calls == 1


@pytest.mark.parametrize(
    "result,expected",
    [
        (None, ""),
        ("  text  ", "text"),
        (["a", " b "], "a b"),
        (types.SimpleNamespace(text=" rich "), "rich"),
    ],
)
def test_extract_text_is_liberal_about_result_shapes(result, expected):
    from yazses.stt.parakeet import ParakeetEngine

    assert ParakeetEngine._extract_text(result) == expected
