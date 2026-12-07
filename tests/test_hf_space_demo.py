"""The hosted Hugging Face demo: its pure validation, its Space card, and its app source.

`huggingface/space-demo/` is deployed as a Gradio Space and is not part of the installed
`yazses` package, so it is loaded here by path. Nothing in this file imports gradio or
`spaces`, and the one test that touches faster-whisper reads a model that is already in
the local cache; it never downloads one.

Static checks read the three Space files as text (or parse `app.py` with `ast`, which
does not execute it). They pin the properties the public page promises: the mandatory
privacy sentence renders above the audio input, the page does not claim to be offline,
and the app keeps no state, writes nothing and reports nothing.

The cross-session tests at the end do execute `app.py`, with gradio, `spaces` and the
model class replaced by stubs, and check that one call leaves nothing for the next.
"""

from __future__ import annotations

import ast
import importlib.util
import math
import os
import re
import sys
import tempfile
import threading
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.decoder_stack import needs_faster_whisper

ROOT = Path(__file__).resolve().parent.parent
SPACE = ROOT / "huggingface" / "space-demo"

#: The sentence the Space card and the page must carry verbatim.
MANDATORY_PRIVACY = (
    "This is a hosted demonstration. Audio submitted here is processed on Hugging Face "
    "infrastructure. For private, offline voice typing, install YazSes on your own computer."
)
PAGE_TITLE = "YazSes — Hosted Speech Recognition Preview"
ARXIV_URL = "https://arxiv.org/abs/2607.28878"


def _load_validation() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hf_space_validation", SPACE / "validation.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


V = _load_validation()


def _write_wav(path: Path, seconds: float, rate: int = 16000) -> Path:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * frames)
    return path


# --- upload validation -------------------------------------------------------------------


@pytest.mark.parametrize("ext", sorted(V.ALLOWED_EXTENSIONS))
def test_allowed_extension_is_accepted(tmp_path: Path, ext: str) -> None:
    clip = tmp_path / f"clip{ext}"
    clip.write_bytes(b"not really audio, but non-empty")
    assert V.check_upload(clip) == (True, "")


@pytest.mark.parametrize("name", ["clip.txt", "clip.exe", "clip.mp4", "clip", "clip.WAV.bak"])
def test_wrong_extension_is_rejected(tmp_path: Path, name: str) -> None:
    clip = tmp_path / name
    clip.write_bytes(b"x")
    ok, message = V.check_upload(clip)
    assert ok is False
    assert "not supported" in message


def test_uppercase_extension_is_accepted(tmp_path: Path) -> None:
    clip = tmp_path / "CLIP.WAV"
    clip.write_bytes(b"x")
    assert V.check_upload(clip)[0] is True


@pytest.mark.parametrize("path", [None, ""])
def test_missing_path_is_rejected(path) -> None:
    ok, message = V.check_upload(path)
    assert ok is False
    assert message


def test_nonexistent_file_is_rejected(tmp_path: Path) -> None:
    ok, message = V.check_upload(tmp_path / "gone.wav")
    assert ok is False
    assert "could not be found" in message


def test_directory_named_like_audio_is_rejected(tmp_path: Path) -> None:
    folder = tmp_path / "folder.wav"
    folder.mkdir()
    assert V.check_upload(folder)[0] is False


def test_empty_file_is_rejected(tmp_path: Path) -> None:
    clip = tmp_path / "empty.wav"
    clip.write_bytes(b"")
    ok, message = V.check_upload(clip)
    assert ok is False
    assert "empty" in message


def test_file_at_size_limit_is_accepted(tmp_path: Path) -> None:
    clip = tmp_path / "limit.wav"
    with clip.open("wb") as handle:
        handle.truncate(V.MAX_FILE_BYTES)  # sparse: no real 25 MB is written
    assert V.check_upload(clip) == (True, "")


def test_oversize_file_is_rejected(tmp_path: Path) -> None:
    clip = tmp_path / "big.wav"
    with clip.open("wb") as handle:
        handle.truncate(V.MAX_FILE_BYTES + 1)
    ok, message = V.check_upload(clip)
    assert ok is False
    assert "too large" in message


# --- duration bounds ----------------------------------------------------------------------


@pytest.mark.parametrize("seconds", [0.01, 1.0, 30.0, V.MAX_DURATION_SECONDS])
def test_duration_within_bounds_is_accepted(seconds: float) -> None:
    assert V.check_duration(seconds) == (True, "")


def test_duration_just_over_the_cap_is_rejected() -> None:
    ok, message = V.check_duration(V.MAX_DURATION_SECONDS + 0.5)
    assert ok is False
    assert "seconds long" in message


@pytest.mark.parametrize("seconds", [0.0, -1.0, math.nan, math.inf, -math.inf, None, "60"])
def test_non_positive_or_non_finite_duration_is_rejected(seconds) -> None:
    ok, message = V.check_duration(seconds)  # type: ignore[arg-type]
    assert ok is False
    assert message


def test_duration_cap_is_one_minute_for_the_gpu_slot() -> None:
    # The Space's decode runs inside @spaces.GPU(duration=60). A cap above 60 s would
    # let a single request exceed its own slot, so this guards a deliberate choice.
    assert V.MAX_DURATION_SECONDS <= 60


def test_wav_duration_is_read_from_the_header(tmp_path: Path) -> None:
    clip = _write_wav(tmp_path / "two.wav", seconds=2.0)
    assert V.wav_duration_seconds(clip) == pytest.approx(2.0)


def test_wav_duration_is_none_for_other_formats(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp3"
    clip.write_bytes(b"ID3 not really")
    assert V.wav_duration_seconds(clip) is None


def test_wav_duration_is_none_for_a_corrupt_wav(tmp_path: Path) -> None:
    clip = tmp_path / "broken.wav"
    clip.write_bytes(b"RIFF but not a wav file")
    assert V.wav_duration_seconds(clip) is None


# A 54-byte WAV whose `junk` chunk claims 0x7FFFFFFF bytes: wave.open raises RuntimeError on it.
_JUNK_CHUNK_WAV = bytes.fromhex(
    "524946462e00000057415645666d74201000000001000100803e0000007d0000020010006a756e6bffffff7f"
    "64617461020000000000"
)


def test_wav_with_an_oversized_chunk_has_no_header_duration(tmp_path: Path) -> None:
    clip = tmp_path / "junk.wav"
    clip.write_bytes(_JUNK_CHUNK_WAV)
    assert V.wav_duration_seconds(clip) is None


# --- transcript formatting ----------------------------------------------------------------


@pytest.mark.parametrize(
    "pieces",
    [[], [""], ["   "], ["\n\t"], ["...", " , "], ["?!"], [None]],  # type: ignore[list-item]
)
def test_empty_or_silent_output_gets_the_no_speech_message(pieces) -> None:
    assert V.format_transcript(pieces) == V.NO_SPEECH_MESSAGE == "(no speech detected)"


def test_speech_is_joined_and_stripped() -> None:
    assert V.format_transcript(["  Hello there.", "", " how are you? "]) == "Hello there. how are you?"


def test_formatter_never_returns_an_empty_string() -> None:
    for pieces in ([], [" "], ["..."]):
        assert V.format_transcript(pieces).strip() != ""


# --- cleanup ------------------------------------------------------------------------------


def test_cleanup_removes_a_file_inside_the_temp_dir(tmp_path: Path) -> None:
    temp = tmp_path / "gradio-cache"
    temp.mkdir()
    inside = temp / "upload.wav"
    inside.write_bytes(b"x")
    assert V.safe_cleanup(inside, temp) is True
    assert not inside.exists()


def test_cleanup_never_touches_a_file_outside_the_temp_dir(tmp_path: Path) -> None:
    temp = tmp_path / "gradio-cache"
    temp.mkdir()
    outside = tmp_path / "notes.txt"
    outside.write_text("keep me", encoding="utf-8")
    assert V.safe_cleanup(outside, temp) is False
    assert outside.read_text(encoding="utf-8") == "keep me"


def test_cleanup_refuses_path_traversal_out_of_the_temp_dir(tmp_path: Path) -> None:
    temp = tmp_path / "gradio-cache"
    temp.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    assert V.safe_cleanup(temp / ".." / "victim.txt", temp) is False
    assert victim.exists()


def test_cleanup_refuses_the_temp_dir_itself_and_directories(tmp_path: Path) -> None:
    temp = tmp_path / "gradio-cache"
    sub = temp / "sub"
    sub.mkdir(parents=True)
    assert V.safe_cleanup(temp, temp) is False
    assert V.safe_cleanup(sub, temp) is False
    assert temp.is_dir() and sub.is_dir()


def test_cleanup_refuses_a_symlink_that_points_outside(tmp_path: Path) -> None:
    temp = tmp_path / "gradio-cache"
    temp.mkdir()
    target = tmp_path / "secret.txt"
    target.write_text("keep me", encoding="utf-8")
    link = temp / "link.wav"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this platform")
    assert V.safe_cleanup(link, temp) is False
    assert target.read_text(encoding="utf-8") == "keep me"


def test_cleanup_of_a_missing_path_is_a_quiet_false(tmp_path: Path) -> None:
    assert V.safe_cleanup(tmp_path / "missing.wav", tmp_path) is False


# --- the duration is read from the header, before anything is decoded -------------------


def _write_silent_flac(path: Path, seconds: int, rate: int = 16000) -> Path:
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    with av.open(str(path), "w") as out:
        stream = out.add_stream("flac", rate=rate)
        stream.layout = "mono"
        for i in range(seconds):
            frame = av.AudioFrame.from_ndarray(np.zeros((1, rate), dtype=np.int16), format="s16", layout="mono")
            frame.sample_rate = rate
            frame.pts = i * rate
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return path


def test_a_short_flac_declares_its_length_and_is_accepted(tmp_path: Path) -> None:
    clip = _write_silent_flac(tmp_path / "short.flac", 3)
    declared = V.container_duration_seconds(clip)
    assert declared == pytest.approx(3.0, abs=0.05)
    assert V.check_declared_duration(declared, clip.stat().st_size) == (True, "")


def test_an_hour_of_silence_in_a_tiny_flac_is_refused_without_decoding_it(tmp_path: Path) -> None:
    # The shape the security review found: a 25 MB cap does not bound a compressed file's length.
    clip = _write_silent_flac(tmp_path / "hour.flac", 3600)
    assert clip.stat().st_size < 1024 * 1024, "the file is tiny, so the size cap alone cannot catch it"
    assert V.check_upload(clip) == (True, "")
    declared = V.container_duration_seconds(clip)
    assert declared == pytest.approx(3600.0, abs=1.0)
    ok, message = V.check_declared_duration(declared, clip.stat().st_size)
    assert ok is False and "3600 seconds" in message


def test_an_unreadable_or_missing_file_has_no_declared_length(tmp_path: Path) -> None:
    junk = tmp_path / "junk.flac"
    junk.write_bytes(b"this is not audio" * 100)
    assert V.container_duration_seconds(junk) is None
    assert V.container_duration_seconds(tmp_path / "missing.flac") is None


def test_measuring_stops_decoding_just_past_the_limit(tmp_path: Path) -> None:
    # A 600 s clip is read to just past 60 s, not to its end.
    clip = _write_silent_flac(tmp_path / "long.flac", 600)
    seconds = V.decoded_seconds_up_to_limit(clip)
    assert seconds is not None and V.MAX_DURATION_SECONDS < seconds < V.MAX_DURATION_SECONDS + 2


def test_a_refusal_measured_by_decoding_says_longer_than_the_limit(tmp_path: Path) -> None:
    # Decoding stops just past the limit, so the figure reached is not the recording's length.
    clip = _write_silent_flac(tmp_path / "long.flac", 65)
    ok, message = V.check_decoded_duration(clip)
    assert ok is False
    assert "longer than 60 seconds" in message
    assert "is 60 seconds long" not in message


def test_short_audio_is_measured_and_accepted(tmp_path: Path) -> None:
    clip = _write_silent_flac(tmp_path / "short.flac", 3)
    assert V.decoded_seconds_up_to_limit(clip) == pytest.approx(3.0, abs=0.05)
    assert V.check_decoded_duration(clip) == (True, "")


@pytest.mark.parametrize("rate", [8000, 16000, 22050, 44100, 48000])
def test_a_clip_of_exactly_the_limit_is_accepted(tmp_path: Path, rate: int) -> None:
    # Adding up per-frame floats made some of these 60.0000000000008 s, and so refused.
    clip = _write_silent_flac(tmp_path / "exact.flac", 60, rate=rate)
    assert V.decoded_seconds_up_to_limit(clip) == V.MAX_DURATION_SECONDS
    assert V.check_decoded_duration(clip) == (True, "")


@pytest.mark.parametrize("rate", [16000, 44100])
def test_one_sample_over_the_limit_is_refused(tmp_path: Path, rate: int) -> None:
    pytest.importorskip("av")
    clip = tmp_path / "over.wav"
    with wave.open(str(clip), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(b"\x00\x00" * (60 * rate + 1))
    ok, message = V.check_decoded_duration(clip)
    assert ok is False and "longer than 60 seconds" in message


def test_a_junk_file_is_refused_before_any_model_call(tmp_path: Path) -> None:
    # PyAV may open junk bytes and decode nothing, so the measurement is 0.0 (refused as empty)
    # or None (refused as unreadable). Either way the file is refused.
    junk = tmp_path / "junk.flac"
    junk.write_bytes(b"this is not audio" * 100)
    assert V.decoded_seconds_up_to_limit(junk) in (None, 0.0)
    assert V.check_decoded_duration(junk)[0] is False


def test_the_unreadable_message_names_no_exception(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(V, "decoded_seconds_up_to_limit", lambda path: None)
    ok, message = V.check_decoded_duration(tmp_path / "x.flac")
    assert ok is False
    assert "could not be read as audio" in message and "FLAC" in message


def test_without_pyav_the_length_is_unknown_not_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "av", None)  # makes `import av` raise ImportError
    assert V.container_duration_seconds(tmp_path / "x.flac") is None
    assert V.decoded_seconds_up_to_limit(tmp_path / "x.flac") is None


@pytest.mark.parametrize(
    ("seconds", "size", "ok"),
    [
        (5.0, 10_000_000, True),
        (V.MAX_DURATION_SECONDS, 10_000_000, True),
        (V.MAX_DURATION_SECONDS + 0.1, 100, False),
        (0.0, 100, False),
        (None, V.MAX_UNKNOWN_DURATION_BYTES, True),
        (None, V.MAX_UNKNOWN_DURATION_BYTES + 1, False),
        (None, 100, True),
    ],
)
def test_the_declared_duration_gate(seconds: float | None, size: int, ok: bool) -> None:
    assert V.check_declared_duration(seconds, size)[0] is ok


def test_the_app_checks_the_header_before_it_loads_the_model_or_decodes() -> None:
    source = (SPACE / "app.py").read_text(encoding="utf-8")
    body = source[source.index("def transcribe(") :]
    identify = body.index("check_container(")
    probe = body.index("container_duration_seconds(")
    gate = body.index("check_declared_duration(")
    measure = body.index("check_decoded_duration(")
    load = body.index("_get_model()")
    decode = body.index("model.transcribe(")
    assert identify < probe < gate < measure < load < decode


# --- the decoder, on a synthetic clip, when the stack and the model are present ----------


@needs_faster_whisper
def test_silence_through_the_real_decoder_gives_the_no_speech_message(tmp_path: Path) -> None:
    from faster_whisper import WhisperModel

    try:
        model = WhisperModel("base.en", device="cpu", compute_type="int8", local_files_only=True)
    except Exception as exc:  # noqa: BLE001 - any failure here means "not cached", skip
        pytest.skip(f"base.en is not in the local Hugging Face cache ({type(exc).__name__})")
        return

    clip = _write_wav(tmp_path / "silence.wav", seconds=2.0)
    segments, info = model.transcribe(str(clip), beam_size=5, vad_filter=True)
    texts = [segment.text for segment in segments]

    assert info.duration == pytest.approx(2.0, abs=0.05)
    assert V.format_transcript(texts) == V.NO_SPEECH_MESSAGE


# --- the Space card ------------------------------------------------------------------------


def _readme() -> str:
    return (SPACE / "README.md").read_text(encoding="utf-8")


def _front_matter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    assert lines[0] == "---", "README.md must open with YAML front matter"
    end = lines.index("---", 1)
    fields: dict[str, str] = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        fields[key.strip()] = value.strip().strip("'\"")
    return fields


def test_readme_front_matter_is_a_gradio_space() -> None:
    fm = _front_matter(_readme())
    assert fm["sdk"] == "gradio"
    assert fm["sdk_version"] == "6.22.0"
    assert fm["python_version"] == "3.12"
    assert fm["app_file"] == "app.py"
    assert fm["pinned"] == "false"
    assert fm["license"] == "apache-2.0"


def test_readme_title_matches_the_page_title() -> None:
    fm = _front_matter(_readme())
    assert fm["title"] == PAGE_TITLE
    assert PAGE_TITLE in (SPACE / "app.py").read_text(encoding="utf-8")


def test_short_description_fits_the_hub_limit_and_says_what_it_is() -> None:
    short = _front_matter(_readme())["short_description"]
    assert len(short) <= 60, f"Hub short_description is capped at 60 characters: {len(short)}"
    assert short.startswith("Hosted preview of YazSes")
    assert "not the app" in short


def test_mandatory_privacy_sentence_is_verbatim_and_near_the_top() -> None:
    text = _readme()
    assert MANDATORY_PRIVACY in text
    assert text.index(MANDATORY_PRIVACY) < 800


def test_readme_links_the_paper_by_its_arxiv_url() -> None:
    text = _readme()
    assert ARXIV_URL in text


def test_readme_arxiv_url_matches_the_citation_file() -> None:
    cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
    cited = re.findall(r"url:\s*(https://arxiv\.org/abs/\S+)", cff)
    assert cited, "CITATION.cff must carry the arXiv landing page"
    assert ARXIV_URL in cited


def test_readme_has_a_bibtex_entry_for_the_paper() -> None:
    text = _readme()
    assert "@article{" in text
    assert "arXiv:2607.28878" in text


def test_readme_cites_the_landing_page_not_a_pdf() -> None:
    assert not re.search(r"\.pdf\b", _readme(), flags=re.IGNORECASE)


def test_readme_does_not_claim_the_hosted_page_is_offline() -> None:
    text = _readme()
    assert "is not the YazSes desktop application" in text
    claim = r"(this (page|space|demo|app|tool)|the (demo|space|page))[^.\n]{0,80}\boffline\b"
    assert not re.search(claim, text, flags=re.IGNORECASE)


def test_requirements_floor_matches_the_pinned_gradio() -> None:
    reqs = (SPACE / "requirements.txt").read_text(encoding="utf-8")
    assert "gradio>=6.22.0" in reqs
    assert "faster-whisper>=1.2.1" in reqs


# --- the app source, parsed and never executed ---------------------------------------------

_APP = SPACE / "app.py"
_FORBIDDEN_IMPORTS = {
    "logging", "requests", "urllib", "urllib3", "httpx", "aiohttp", "socket", "http",
    "analytics", "sentry_sdk", "posthog", "wandb", "mixpanel", "telemetry", "subprocess",
}
_ALLOWED_MODULE_NAMES = {
    "PAGE_TITLE", "MODEL_NAME", "DEVICE", "COMPUTE_TYPE", "BEAM_SIZE", "VAD_FILTER",
    "PRIVACY_SENTENCE", "PRIVACY_NOTICE", "SETTINGS_LINE", "_model", "HEADER", "FOOTER",
}


def _app_text() -> str:
    return _APP.read_text(encoding="utf-8")


def _app_tree() -> ast.Module:
    return ast.parse(_app_text(), filename=str(_APP))


def test_privacy_notice_renders_above_the_audio_input() -> None:
    src = _app_text()
    assert MANDATORY_PRIVACY in src
    notice = src.index("gr.Markdown(PRIVACY_NOTICE)")
    audio = src.index("gr.Audio(")
    assert notice < audio


def test_no_print_calls_in_app() -> None:
    calls = [
        node for node in ast.walk(_app_tree())
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        and node.func.id in {"print", "open", "input"}
    ]
    assert calls == []


def test_app_imports_nothing_that_reports_or_logs() -> None:
    imported: set[str] = set()
    for node in ast.walk(_app_tree()):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & _FORBIDDEN_IMPORTS, imported & _FORBIDDEN_IMPORTS


def test_app_never_names_a_logger() -> None:
    names = {node.id for node in ast.walk(_app_tree()) if isinstance(node, ast.Name)}
    assert "logging" not in names
    assert "log" not in names


def test_module_level_state_is_only_the_lazy_model_and_constants() -> None:
    assigned: set[str] = set()
    for node in _app_tree().body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assigned.add(target.id)
    assert assigned <= _ALLOWED_MODULE_NAMES, assigned - _ALLOWED_MODULE_NAMES


def test_cpu_int8_and_the_gpu_slot_are_unchanged() -> None:
    src = _app_text()
    assert 'DEVICE = "cpu"' in src
    assert 'COMPUTE_TYPE = "int8"' in src
    assert 'MODEL_NAME = "base.en"' in src
    assert "@spaces.GPU(duration=60)" in src
    assert "BEAM_SIZE = 5" in src
    assert "VAD_FILTER = True" in src


def test_telemetry_is_disabled_in_the_gradio_blocks() -> None:
    assert "analytics_enabled=False" in _app_text()


def test_page_header_does_not_call_the_hosted_page_offline() -> None:
    match = re.search(r'HEADER = """(.*?)"""', _app_text(), flags=re.DOTALL)
    assert match is not None
    header = match.group(1)
    headings = [line for line in header.splitlines() if line.startswith("# ")]
    assert headings == [f"# {PAGE_TITLE}"]
    assert "offline" not in headings[0].lower()
    # Any sentence that mentions "offline" must be about the desktop app, not this page.
    for sentence in re.split(r"(?<=\.)\s+", header):
        if "offline" in sentence.lower():
            assert "desktop" in sentence.lower(), sentence


def test_requirements_cap_pyav_below_the_release_that_breaks_faster_whisper() -> None:
    # faster-whisper 1.2.1 passes metadata_errors= to av.open, which PyAV 19 rejects, so an
    # uncapped rebuild of the Space silently turns every decode into an error.
    reqs = (SPACE / "requirements.txt").read_text(encoding="utf-8")
    lines = [ln.strip() for ln in reqs.splitlines() if ln.strip() and not ln.startswith("#")]
    assert any(ln.replace(" ", "").startswith("av>=") and "<19" in ln.replace(" ", "") for ln in lines), lines


def test_the_docs_state_how_long_gradio_keeps_an_upload() -> None:
    """`delete_cache=(frequency, age)` sweeps every `frequency` seconds and deletes files older
    than `age`, so a file can survive up to frequency + age. docs/hugging-face.md once said the
    demo "stores no audio"; it now states the retention, and must follow the setting."""
    match = re.search(r"delete_cache=\((\d+),\s*(\d+)\)", _app_text())
    assert match is not None, "app.py no longer sets delete_cache; update docs/hugging-face.md"
    frequency, age = (int(match.group(1)) // 60, int(match.group(2)) // 60)
    docs = re.sub(r"\s+", " ", (ROOT / "docs" / "hugging-face.md").read_text(encoding="utf-8"))
    assert f"every {frequency} minutes" in docs and f"older than {age} minutes" in docs
    assert f"up to about {frequency + age} minutes" in docs
    assert "stores no audio" not in docs


# --- one session's call leaves nothing for another ---------------------------------------
#
# This covers what `app.py` and `validation.py` themselves keep. It does not cover Gradio's
# queue and upload cache, the hosting platform, or state inside the real model.


class _Widget:
    """Stands in for any gradio object: accepts every call the page layout makes."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def __enter__(self) -> _Widget:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def __getattr__(self, name: str):
        return lambda *args, **kwargs: self


class _FakeModel:
    """Replaces `WhisperModel`. The "transcript" is whatever text the input file holds, so a
    result shows exactly which input produced it. Segments are lazy, as in faster-whisper.

    It takes the waveform only: a path would mean faster-whisper opens the upload itself."""

    def __init__(self) -> None:
        self.loads: list[tuple[tuple, dict]] = []
        self.calls: list[tuple[str, dict]] = []  # (the marker heard, the options)
        self.between_segments = lambda marker: None

    def __call__(self, *args: object, **kwargs: object) -> _FakeModel:
        self.loads.append((args, kwargs))
        return self

    def transcribe(self, audio, **options: object):
        assert not isinstance(audio, (str, bytes, os.PathLike)), "the model must not be given a path"
        frames = (audio * 32768).astype("<i2").tobytes()
        duration = len(audio) / 16000
        marker = frames.rstrip(b"\x00").decode("ascii")
        self.calls.append((marker, options))

        def segments():
            if not marker:
                return
            yield SimpleNamespace(text=f"{marker} one")
            self.between_segments(marker)
            yield SimpleNamespace(text=f"{marker} two")

        return segments(), SimpleNamespace(duration=duration)


def _marked_wav(path: Path, marker: str) -> str:
    """A one-second WAV whose samples spell `marker`; an empty marker is plain silence."""
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16000)
        handle.writeframes(marker.encode("ascii").ljust(32000, b"\x00"))
    return str(path)


@pytest.fixture
def hosted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """`app.py` executed with stubs, in an empty working, home and temp directory."""
    # The app measures every upload with PyAV before the model, so it admits nothing without it.
    pytest.importorskip("av")
    pytest.importorskip("numpy")
    model = _FakeModel()
    gradio = ModuleType("gradio")
    for name in ("Blocks", "Markdown", "Row", "Audio", "Textbox", "Button"):
        setattr(gradio, name, _Widget)
    spaces = ModuleType("spaces")
    spaces.GPU = lambda **kwargs: lambda fn: fn  # type: ignore[attr-defined]
    faster_whisper = ModuleType("faster_whisper")
    faster_whisper.WhisperModel = model  # type: ignore[attr-defined]
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    validation = _load_validation()
    for name, stub in (
        ("gradio", gradio), ("spaces", spaces), ("faster_whisper", faster_whisper), ("validation", validation),
    ):
        monkeypatch.setitem(sys.modules, name, stub)

    scratch = tmp_path / "scratch"
    uploads = tmp_path / "uploads"
    scratch.mkdir()
    uploads.mkdir()
    monkeypatch.chdir(scratch)
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    for variable in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(variable, str(scratch))

    spec = importlib.util.spec_from_file_location("hf_space_app", SPACE / "app.py")
    assert spec is not None and spec.loader is not None
    app = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(app)
    return SimpleNamespace(app=app, validation=validation, model=model, scratch=scratch, uploads=uploads)


def _module_state(module: ModuleType) -> dict[str, tuple[int, str]]:
    """Identity and printed value of every global, so rebinding and in-place growth both show."""
    return {
        name: (id(value), repr(value))
        for name, value in vars(module).items()
        if name not in ("__builtins__", "_model")
    }


def _files(folder: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes() if path.is_file() else None
        for path in folder.rglob("*")
    }


def test_two_sessions_share_no_output_state_or_files(hosted: SimpleNamespace) -> None:
    first = _marked_wav(hosted.uploads / "first.wav", "alpha")
    second = _marked_wav(hosted.uploads / "second.wav", "bravo")
    uploads = _files(hosted.uploads)
    before = [_module_state(hosted.app), _module_state(hosted.validation)]
    function_before = dict(vars(hosted.app.transcribe)), hosted.app.transcribe.__defaults__
    assert hosted.app._model is None

    assert hosted.app.transcribe(first) == "alpha one alpha two"
    assert hosted.app.transcribe(second) == "bravo one bravo two"
    assert hosted.app.transcribe(first) == "alpha one alpha two"

    # The loaded model is the one thing that is shared, and each call gives it only its own
    # input: no prompt, prefix or earlier text.
    assert hosted.app._model is hosted.model
    assert len(hosted.model.loads) == 1
    options = {"beam_size": hosted.app.BEAM_SIZE, "vad_filter": hosted.app.VAD_FILTER}
    assert hosted.model.calls == [("alpha", options), ("bravo", options), ("alpha", options)]
    assert [_module_state(hosted.app), _module_state(hosted.validation)] == before
    assert (dict(vars(hosted.app.transcribe)), hosted.app.transcribe.__defaults__) == function_before
    assert _files(hosted.uploads) == uploads
    assert _files(hosted.scratch) == {}


def test_a_reused_path_with_new_audio_is_not_answered_from_the_earlier_call(hosted: SimpleNamespace) -> None:
    path = hosted.uploads / "audio.wav"
    assert hosted.app.transcribe(_marked_wav(path, "alpha")) == "alpha one alpha two"
    assert hosted.app.transcribe(_marked_wav(path, "bravo")) == "bravo one bravo two"
    assert hosted.app.transcribe(_marked_wav(path, "")) == hosted.validation.NO_SPEECH_MESSAGE


def test_overlapping_sessions_each_get_only_their_own_text(hosted: SimpleNamespace) -> None:
    # The upload button and the end of a recording are separate events, so calls can overlap.
    first = _marked_wav(hosted.uploads / "first.wav", "alpha")
    second = _marked_wav(hosted.uploads / "second.wav", "bravo")
    both_half_done = threading.Barrier(2, timeout=30)
    hosted.model.between_segments = lambda marker: both_half_done.wait()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(hosted.app.transcribe, (first, second)))

    assert results == ["alpha one alpha two", "bravo one bravo two"]
    assert _files(hosted.scratch) == {}


def test_a_failed_decode_leaves_nothing_for_the_next_session(hosted: SimpleNamespace) -> None:
    first = _marked_wav(hosted.uploads / "first.wav", "alpha")
    second = _marked_wav(hosted.uploads / "second.wav", "bravo")
    before = _module_state(hosted.app)

    def fail_on_alpha(marker: str) -> None:
        if marker == "alpha":
            raise RuntimeError(f"decoder broke on {marker}")

    hosted.model.between_segments = fail_on_alpha
    failed = hosted.app.transcribe(first)
    assert "could not be read as audio (RuntimeError)" in failed
    assert "alpha" not in failed and "first.wav" not in failed

    assert hosted.app.transcribe(second) == "bravo one bravo two"
    assert _module_state(hosted.app) == before
    assert _files(hosted.scratch) == {}


# --- real files: no declared length, a false one, odd metadata, damage ---------------------
#
# All synthetic silence, built here. Nothing about the header probe is replaced.


def _encode_silence(
    target: object,
    seconds: int,
    *,
    fmt: str,
    codec: str,
    rate: int,
    options: dict[str, str] | None = None,
    title: str | None = None,
) -> None:
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    with av.open(target, "w", format=fmt, options=options or {}) as out:
        if title is not None:
            out.metadata["title"] = title
        stream = out.add_stream(codec, rate=rate)
        stream.layout = "mono"
        for i in range(seconds):
            frame = av.AudioFrame.from_ndarray(np.zeros((1, rate), dtype=np.int16), format="s16", layout="mono")
            frame.sample_rate = rate
            frame.pts = i * rate
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)


class _WriteOnly:
    """A sink that cannot seek, as with a live recording: the muxer cannot go back to add a length."""

    def __init__(self) -> None:
        self.data = bytearray()

    def write(self, chunk: bytes) -> int:
        self.data += chunk
        return len(chunk)


def _write_live_webm(path: Path, seconds: int, *, latin1_title: bool = False) -> Path:
    sink = _WriteOnly()
    _encode_silence(sink, seconds, fmt="webm", codec="libopus", rate=48000, title="CafQ")
    data = bytes(sink.data)
    if latin1_title:
        assert data.count(b"CafQ") == 1
        data = data.replace(b"CafQ", b"Caf\xe9")
    path.write_bytes(data)
    return path


def _write_latin1_id3v1_mp3(path: Path, seconds: int) -> Path:
    """An MP3 whose only tag is an ID3v1 trailer with a Latin-1 title."""
    options = {"id3v2_version": "0", "write_id3v1": "0"}
    _encode_silence(str(path), seconds, fmt="mp3", codec="libmp3lame", rate=16000, options=options)
    blank = bytes(30)
    tag = b"TAG" + b"Caf\xe9".ljust(30, b"\x00") + blank + blank + b"2000" + blank + b"\x0c"
    assert len(tag) == 128
    path.write_bytes(path.read_bytes() + tag)
    return path


def _claim_flac_length(path: Path, samples: int) -> None:
    """Overwrite `total_samples` in a FLAC's STREAMINFO block, leaving the audio as it is."""
    data = bytearray(path.read_bytes())
    assert data[:4] == b"fLaC" and data[4] & 0x7F == 0, "STREAMINFO is the first metadata block"
    packed = int.from_bytes(data[18:26], "big")  # rate:20, channels:3, depth:5, total_samples:36
    data[18:26] = ((packed >> 36 << 36) | samples).to_bytes(8, "big")
    path.write_bytes(data)


def _record_model_input(hosted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> list:
    """Let the stub model take any audio, and record what it was given."""
    given: list = []

    def transcribe(audio, **options: object):
        given.append(audio)
        return iter([SimpleNamespace(text="heard")]), SimpleNamespace(duration=len(audio) / 16000)

    monkeypatch.setattr(hosted.model, "transcribe", transcribe)
    return given


def test_a_malformed_wav_is_refused_cleanly_before_the_model_runs(hosted: SimpleNamespace) -> None:
    clip = hosted.uploads / "junk.wav"
    clip.write_bytes(_JUNK_CHUNK_WAV)

    result = hosted.app.transcribe(str(clip))

    assert "could not be read as audio" in result
    assert hosted.model.calls == []
    assert hosted.model.loads == []


def test_a_live_webm_over_the_limit_is_refused_before_the_model_runs(hosted: SimpleNamespace) -> None:
    clip = _write_live_webm(hosted.uploads / "long.webm", 65)
    assert hosted.validation.container_duration_seconds(clip) is None, "the fixture must declare no length"
    assert clip.stat().st_size <= V.MAX_UNKNOWN_DURATION_BYTES

    result = hosted.app.transcribe(str(clip))

    assert "longer than 60 seconds" in result
    assert hosted.model.calls == []
    assert hosted.model.loads == []
    assert hosted.app._model is None


@pytest.mark.parametrize("latin1_title", [False, True])
def test_a_short_live_webm_reaches_the_model(
    hosted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, latin1_title: bool
) -> None:
    av = pytest.importorskip("av")
    clip = _write_live_webm(hosted.uploads / "short.webm", 5, latin1_title=latin1_title)
    if latin1_title:
        with pytest.raises(UnicodeDecodeError):  # the fixture really is what strict reading refuses
            av.open(str(clip))
    assert hosted.validation.container_duration_seconds(clip) is None, "the fixture must declare no length"
    given = _record_model_input(hosted, monkeypatch)

    assert hosted.app.transcribe(str(clip)) == "heard"
    assert [len(audio) / 16000 for audio in given] == [pytest.approx(5.0, abs=0.2)]


def test_an_mp3_with_a_latin1_id3v1_tag_reaches_the_model(
    hosted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    av = pytest.importorskip("av")
    clip = _write_latin1_id3v1_mp3(hosted.uploads / "tagged.mp3", 5)
    with pytest.raises(UnicodeDecodeError):  # the fixture really is what strict reading refuses
        av.open(str(clip))
    assert hosted.validation.container_duration_seconds(clip) == pytest.approx(5.0, abs=0.1)
    given = _record_model_input(hosted, monkeypatch)

    assert hosted.app.transcribe(str(clip)) == "heard"
    assert [len(audio) / 16000 for audio in given] == [pytest.approx(5.0, abs=0.2)]


def test_a_flac_that_understates_its_length_is_refused_before_the_model_runs(hosted: SimpleNamespace) -> None:
    # 600 s of audio whose header says 1 s: it passes the header gate, and faster-whisper
    # would decode all of it.
    clip = _write_silent_flac(hosted.uploads / "understated.flac", 600)
    _claim_flac_length(clip, 16000)
    declared = hosted.validation.container_duration_seconds(clip)
    assert declared == pytest.approx(1.0)
    assert hosted.validation.check_declared_duration(declared, clip.stat().st_size) == (True, "")

    result = hosted.app.transcribe(str(clip))

    assert "longer than 60 seconds" in result
    assert hosted.model.calls == []
    assert hosted.model.loads == []
    assert hosted.app._model is None


def test_a_recording_of_exactly_the_limit_reaches_the_model(hosted: SimpleNamespace) -> None:
    clip = _write_wav(hosted.uploads / "minute.wav", seconds=60.0, rate=44100)

    assert hosted.app.transcribe(str(clip)) == hosted.validation.NO_SPEECH_MESSAGE
    assert len(hosted.model.calls) == 1


@needs_faster_whisper
def test_a_damaged_recording_is_measured_as_faster_whisper_decodes_it(tmp_path: Path) -> None:
    av = pytest.importorskip("av")
    from faster_whisper.audio import decode_audio

    clip = tmp_path / "damaged.mp3"
    _encode_silence(str(clip), 5, fmt="mp3", codec="libmp3lame", rate=16000)
    data = bytearray(clip.read_bytes())
    middle = len(data) // 2
    data[middle : middle + 200] = bytes(200)
    clip.write_bytes(data)
    with pytest.raises(av.error.InvalidDataError), av.open(str(clip)) as container:
        list(container.decode(audio=0))

    heard = len(decode_audio(str(clip))) / 16000

    assert 0 < heard < 5
    assert V.decoded_seconds_up_to_limit(clip) == pytest.approx(heard, abs=0.01)
    assert V.check_decoded_duration(clip) == (True, "")
    assert len(V.decode_upload(clip)) / 16000 == heard


def test_a_sample_rate_that_changes_part_way_is_refused(tmp_path: Path) -> None:
    # faster-whisper cannot decode this either, so nothing it accepts is lost.
    options = {"id3v2_version": "0", "write_xing": "0"}
    parts = []
    for rate in (16000, 44100):
        part = tmp_path / f"{rate}.mp3"
        _encode_silence(str(part), 3, fmt="mp3", codec="libmp3lame", rate=rate, options=options)
        parts.append(part.read_bytes())
    joined = tmp_path / "joined.mp3"
    joined.write_bytes(b"".join(parts))

    assert V.decoded_seconds_up_to_limit(joined) is None
    assert V.check_decoded_duration(joined)[0] is False


# --- only a single-file audio container is ever opened, whatever the upload is called -----


def _tone(
    path: Path,
    *,
    fmt: str,
    codec: str,
    rate: int = 16000,
    layout: str = "mono",
    seconds: int = 3,
    options: dict[str, str] | None = None,
) -> bytes:
    """A synthetic 440 Hz tone, so that audio read from the wrong place cannot pass as silence."""
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    wave_form = (np.sin(2 * np.pi * 440 * np.arange(rate) / rate) * 8000).astype(np.int16)
    with av.open(str(path), "w", format=fmt, options=options or {}) as out:
        # FFmpeg's own Vorbis encoder (the PyAV wheels have no libvorbis) calls itself experimental.
        stream = out.add_stream(codec, rate=rate, options={"strict": "experimental"} if codec == "vorbis" else {})
        stream.layout = layout
        for i in range(seconds):
            frame = av.AudioFrame.from_ndarray(wave_form.reshape(1, -1), format="s16", layout="mono")
            frame.sample_rate = rate
            frame.pts = i * rate
            for packet in stream.encode(frame):
                out.mux(packet)
        for packet in stream.encode(None):
            out.mux(packet)
    return path.read_bytes()


def _id3(padding: int) -> bytes:
    """An ID3v2.3 tag holding `padding` zero bytes."""
    size = bytes((padding >> shift) & 0x7F for shift in (21, 14, 7, 0))
    return b"ID3\x03\x00\x00" + size + bytes(padding)


_BARE_MP3 = {"id3v2_version": "0", "write_xing": "0"}
_FRAGMENTED = {"movflags": "frag_keyframe+empty_moov+default_base_moof"}

# name: (demuxer expected, how the tone is encoded, what is then done to the bytes)
_ACCEPTED: dict[str, tuple[str, dict, object]] = {
    "pcm16.wav": ("wav", {"fmt": "wav", "codec": "pcm_s16le"}, None),
    "pcm8.wav": ("wav", {"fmt": "wav", "codec": "pcm_u8", "rate": 8000}, None),
    "extensible24.wav": ("wav", {"fmt": "wav", "codec": "pcm_s24le", "rate": 48000, "layout": "stereo"}, None),
    "float.wav": ("wav", {"fmt": "wav", "codec": "pcm_f32le", "rate": 44100}, None),
    "mulaw.wav": ("wav", {"fmt": "wav", "codec": "pcm_mulaw", "rate": 8000}, None),
    "alaw.wav": ("wav", {"fmt": "wav", "codec": "pcm_alaw", "rate": 8000}, None),
    "rf64.wav": ("wav", {"fmt": "wav", "codec": "pcm_s16le", "options": {"rf64": "always"}}, None),
    "bw64.wav": (
        "wav",
        {"fmt": "wav", "codec": "pcm_s16le", "options": {"rf64": "always"}},
        lambda data: b"BW64" + data[4:],
    ),
    "plain.flac": ("flac", {"fmt": "flac", "codec": "flac"}, None),
    "tagged.flac": ("flac", {"fmt": "flac", "codec": "flac"}, lambda data: _id3(64) + data),
    "id3v2.mp3": ("mp3", {"fmt": "mp3", "codec": "libmp3lame"}, None),
    "no-id3.mp3": ("mp3", {"fmt": "mp3", "codec": "libmp3lame", "options": {"id3v2_version": "0"}}, None),
    "bare-8k.mp3": ("mp3", {"fmt": "mp3", "codec": "libmp3lame", "rate": 8000, "options": _BARE_MP3}, None),
    "bare-22k.mp3": ("mp3", {"fmt": "mp3", "codec": "libmp3lame", "rate": 22050, "options": _BARE_MP3}, None),
    "bare-44k.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "rate": 44100, "layout": "stereo", "options": _BARE_MP3},
        None,
    ),
    "big-tag.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "options": _BARE_MP3},
        lambda data: _id3(300_000) + data,
    ),
    "two-tags.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "options": _BARE_MP3},
        lambda data: _id3(32) + _id3(32) + data,
    ),
    "padded-tag.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "options": _BARE_MP3},
        lambda data: _id3(32) + bytes(500) + data,
    ),
    "cut-mid-frame.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "options": _BARE_MP3},
        lambda data: data[50:],
    ),
    "leading-zeros.mp3": (
        "mp3",
        {"fmt": "mp3", "codec": "libmp3lame", "options": _BARE_MP3},
        lambda data: bytes(700) + data,
    ),
    "layer2.mp3": ("mp3", {"fmt": "mp2", "codec": "mp2", "rate": 48000}, None),
    "mp3-saved-as.wav": ("mp3", {"fmt": "mp3", "codec": "libmp3lame"}, None),
    "opus.ogg": ("ogg", {"fmt": "ogg", "codec": "libopus", "rate": 48000}, None),
    "vorbis.ogg": ("ogg", {"fmt": "ogg", "codec": "vorbis", "rate": 44100, "layout": "stereo"}, None),
    "flac.ogg": ("ogg", {"fmt": "ogg", "codec": "flac"}, None),
    "tagged.ogg": ("ogg", {"fmt": "ogg", "codec": "libopus", "rate": 48000}, lambda data: _id3(64) + data),
    "aac.m4a": ("mov", {"fmt": "ipod", "codec": "aac", "rate": 44100}, None),
    "mp4-brand.m4a": ("mov", {"fmt": "mp4", "codec": "aac", "rate": 48000}, None),
    "faststart.m4a": ("mov", {"fmt": "mp4", "codec": "aac", "options": {"movflags": "faststart"}}, None),
    "fragmented.m4a": ("mov", {"fmt": "mp4", "codec": "aac", "rate": 48000, "options": _FRAGMENTED}, None),
    "alac.m4a": ("mov", {"fmt": "ipod", "codec": "alac", "rate": 44100}, None),
    "quicktime.m4a": ("mov", {"fmt": "mov", "codec": "pcm_s16le"}, None),
    "opus.webm": ("matroska", {"fmt": "webm", "codec": "libopus", "rate": 48000}, None),
    "vorbis.webm": ("matroska", {"fmt": "webm", "codec": "vorbis", "rate": 44100, "layout": "stereo"}, None),
    "flac-matroska.webm": ("matroska", {"fmt": "matroska", "codec": "flac"}, None),
    "webm-saved-as.wav": ("matroska", {"fmt": "webm", "codec": "libopus", "rate": 48000}, None),
}


def _accepted_clip(folder: Path, name: str) -> Path:
    _, encoding, change = _ACCEPTED[name]
    path = folder / name
    data = _tone(path, **encoding)
    if change is not None:
        path.write_bytes(change(data))  # type: ignore[operator]
    return path


def _spy_on_av_open(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    av = pytest.importorskip("av")
    real = av.open
    calls: list[dict] = []

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(av, "open", spy)
    return calls


@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_an_accepted_variant_passes_every_step_with_a_named_demuxer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    np = pytest.importorskip("numpy")
    clip = _accepted_clip(tmp_path, name)
    demuxer = _ACCEPTED[name][0]
    opened = _spy_on_av_open(monkeypatch)

    assert V.check_upload(clip) == (True, "")
    assert V.container_demuxer(clip) == demuxer
    assert V.check_container(clip) == (True, "")
    declared = V.wav_duration_seconds(clip) or V.container_duration_seconds(clip)
    assert V.check_declared_duration(declared, clip.stat().st_size) == (True, "")
    assert V.check_decoded_duration(clip) == (True, "")
    audio = V.decode_upload(clip)

    assert audio.dtype == np.float32 and audio.ndim == 1
    assert len(audio) / 16000 == pytest.approx(3.0, abs=0.2)
    assert np.abs(audio).max() > 0.1
    assert opened and {call["format"] for call in opened} == {demuxer}


def test_the_variants_are_what_their_names_say(tmp_path: Path) -> None:
    extensible = _accepted_clip(tmp_path, "extensible24.wav").read_bytes()
    assert extensible[12:16] == b"fmt " and extensible[20:22] == b"\xfe\xff"
    assert _accepted_clip(tmp_path, "rf64.wav").read_bytes()[:4] == b"RF64"
    assert _accepted_clip(tmp_path, "bare-44k.mp3").read_bytes()[0] == 0xFF
    assert _accepted_clip(tmp_path, "id3v2.mp3").read_bytes()[:3] == b"ID3"
    assert b"moof" in _accepted_clip(tmp_path, "fragmented.m4a").read_bytes()


@needs_faster_whisper
@pytest.mark.parametrize("name", sorted(_ACCEPTED))
def test_the_samples_are_those_faster_whisper_would_decode(tmp_path: Path, name: str) -> None:
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    from faster_whisper.audio import decode_audio

    clip = _accepted_clip(tmp_path, name)

    assert np.array_equal(V.decode_upload(clip), decode_audio(str(clip)))
    with av.open(str(clip), metadata_errors="ignore") as guessed:
        expected = guessed.duration
    assert V.container_duration_seconds(clip) == (expected / 1_000_000 if expected else None)


_CONCAT = b"ffconcat version 1.0\nfile neighbour.wav\n"
_HLS = (
    b"#EXTM3U\n#EXT-X-TARGETDURATION:3\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:3,\nneighbour.ts\n"
    b"#EXT-X-ENDLIST\n"
)

#: Things that name other files or addresses, plus a few that are simply not audio.
_NOT_CONTAINERS = {
    "concat": _CONCAT,
    "concat-after-bom": b"\xef\xbb\xbf" + _CONCAT,
    "concat-after-id3": _id3(10) + _CONCAT,
    "concat-after-big-id3": _id3(100_000) + _CONCAT,
    "concat-utf16": _CONCAT.decode().encode("utf-16"),
    "hls": _HLS,
    "hls-after-id3": _id3(10) + _HLS,
    "hls-remote": b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhttp://127.0.0.1:9/a.m3u8\n",
    "m3u": b"neighbour.wav\n",
    "pls": b"[playlist]\nFile1=neighbour.wav\nNumberOfEntries=1\n",
    "dash": b'<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><BaseURL>neighbour.wav</BaseURL></MPD>',
    "sdp": b"v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nc=IN IP4 127.0.0.1\nt=0 0\nm=audio 40000 RTP/AVP 0\n",
    "text": b"this is not audio\n" * 100,
    "short": b"OK",
}


@pytest.mark.parametrize("ext", sorted(V.ALLOWED_EXTENSIONS))
@pytest.mark.parametrize("kind", sorted(_NOT_CONTAINERS))
def test_anything_but_a_container_is_never_opened_as_media(
    hosted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str, ext: str
) -> None:
    _tone(hosted.uploads / "neighbour.wav", fmt="wav", codec="pcm_s16le")
    _tone(hosted.uploads / "neighbour.ts", fmt="mpegts", codec="aac")
    upload = hosted.uploads / f"upload{ext}"
    upload.write_bytes(_NOT_CONTAINERS[kind])
    opened = _spy_on_av_open(monkeypatch)

    assert hosted.validation.check_container(upload)[0] is False
    assert hosted.validation.container_duration_seconds(upload) is None
    assert hosted.validation.decoded_seconds_up_to_limit(upload) is None
    with pytest.raises(ValueError, match="not an accepted audio container"):
        hosted.validation.decode_upload(upload)
    assert "could not be read as audio" in hosted.app.transcribe(str(upload))

    assert opened == []
    assert hosted.model.loads == [] and hosted.model.calls == []


def test_the_playlist_fixture_does_read_its_neighbour_when_ffmpeg_guesses(tmp_path: Path) -> None:
    # Without this, the refusals above could pass on fixtures that were never dangerous.
    av = pytest.importorskip("av")
    _tone(tmp_path / "neighbour.wav", fmt="wav", codec="pcm_s16le")
    upload = tmp_path / "upload.mp3"
    upload.write_bytes(_CONCAT)

    with av.open(str(upload)) as container:
        samples = sum(frame.samples for frame in container.decode(audio=0))

    assert samples == 3 * 16000


@pytest.mark.parametrize(
    "start",
    [
        b"fLaC",
        b"OggS",
        b"RIFF\xff\x00\x00\x00WAVE",
        b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom",
        b"\x1a\x45\xdf\xa3",
        (b"\xff\xf3\x48\xc4" + bytes(140)) * 2,
    ],
    ids=["flac", "ogg", "wav", "mp4", "matroska", "mp3"],
)
@pytest.mark.parametrize("body", [_CONCAT, _HLS], ids=["concat", "hls"])
def test_a_container_signature_in_front_of_a_list_does_not_get_it_followed(
    tmp_path: Path, start: bytes, body: bytes
) -> None:
    _tone(tmp_path / "neighbour.wav", fmt="wav", codec="pcm_s16le")
    _tone(tmp_path / "neighbour.ts", fmt="mpegts", codec="aac")
    upload = tmp_path / "upload.wav"
    upload.write_bytes(start + b"\n" + body)
    assert V.container_demuxer(upload) is not None, "the fixture must get as far as a demuxer"

    seconds = V.decoded_seconds_up_to_limit(upload)

    assert seconds is None or seconds < 0.5, "the neighbour is 3 s long"


def _point_track_at(path: Path, filename: str) -> None:
    """Rewrite a QuickTime file's data reference so its track names another file."""
    data = bytearray(path.read_bytes())
    assert data.index(b"mdat") < data.index(b"moov"), "growing moov must not move the samples"
    target = data.index(b"dref") - 4
    entry = target + 16
    old = int.from_bytes(data[entry : entry + 4], "big")
    name = f"/x/{filename}".encode()
    name += bytes(len(name) % 2)
    record = bytearray(150)  # a Macintosh alias record: fixed part, then tagged strings
    record[130:134] = b"\x00\x01\x00\x01"  # one level up from here, one level down to the file
    record += b"\x00\x02" + len(name).to_bytes(2, "big") + name + b"\xff\xff\x00\x00"
    new = (12 + len(record)).to_bytes(4, "big") + b"alis" + bytes(4) + record
    grown = len(new) - old
    data[entry : entry + old] = new

    offset, end = 0, len(data)
    while offset < end:
        size = int.from_bytes(data[offset : offset + 4], "big")
        kind = bytes(data[offset + 4 : offset + 8])
        if offset <= target < offset + size and kind in (b"moov", b"trak", b"mdia", b"minf", b"dinf", b"dref"):
            data[offset : offset + 4] = (size + grown).to_bytes(4, "big")
            if kind == b"dref":
                break
            offset, end = offset + 8, offset + size + grown
        else:
            offset += size
    path.write_bytes(data)


def _external_track(folder: Path) -> Path:
    """A silent QuickTime file whose samples are said to live in a neighbouring tone."""
    _tone(folder / "neighbour.m4a", fmt="mov", codec="pcm_s16le")
    upload = folder / "upload.m4a"
    _encode_silence(str(upload), 3, fmt="mov", codec="pcm_s16le", rate=16000)
    _point_track_at(upload, "neighbour.m4a")
    return upload


def test_an_mp4_data_reference_to_another_file_is_not_followed(tmp_path: Path) -> None:
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    upload = _external_track(tmp_path)
    if sys.platform != "win32":
        # FFmpeg on Windows does not follow this relative reference; the Space runs on Linux.
        # The fixture works: with the lock opened, the neighbour's tone is heard.
        with av.open(str(upload), options={"enable_drefs": "1"}) as container:
            frames = list(container.decode(audio=0))
        heard = np.concatenate([frame.to_ndarray().reshape(-1) for frame in frames])
        assert np.abs(heard).max() > 1000

    assert V.DEMUXER_OPTIONS["mov"]["enable_drefs"] == "0"
    audio = V.decode_upload(upload)

    assert not audio.any()
    assert V.check_decoded_duration(upload)[0] is False


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="FFmpeg on Windows does not follow the relative data reference, so no open is attempted",
)
def test_a_demuxer_that_tries_to_open_another_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The second lock, tried with the first one deliberately opened.
    upload = _external_track(tmp_path)
    monkeypatch.setitem(V.DEMUXER_OPTIONS, "mov", {"enable_drefs": "1"})

    with pytest.raises(PermissionError):
        V.decode_upload(upload)
    assert V.decoded_seconds_up_to_limit(upload) is None


def test_the_io_guard_refuses_any_other_file_on_every_platform() -> None:
    with pytest.raises(PermissionError):
        V._refuse_other_files("neighbour.m4a", 0, {})


def test_every_media_open_goes_through_the_one_guarded_place() -> None:
    def calls(source: str, owner: str, name: str) -> list[ast.Call]:
        return [
            node for node in ast.walk(ast.parse((SPACE / source).read_text(encoding="utf-8")))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == name and isinstance(node.func.value, ast.Name) and node.func.value.id == owner
        ]

    (only,) = calls("validation.py", "av", "open")
    assert {"format", "io_open"} <= {keyword.arg for keyword in only.keywords}
    assert calls("app.py", "av", "open") == []
    assert set(V.DEMUXER_OPTIONS) == {"wav", "flac", "mp3", "ogg", "mov", "matroska"}
    (transcribe,) = calls("app.py", "model", "transcribe")
    first = transcribe.args[0]
    assert isinstance(first, ast.Call) and isinstance(first.func, ast.Name) and first.func.id == "decode_upload"
    # With `format` or a length bound, gradio decodes the upload itself before `app.py` sees it.
    (audio,) = calls("app.py", "gr", "Audio")
    assert not {"format", "min_length", "max_length"} & {keyword.arg for keyword in audio.keywords}
