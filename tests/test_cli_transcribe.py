"""CLI `yazses transcribe` — ADR-v2-125. No model download (engine/diarizer faked)."""
from __future__ import annotations

import json

import numpy as np
from typer.testing import CliRunner

from tests.decoder_stack import needs_faster_whisper
from yazses import cli
from yazses.config import Config
from yazses.postprocess.prosody import Word
from yazses.recimport.diarizer import DiarTurn

runner = CliRunner()
_ENV = {"COLUMNS": "220", "TERM": "dumb"}

WORDS = [
    Word("hello", 0.0, 0.4, 0.9),
    Word("there", 0.5, 0.9, 0.9),
    Word("general", 2.0, 2.6, 0.9),
]


class _FakeEngine:
    def __init__(self, *a, **k):
        pass

    def transcribe_words(self, audio, sample_rate=16000, initial_prompt=None, task=None):
        return "hello there general", list(WORDS)


class _FakeDiarizer:
    def diarize(self, audio, sample_rate=16000):
        return [DiarTurn(0.0, 1.2, "speaker_0"), DiarTurn(1.8, 3.0, "speaker_1")]


def _signal(n=16000):
    """Audio a working microphone could have produced (a noise floor above zero)."""
    rng = np.random.default_rng(0)
    return (rng.standard_normal(n) * 1e-2).astype("float32")


def _patch(monkeypatch, diarizer=None):
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: Config(), raising=False)
    monkeypatch.setattr(
        "yazses.config.load_config", lambda *_a, **_k: Config(), raising=False)
    monkeypatch.setattr(
        "yazses.stt.faster_whisper.FasterWhisperEngine", _FakeEngine, raising=True)
    # Audio with a real noise floor. This used to be `np.zeros(...)`, so every test
    # in this file transcribed pure silence into "hello there general" -- a pairing
    # that cannot occur, and one that hid the silent-input note from all of them.
    monkeypatch.setattr(
        "yazses.recimport.audio_io.load_audio",
        lambda *_a, **_k: (_signal(), 16000), raising=True)
    monkeypatch.setattr(
        "yazses.recimport.pipeline.build_diarizer",
        lambda *_a, **_k: diarizer, raising=True)


def _audio(tmp_path):
    f = tmp_path / "clip.wav"
    f.write_bytes(b"RIFF")  # exists; real decode is monkeypatched away
    return f


@needs_faster_whisper
def test_transcribe_plain_writes_sidecar_txt(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=None)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--no-diarize"], env=_ENV)
    assert r.exit_code == 0, r.output
    out = f.with_suffix(".txt")
    assert out.exists()
    assert out.read_text(encoding="utf-8").strip() == "hello there general"


@needs_faster_whisper
def test_transcribe_diarized_tags_speakers(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=_FakeDiarizer())
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--diarize"], env=_ENV)
    assert r.exit_code == 0, r.output
    text = f.with_suffix(".txt").read_text(encoding="utf-8")
    assert "Speaker 1: hello there" in text
    assert "Speaker 2: general" in text


@needs_faster_whisper
def test_transcribe_names_flag(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=_FakeDiarizer())
    f = _audio(tmp_path)
    r = runner.invoke(
        cli.app, ["transcribe", str(f), "--diarize", "--names", "Alice,Bob"], env=_ENV)
    assert r.exit_code == 0, r.output
    text = f.with_suffix(".txt").read_text(encoding="utf-8")
    assert "Alice: hello there" in text and "Bob: general" in text


@needs_faster_whisper
def test_transcribe_json_format(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=_FakeDiarizer())
    f = _audio(tmp_path)
    r = runner.invoke(
        cli.app, ["transcribe", str(f), "--diarize", "--format", "json"], env=_ENV)
    assert r.exit_code == 0, r.output
    payload = json.loads(f.with_suffix(".json").read_text(encoding="utf-8"))
    assert payload["diarized"] is True and payload["words"]


@needs_faster_whisper
def test_transcribe_custom_out_path(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=None)
    f = _audio(tmp_path)
    dest = tmp_path / "result.txt"
    r = runner.invoke(
        cli.app, ["transcribe", str(f), "--no-diarize", "--out", str(dest)], env=_ENV)
    assert r.exit_code == 0, r.output
    assert dest.exists()


@needs_faster_whisper
def test_transcribe_rejects_bad_format(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=None)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--format", "docx"], env=_ENV)
    assert r.exit_code == 1
    assert "Unknown --format" in r.output


def test_transcribe_help_lists_flags():
    r = runner.invoke(cli.app, ["transcribe", "--help"], env=_ENV)
    assert r.exit_code == 0
    for flag in ("--diarize", "--speakers", "--names", "--format", "--rename"):
        assert flag in r.output


# ---- audio with no recognisable speech --------------------------------------


class _SilentEngine:
    """Transcribes to nothing — music, silence, or a language the model cannot read."""

    def __init__(self, *a, **k):
        pass

    def transcribe_words(self, audio, sample_rate=16000, initial_prompt=None, task=None):
        return "", []


def _patch_silent(monkeypatch):
    _patch(monkeypatch, diarizer=None)
    monkeypatch.setattr(
        "yazses.stt.faster_whisper.FasterWhisperEngine", _SilentEngine, raising=True)


@needs_faster_whisper
def test_an_empty_transcript_says_so(tmp_path, monkeypatch):
    """"Wrote transcript.txt" over an empty file is a silent failure, on the surface
    where most people meet YazSes working for the first time.

    A file of music, of silence, or of speech in a language an `.en` model cannot
    read all produce nothing — and the command reported success, named the file, and
    went on to ask for a star.
    """
    _patch_silent(monkeypatch)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--no-diarize"], env=_ENV)
    assert r.exit_code == 0, r.output
    assert f.with_suffix(".txt").read_text(encoding="utf-8").strip() == ""
    assert "no speech was recognised" in r.output, (
        f"an empty transcript was reported as an ordinary success: {r.output!r}"
    )


@needs_faster_whisper
def test_the_note_names_causes_the_user_can_act_on(tmp_path, monkeypatch):
    """A warning with no cause is a warning to dismiss. The English-only model is the
    one a user can neither see nor guess from an empty file."""
    _patch_silent(monkeypatch)
    r = runner.invoke(cli.app, ["transcribe", str(_audio(tmp_path)), "--no-diarize"], env=_ENV)
    for cause in ("music", "language", ".en"):
        assert cause in r.output, f"the note never mentions {cause!r}"


@needs_faster_whisper
def test_a_normal_transcript_stays_quiet(tmp_path, monkeypatch):
    """The note must not fire on success, or it becomes noise to scroll past."""
    _patch(monkeypatch, diarizer=None)
    r = runner.invoke(cli.app, ["transcribe", str(_audio(tmp_path)), "--no-diarize"], env=_ENV)
    assert "no speech was recognised" not in r.output


@needs_faster_whisper
def test_the_check_is_on_utterances_not_the_rendered_text(tmp_path, monkeypatch):
    """VTT with no cues is still "WEBVTT", so a check on the rendered string would
    stay silent for exactly one of the five formats — the subtle half of this fix."""
    _patch_silent(monkeypatch)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--no-diarize", "-f", "vtt"], env=_ENV)
    assert r.exit_code == 0, r.output
    assert f.with_suffix(".vtt").read_text(encoding="utf-8").strip(), "the VTT header vanished"
    assert "no speech was recognised" in r.output, (
        "the empty-transcript note was skipped for VTT, whose rendered text is never empty"
    )


# ---- --min-speakers is not honoured by the shipped diarizer -----------------


@needs_faster_whisper
def test_min_speakers_warns_that_the_shipped_diarizer_ignores_it(tmp_path, monkeypatch):
    """`--help` calls it "Lower bound on the auto-detected speaker count", and on the
    default backend it does nothing at all.

    Only `recimport/pyannote_backend.py` reads `min_speakers`, and pyannote is one of
    the adapters this build does not ship. The sherpa diarizer reads `max_speakers`
    alone. Saying so before a long transcription beats the user inferring it from a
    speaker count that ignored their floor.
    """
    _patch(monkeypatch, diarizer=_FakeDiarizer())
    r = runner.invoke(
        cli.app,
        ["transcribe", str(_audio(tmp_path)), "--diarize", "--min-speakers", "3"],
        env=_ENV,
    )
    assert r.exit_code == 0, r.output
    assert "--min-speakers is ignored" in r.output
    assert "sherpa" in r.output, "the note does not say which backend is in use"
    assert "--speakers" in r.output, "a note with no alternative is a note to dismiss"


@needs_faster_whisper
def test_no_warning_when_no_lower_bound_was_asked_for(tmp_path, monkeypatch):
    """It must stay silent in the ordinary case, or it is noise on every run."""
    _patch(monkeypatch, diarizer=_FakeDiarizer())
    r = runner.invoke(
        cli.app, ["transcribe", str(_audio(tmp_path)), "--diarize"], env=_ENV)
    assert "--min-speakers" not in r.output


@needs_faster_whisper
def test_no_warning_without_diarization(tmp_path, monkeypatch):
    """Speaker bounds are meaningless without `--diarize`; warning about one there
    would be answering a question nobody asked."""
    _patch(monkeypatch, diarizer=None)
    r = runner.invoke(
        cli.app,
        ["transcribe", str(_audio(tmp_path)), "--no-diarize", "--min-speakers", "3"],
        env=_ENV,
    )
    assert "--min-speakers is ignored" not in r.output


@needs_faster_whisper
def test_words_decoded_from_silence_are_flagged_as_invented(tmp_path, monkeypatch):
    """The failure the empty-transcript note cannot see.

    Found by running the real command on two seconds of digital silence: it wrote
    "You" — a confident word with a start and an end time — named the file, and
    asked for a star. The transcript is not empty, so the existing check stays
    quiet, and no property of the output distinguishes an invented word from a
    real one.

    So the evidence has to come from the input, which is unambiguous: audio with
    no signal in it cannot contain speech. A muted microphone, a device held by
    another application, and capture pointed at the wrong input all produce
    exactly this, and all of them are ordinary.
    """
    _patch(monkeypatch, diarizer=None)
    monkeypatch.setattr(
        "yazses.recimport.audio_io.load_audio",
        lambda *_a, **_k: (np.zeros(32000, dtype="float32"), 16000), raising=True)
    r = runner.invoke(cli.app, ["transcribe", str(_audio(tmp_path)), "--no-diarize"], env=_ENV)
    assert r.exit_code == 0, r.output
    assert "carries no signal" in r.output, (
        f"words decoded from silence were reported as an ordinary transcript: {r.output!r}"
    )
    assert "muted" in r.output, "a warning with no cause is a warning to dismiss"


@needs_faster_whisper
def test_a_recording_with_a_noise_floor_is_not_flagged(tmp_path, monkeypatch):
    """It must stay silent on every real recording or it becomes noise to scroll past."""
    _patch(monkeypatch, diarizer=None)
    r = runner.invoke(cli.app, ["transcribe", str(_audio(tmp_path)), "--no-diarize"], env=_ENV)
    assert "carries no signal" not in r.output, r.output


# ---- failures a user meets before any audio is read --------------------------


def _never_built(*_a, **_k):
    raise AssertionError("the engine should not be built for this input")


def _patch_without_decoder(monkeypatch, build_engine):
    """Like `_patch`, but never imports `yazses.stt.faster_whisper`.

    `_patch` monkeypatches the decoder class, which imports ctranslate2 and so cannot
    run where the decoder stack is absent (the FreeBSD leg). The engine is built by
    `pipeline._build_engine`, so that is the seam replaced here instead, and these
    tests run on every platform.
    """
    monkeypatch.setattr(
        "yazses.config.load_config", lambda *_a, **_k: Config(), raising=True)
    monkeypatch.setattr(
        "yazses.recimport.audio_io.load_audio",
        lambda *_a, **_k: (_signal(), 16000), raising=True)
    monkeypatch.setattr(
        "yazses.recimport.pipeline.build_diarizer", lambda *_a, **_k: None, raising=True)
    monkeypatch.setattr(
        "yazses.recimport.pipeline._build_engine", build_engine, raising=True)


def test_a_missing_model_prints_the_friendly_message_and_no_traceback(tmp_path, monkeypatch):
    # Reproduced: with no cached model, `_build_engine` raised ModelUnavailableError,
    # which only LanguageUnsupportedError was caught for, so the CLI died with a
    # traceback and printed the friendly message after it.
    from yazses.stt.errors import ModelUnavailableError

    def _absent(*_a, **_k):
        raise ModelUnavailableError("small", "not in the local cache, and offline")

    _patch_without_decoder(monkeypatch, _absent)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--no-diarize"], env=_ENV)
    assert r.exit_code == 1, r.output
    assert isinstance(r.exception, SystemExit), repr(r.exception)
    assert "is not on this machine" in r.output
    assert not f.with_suffix(".txt").exists()


def test_an_unknown_model_name_is_refused_up_front(tmp_path, monkeypatch):
    # Reproduced: `--model no-such-model` built the engine, failed to load it, and
    # suggested `yazses model download no-such-model`, which cannot work.
    _patch_without_decoder(monkeypatch, _never_built)
    f = _audio(tmp_path)
    r = runner.invoke(
        cli.app, ["transcribe", str(f), "--model", "no-such-model"], env=_ENV)
    assert r.exit_code == 2, r.output
    assert isinstance(r.exception, SystemExit), repr(r.exception)
    assert "no-such-model" in r.output
    assert "base.en" in r.output and "large-v3" in r.output
    assert "yazses model download" not in r.output
    assert not f.with_suffix(".txt").exists()


def test_a_hub_id_is_not_mistaken_for_an_unknown_name(tmp_path, monkeypatch):
    # faster-whisper accepts a Hugging Face id (org/repo) as a model; only a bare
    # unknown short name is refused up front.
    _patch_without_decoder(monkeypatch, lambda *_a, **_k: _FakeEngine())
    f = _audio(tmp_path)
    r = runner.invoke(
        cli.app,
        ["transcribe", str(f), "--no-diarize", "--model", "Systran/faster-whisper-small"],
        env=_ENV)
    assert r.exit_code == 0, r.output


def test_a_negative_speaker_count_is_refused(tmp_path, monkeypatch):
    # Reproduced: `--speakers -3` was accepted and silently meant auto-detect, because
    # both diarizers treat any value <= 0 as "no count" (sherpa: num_clusters = -1;
    # pyannote: `if max_speakers > 0`). A negative count is meaningless, so refuse it.
    _patch_without_decoder(monkeypatch, _never_built)
    f = _audio(tmp_path)
    r = runner.invoke(cli.app, ["transcribe", str(f), "--diarize", "--speakers", "-3"], env=_ENV)
    assert r.exit_code == 2, r.output
    assert isinstance(r.exception, SystemExit), repr(r.exception)
    assert "--speakers" in r.output and "-3" in r.output


@needs_faster_whisper
def test_an_empty_language_auto_detects(tmp_path, monkeypatch):
    _patch(monkeypatch, diarizer=None)
    seen = {}

    class _Recording(_FakeEngine):
        def __init__(self, *a, **k):
            seen.update(k)

    monkeypatch.setattr("yazses.stt.faster_whisper.FasterWhisperEngine", _Recording)
    r = runner.invoke(
        cli.app,
        ["transcribe", str(_audio(tmp_path)), "--no-diarize", "--model", "small", "--language", ""],
        env=_ENV,
    )
    assert r.exit_code == 0, r.output
    assert seen["language"] == ""
