"""The pure model registry and ``ensure_model`` (#929): fake caches, no network."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

import yazses.cli as cli
from yazses.models import registry as reg

runner = CliRunner()


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    d = {k: tmp_path / k for k in ("hf", "slm", "tts", "diar", "gaze")}
    for p in d.values():
        p.mkdir()
    # The config the registry and the CLI read: a file in tmp_path, absent unless a test
    # writes it, so no test here sees the developer's own config.
    d["config"] = tmp_path / "config.toml"
    platform = SimpleNamespace(
        paths=SimpleNamespace(config_file=d["config"], data_dir=tmp_path / "data")
    )
    monkeypatch.setattr("yazses.platform.get_platform", lambda: platform)
    monkeypatch.setattr(cli, "_daemon_needs_restart_for_model", lambda name: False)
    real = reg.build_registry

    def build(**overrides):
        injected = {
            "hf_cache": d["hf"], "slm_dir": d["slm"], "tts_dir": d["tts"],
            "diarization_dir": d["diar"], "gaze_dir": d["gaze"],
        }
        return real(**{**injected, **overrides})

    monkeypatch.setattr(reg, "build_registry", build)
    monkeypatch.setattr("yazses.stt.download.hub_cache_dir", lambda: d["hf"])
    return d


def _stt_dir(hf: Path, repo: str) -> Path:
    p = hf / ("models--" + repo.replace("/", "--"))
    (p / "snapshots" / "x").mkdir(parents=True)
    (p / "snapshots" / "x" / "model.bin").write_bytes(b"x" * 2048)
    (p / "snapshots" / "x" / "vocabulary.txt").write_bytes(b"")
    return p


def test_every_kind_is_listed_and_empty_cache_is_missing(dirs):
    entries = reg.build_registry()
    assert {e.kind for e in entries} == set(reg.KINDS)
    by_kind = {e.kind: e for e in entries}
    assert by_kind["vad"].state == "bundled"
    assert all(e.state == "missing" for e in entries if e.kind != "vad")
    assert all(e.owner for e in entries)


def test_present_models_report_state_and_bytes(dirs):
    _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    (dirs["tts"] / "kokoro-v1.0.onnx").write_bytes(b"a" * 10)
    (dirs["tts"] / "voices-v1.0.bin").write_bytes(b"b" * 5)
    (dirs["gaze"] / "face_landmarker.task").write_bytes(b"g" * 7)
    e = {x.id: x for x in reg.build_registry()}
    assert e["stt:base.en"].present and e["stt:base.en"].disk_bytes == 2048
    assert e["stt:base"].state == "missing"
    assert e["tts:kokoro"].disk_bytes == 15
    assert e["gaze:face-landmarker"].state == "present"
    assert e["diarization:sherpa"].state == "missing"


def test_one_of_two_files_is_not_present(dirs):
    (dirs["tts"] / "kokoro-v1.0.onnx").write_bytes(b"a")
    assert {x.id: x for x in reg.build_registry()}["tts:kokoro"].state == "missing"


def test_slm_truncated_file_is_not_present(dirs):
    from yazses.commands.model_manager import REGISTRY

    (dirs["slm"] / REGISTRY["qwen2.5-0.5b"].filename).write_bytes(b"tiny")
    assert {e.id: e for e in reg.build_registry()}["slm:qwen2.5-0.5b"].state == "missing"


def test_a_distil_checkpoint_does_not_make_its_suffix_namesake_present(dirs):
    _stt_dir(dirs["hf"], "Systran/faster-distil-whisper-small.en")
    e = {x.id: x for x in reg.build_registry()}
    assert e["stt:distil-small.en"].present
    assert e["stt:small.en"].state == "missing"


def test_find_entry_accepts_kind_prefix_or_unambiguous_bare_name(dirs):
    entries = reg.build_registry()
    found = reg.find_entry(entries, "stt:base.en")
    assert found is not None and found.id == "stt:base.en"
    found = reg.find_entry(entries, "kokoro")
    assert found is not None and found.id == "tts:kokoro"
    assert reg.find_entry(entries, "nope") is None


def test_disk_usage_counts_shared_cache_once(dirs):
    _stt_dir(dirs["hf"], "Systran/faster-whisper-large-v3")  # large and large-v3 share it
    usage = reg.disk_usage(reg.build_registry())
    assert usage["stt"] == 2048
    assert set(usage) == set(reg.KINDS)


def _ensure(policy, cached, calls, **kw):
    def dl(name):
        calls.append(name)
        return Path("/m") / name

    return reg.ensure_model("stt", "base.en", policy, is_cached=lambda n: cached, download=dl, **kw)


@pytest.mark.parametrize("policy", reg.POLICIES)
def test_cached_is_ready_under_every_policy_and_never_downloads(policy):
    calls: list[str] = []
    r = _ensure(policy, True, calls)
    assert r.status == "ready" and r.ok and not calls


def test_auto_downloads_when_missing():
    calls: list[str] = []
    r = _ensure("auto", False, calls)
    assert r.status == "downloaded" and r.ok and calls == ["base.en"]


def test_auto_reports_a_failed_download():
    def boom(name):
        raise OSError("blocked")

    r = reg.ensure_model("stt", "base.en", "auto", is_cached=lambda n: False, download=boom)
    assert r.status == "failed" and "blocked" in r.message and not r.ok


def test_ask_names_what_is_missing_and_size_without_downloading():
    calls: list[str] = []
    r = _ensure("ask", False, calls, size_mb=141)
    assert r.status == "missing" and not calls
    assert "base.en" in r.message and "141 MB" in r.message


def test_never_names_the_manual_route_without_downloading():
    calls: list[str] = []
    r = _ensure("never", False, calls, manual_hint="https://huggingface.co/x")
    assert r.status == "missing" and not calls and "https://huggingface.co/x" in r.message


def test_a_failed_download_can_be_reraised_unchanged():
    boom = OSError("blocked")

    def dl(name):
        raise boom

    r = reg.ensure_model("tts", "kokoro", "auto", is_cached=lambda n: False, download=dl)
    assert r.error is boom
    with pytest.raises(OSError) as caught:
        r.raise_for_failure()
    assert caught.value is boom


@pytest.mark.parametrize(("policy", "cached"), [("auto", True), ("auto", False), ("ask", False),
                                                ("never", False)])
def test_only_a_failure_raises(policy, cached):
    _ensure(policy, cached, []).raise_for_failure()


def _missing(kind, name, **kw):
    r = reg.ensure_model(
        kind, name, "ask", is_cached=lambda n: False,
        download=lambda n: pytest.fail("ask must not download"), **kw,
    )
    assert r.status == "missing"
    return r.message


@pytest.mark.parametrize(
    ("kind", "name", "command"),
    [
        ("stt", "base.en", "yazses model download base.en"),
        ("slm", "qwen2.5-0.5b", "yazses model download qwen2.5-0.5b"),
        ("diarization", "sherpa", "yazses transcribe --download-models"),
    ],
)
def test_ask_names_the_command_that_fetches_this_kind(kind, name, command):
    assert command in _missing(kind, name)


@pytest.mark.parametrize(
    ("kind", "name"),
    [("tts", "kokoro"), ("gaze", "face-landmarker"), ("stt", "someorg/some-ct2-model")],
)
def test_ask_never_names_a_command_that_cannot_fetch_the_model(kind, name):
    message = _missing(kind, name, manual_hint="https://example.invalid/m")
    assert "yazses model download" not in message
    assert "https://example.invalid/m" in message


# --- the first adopter: the Read-Back voice ----------------------------------------------


@pytest.fixture
def kokoro(tmp_path, monkeypatch):
    """`_resolve_models` on a backend whose heavy `__init__` never ran."""
    from yazses.tts.kokoro import KokoroTtsBackend

    paths = (tmp_path / "model.onnx", tmp_path / "voices.bin")
    monkeypatch.setattr("yazses.tts.download.model_paths", lambda: paths)
    backend = object.__new__(KokoroTtsBackend)
    backend._config = SimpleNamespace(model_path="", voices_path="")
    return backend, paths


@pytest.mark.parametrize("present", [0, 1])
def test_the_voice_is_fetched_when_either_file_is_missing(kokoro, monkeypatch, present):
    backend, paths = kokoro
    for p in paths[:present]:
        p.write_bytes(b"x")
    calls: list[int] = []
    monkeypatch.setattr("yazses.tts.download.download_models", lambda **kw: calls.append(1))
    assert backend._resolve_models() == (str(paths[0]), str(paths[1]))
    assert calls == [1]


def test_a_cached_voice_is_never_refetched(kokoro, monkeypatch):
    backend, paths = kokoro
    for p in paths:
        p.write_bytes(b"x")
    monkeypatch.setattr(
        "yazses.tts.download.download_models", lambda **kw: pytest.fail("must not download")
    )
    assert backend._resolve_models() == (str(paths[0]), str(paths[1]))


def test_a_blocked_voice_download_still_raises_its_own_error(kokoro, monkeypatch):
    backend, _ = kokoro

    def blocked(**kw):
        raise OSError("blocked by firewall")

    monkeypatch.setattr("yazses.tts.download.download_models", blocked)
    with pytest.raises(OSError, match="blocked by firewall"):
        backend._resolve_models()


def test_bad_kind_and_policy_are_rejected():
    with pytest.raises(ValueError):
        reg.ensure_model("zzz", "a", "auto", is_cached=lambda n: True, download=lambda n: None)
    with pytest.raises(ValueError):
        reg.ensure_model("stt", "a", "sometimes", is_cached=lambda n: True, download=lambda n: None)


def test_registry_import_pulls_in_no_network_or_heavy_module():
    code = (
        "import sys, yazses.models.registry;"
        "bad=[m for m in ('urllib.request','requests','httpx','huggingface_hub',"
        "'faster_whisper') if m in sys.modules];"
        "print(bad)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


# --- CLI ---------------------------------------------------------------------------------


def test_cli_list_shows_every_kind(dirs):
    r = runner.invoke(cli.app, ["model", "list"], env={"COLUMNS": "200"})
    assert r.exit_code == 0, r.output
    for needle in ("Speech-to-text", "Voice activity", "Intent routing", "Read-Back", "diarization", "Gaze"):
        assert needle in r.output
    assert "silero" in r.output and "kokoro" in r.output and "base.en" in r.output


def test_cli_remove_deletes_a_cached_stt_model(dirs):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    r = runner.invoke(cli.app, ["model", "remove", "stt:base.en", "--yes"])
    assert r.exit_code == 0, r.output
    assert not folder.exists()


def test_cli_remove_asks_first_and_keeps_on_no(dirs):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    r = runner.invoke(cli.app, ["model", "remove", "stt:base.en"], input="n\n")
    assert r.exit_code == 0 and folder.exists()


def test_cli_remove_file_models_and_edge_cases(dirs):
    f = dirs["gaze"] / "face_landmarker.task"
    f.write_bytes(b"g")
    assert runner.invoke(cli.app, ["model", "remove", "gaze:face-landmarker", "-y"]).exit_code == 0
    assert not f.exists()
    r = runner.invoke(cli.app, ["model", "remove", "gaze:face-landmarker", "-y"])
    assert r.exit_code == 0 and "not downloaded" in r.output
    assert runner.invoke(cli.app, ["model", "remove", "vad:silero", "-y"]).exit_code == 1
    assert runner.invoke(cli.app, ["model", "remove", "nonsense", "-y"]).exit_code == 1


def test_cli_disk_reports_per_kind_and_total(dirs):
    _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    r = runner.invoke(cli.app, ["model", "disk"])
    assert r.exit_code == 0, r.output
    assert "stt" in r.output and "total" in r.output and "1 downloaded" in r.output


# --- remove never deletes what the user pointed YazSes at --------------------------------


def _configure(dirs, section: str, key: str, value: Path | str) -> None:
    # A TOML literal string: a Windows path keeps its backslashes.
    dirs["config"].write_text(f"[{section}]\n{key} = '{value}'\n", encoding="utf-8")


def _link(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):  # Windows without the symlink privilege
        pytest.skip("this machine cannot create symbolic links")


def _remove(ident: str):
    return runner.invoke(cli.app, ["model", "remove", ident, "--yes"])


def _diarization_files(folder: Path) -> list[Path]:
    from yazses.recimport.diarizer import _EMB_MODEL, _SEG_MODEL

    files = [folder / _SEG_MODEL, folder / _EMB_MODEL]
    for f in files:
        f.write_bytes(b"m" * 64)
    return files


def _slm_file(folder: Path) -> Path:
    from yazses.commands.model_manager import MIN_SIZE_FRACTION, REGISTRY

    info = REGISTRY["qwen2.5-0.5b"]
    f = folder / info.filename
    with open(f, "wb") as out:  # sparse: a plausible size that uses no disk
        out.truncate(int(info.size_mb * 1024 * 1024 * MIN_SIZE_FRACTION) + 1)
    return f


def _assert_kept(result, files, *needles: str) -> None:
    assert all(f.exists() for f in files), result.output
    assert result.exit_code == 1, result.output
    assert "Nothing was deleted" in result.output, result.output
    for needle in needles:
        assert needle in result.output, result.output


def test_remove_keeps_files_in_a_configured_model_dir(dirs, tmp_path, monkeypatch):
    mine = tmp_path / "my-models"
    mine.mkdir()
    files = _diarization_files(mine)
    _configure(dirs, "recimport", "model_dir", mine)
    build = reg.build_registry
    # As the CLI runs it: the diarization directory comes from the config, not injected.
    monkeypatch.setattr(reg, "build_registry", lambda: build(diarization_dir=None))
    _assert_kept(_remove("diarization:sherpa"), files, "[recimport] model_dir")


@pytest.mark.parametrize("section", ["recimport", "meeting"])
def test_remove_keeps_diarization_files_any_model_dir_names(dirs, section):
    files = _diarization_files(dirs["diar"])
    _configure(dirs, section, "model_dir", dirs["diar"])
    _assert_kept(_remove("diarization:sherpa"), files, f"[{section}] model_dir")


@pytest.mark.parametrize(
    ("section", "key"),
    [("commands", "slm_model_path"), ("agent", "slm_model_path"), ("predict", "model_path"),
     ("meeting", "notes_model")],
)
def test_remove_keeps_a_configured_gguf(dirs, section, key):
    f = _slm_file(dirs["slm"])
    _configure(dirs, section, key, f)
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], f"[{section}] {key}")


@pytest.mark.parametrize(("key", "which"), [("model_path", 0), ("voices_path", 1)])
def test_remove_keeps_both_voice_files_when_one_is_configured(dirs, key, which):
    files = [dirs["tts"] / "kokoro-v1.0.onnx", dirs["tts"] / "voices-v1.0.bin"]
    for f in files:
        f.write_bytes(b"v")
    _configure(dirs, "tts", key, files[which])
    _assert_kept(_remove("tts:kokoro"), files, f"[tts] {key}")


@pytest.mark.parametrize("section", ["gaze", "facegesture"])
def test_remove_keeps_a_configured_face_model(dirs, section):
    f = dirs["gaze"] / "face_landmarker.task"
    f.write_bytes(b"g")
    _configure(dirs, section, "model_path", f)
    _assert_kept(_remove("gaze:face-landmarker"), [f], f"[{section}] model_path")


@pytest.mark.parametrize("inside", ["", "snapshots/x", "snapshots/x/model.bin"])
def test_remove_keeps_a_speech_model_that_config_points_into(dirs, inside):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    _configure(dirs, "stt", "model", folder / inside)
    _assert_kept(_remove("stt:base.en"), [folder / "snapshots/x/model.bin"], "[stt] model")


def test_remove_keeps_a_configured_path_written_relative_to_here(dirs, monkeypatch):
    f = _slm_file(dirs["slm"])
    monkeypatch.chdir(dirs["slm"])
    _configure(dirs, "commands", "slm_model_path", f.name)
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "[commands] slm_model_path")


def test_remove_keeps_a_file_config_reaches_through_a_link(dirs, tmp_path):
    f = _slm_file(dirs["slm"])
    alias = tmp_path / "router.gguf"
    _link(alias, f)
    _configure(dirs, "commands", "slm_model_path", alias)
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "[commands] slm_model_path")


def test_remove_keeps_a_link_inside_a_configured_folder(dirs, tmp_path):
    mine = tmp_path / "mine"
    mine.mkdir()
    (mine / "real").write_bytes(b"g")
    link = dirs["gaze"] / "face_landmarker.task"
    _link(link, mine / "real")
    _configure(dirs, "gaze", "model_path", link)
    _assert_kept(_remove("gaze:face-landmarker"), [link, mine / "real"], "[gaze] model_path")


def test_remove_deletes_nothing_when_the_config_cannot_be_read(dirs):
    f = _slm_file(dirs["slm"])
    dirs["config"].write_text(f"[commands\nslm_model_path = '{f}'\n", encoding="utf-8")
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "could not be read")
    r = runner.invoke(cli.app, ["model", "list"])
    assert r.exit_code == 0, r.output  # a broken config must not break a listing


@pytest.mark.parametrize(
    "config",
    [
        "",
        "[stt]\nmodel = 'base.en'\n",
        "[stt]\nmodel = 'Systran/faster-whisper-base.en'\n",  # a hub id, not a path
        "[commands]\nslm_model_path = '/nowhere/else.gguf'\n[recimport]\nmodel_dir = '/nowhere'\n",
    ],
)
def test_an_unrelated_config_does_not_block_removal(dirs, config):
    f = dirs["gaze"] / "face_landmarker.task"
    f.write_bytes(b"g")
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    dirs["config"].write_text(config, encoding="utf-8")
    assert _remove("gaze:face-landmarker").exit_code == 0 and not f.exists()
    assert _remove("stt:base.en").exit_code == 0 and not folder.exists()


def test_remove_leaves_a_shared_folder_behind_a_linked_model_dir(dirs, tmp_path):
    shared = tmp_path / "shared-onnx"
    shared.mkdir()
    files = _diarization_files(shared)
    dirs["diar"].rmdir()
    _link(dirs["diar"], shared)
    _assert_kept(_remove("diarization:sherpa"), files, "symbolic link")


def test_remove_leaves_a_linked_model_file_and_its_target(dirs, tmp_path):
    target = tmp_path / "theirs.task"
    target.write_bytes(b"g")
    link = dirs["gaze"] / "face_landmarker.task"
    _link(link, target)
    _assert_kept(_remove("gaze:face-landmarker"), [link, target], "symbolic link")


def test_remove_leaves_a_linked_speech_model_folder(dirs, tmp_path):
    elsewhere = _stt_dir(tmp_path / "other-disk", "Systran/faster-whisper-base.en")
    link = dirs["hf"] / elsewhere.name
    _link(link, elsewhere)
    _assert_kept(_remove("stt:base.en"), [link, elsewhere / "snapshots/x/model.bin"],
                 "symbolic link")


def test_a_linked_cache_root_is_still_removable(dirs, tmp_path):
    real_hub = tmp_path / "big-disk-hub"
    real_hub.mkdir()
    folder = _stt_dir(real_hub, "Systran/faster-whisper-base.en")
    dirs["hf"].rmdir()
    _link(dirs["hf"], real_hub)
    r = _remove("stt:base.en")
    assert r.exit_code == 0 and not folder.exists() and real_hub.exists(), r.output


def test_remove_never_follows_a_link_out_of_the_model_folder(dirs, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"k" * 500)
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    _link(folder / "snapshots" / "x" / "file-link", outside / "keep")
    _link(folder / "dir-link", outside)
    entry = reg.find_entry(reg.build_registry(), "stt:base.en")
    assert entry is not None and entry.disk_bytes == 2048  # what removal would free
    assert _remove("stt:base.en").exit_code == 0
    assert not folder.exists() and (outside / "keep").exists()


@pytest.mark.parametrize(
    "spelling", ["~/slm/{name}", "$YZ_MODELS/{name}", "${{YZ_MODELS}}/{name}"]
)
def test_remove_keeps_a_configured_path_written_with_a_home_or_variable(
    dirs, monkeypatch, spelling
):
    f = _slm_file(dirs["slm"])
    for var in ("HOME", "USERPROFILE"):  # what `~` reads on POSIX and on Windows
        monkeypatch.setenv(var, str(dirs["slm"].parent))
    monkeypatch.setenv("YZ_MODELS", str(dirs["slm"]))
    _configure(dirs, "commands", "slm_model_path", spelling.format(name=f.name))
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "[commands] slm_model_path")


@pytest.mark.parametrize("relative", ["{name}", "slm/{name}", "./slm/{name}", "../slm/{name}"])
def test_remove_keeps_a_model_path_relative_to_another_directory(
    dirs, tmp_path, monkeypatch, relative
):
    """The daemon resolves a relative path from its own working directory, not this one."""
    f = _slm_file(dirs["slm"])
    elsewhere = tmp_path / "a" / "b"
    elsewhere.mkdir(parents=True)
    monkeypatch.chdir(elsewhere)
    _configure(dirs, "commands", "slm_model_path", relative.format(name=f.name))
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "[commands] slm_model_path")


@pytest.mark.parametrize(
    "relative",
    [
        "hf/models--Systran--faster-whisper-base.en/snapshots/x",  # from above the cache
        "models--Systran--faster-whisper-base.en/snapshots/x",  # from inside the cache
    ],
)
def test_remove_keeps_a_speech_model_a_relative_path_points_into(
    dirs, tmp_path, monkeypatch, relative
):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    _configure(dirs, "stt", "model", relative)
    _assert_kept(_remove("stt:base.en"), [folder / "snapshots/x/model.bin"], "[stt] model")


@pytest.mark.skipif(sys.platform == "win32", reason="Windows drops a trailing space in a name")
def test_remove_keeps_a_configured_folder_whose_name_ends_in_a_space(
    dirs, tmp_path, monkeypatch
):
    mine = tmp_path / "my models "
    mine.mkdir()
    files = _diarization_files(mine)
    _configure(dirs, "recimport", "model_dir", mine)
    build = reg.build_registry
    monkeypatch.setattr(reg, "build_registry", lambda: build(diarization_dir=None))
    _assert_kept(_remove("diarization:sherpa"), files, "[recimport] model_dir")


def test_remove_never_deletes_a_path_another_setting_names(dirs):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    notes = folder / "my-meetings"
    notes.mkdir()
    (notes / "transcript.md").write_text("mine", encoding="utf-8")
    _configure(dirs, "meeting", "output_dir", notes)
    _assert_kept(_remove("stt:base.en"), [notes / "transcript.md"], "[meeting] output_dir")


def test_another_setting_naming_a_parent_folder_does_not_block_removal(dirs, tmp_path):
    f = dirs["gaze"] / "face_landmarker.task"
    f.write_bytes(b"g")
    _configure(dirs, "meeting", "output_dir", tmp_path)  # holds every model, deletes none
    r = _remove("gaze:face-landmarker")
    assert r.exit_code == 0 and not f.exists() and tmp_path.exists(), r.output


def test_every_model_of_a_default_install_is_removable(dirs, tmp_path, monkeypatch):
    from yazses.config import Config

    monkeypatch.chdir(tmp_path)
    assert reg.configured_paths(Config()) == ()
    _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    _slm_file(dirs["slm"])
    for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
        (dirs["tts"] / name).write_bytes(b"v")
    _diarization_files(dirs["diar"])
    (dirs["gaze"] / "face_landmarker.task").write_bytes(b"g")
    have = [e for e in reg.build_registry() if e.paths]
    assert {e.kind for e in have} == set(reg.KINDS) - {"vad"}
    assert [e.keep_reason for e in have] == [""] * len(have)


def test_model_settings_in_nested_sections_are_found_and_names_are_skipped(
    tmp_path, monkeypatch
):
    from yazses.config import Config

    monkeypatch.chdir(tmp_path)
    config = Config()
    config.filters.disfluency.llm_model = str(tmp_path / "x.gguf")
    config.stt.model = "large-v3"
    config.tts.model_path = "~/voice.onnx"
    found = {p.key: (p.path, p.is_model) for p in reg.configured_paths(config)}
    assert found == {
        "[filters.disfluency] llm_model": (tmp_path / "x.gguf", True),
        "[tts] model_path": (Path("~/voice.onnx").expanduser(), True),
    }


def test_remove_deletes_nothing_when_the_config_is_a_dangling_link(dirs, tmp_path):
    f = _slm_file(dirs["slm"])
    _link(dirs["config"], tmp_path / "dotfiles-moved" / "config.toml")
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "could not be read")


def test_a_nul_byte_in_a_setting_does_not_break_the_listing(dirs):
    dirs["config"].write_text('[tts]\nmodel_path = "/x\\u0000y"\n', encoding="utf-8")
    (dirs["gaze"] / "face_landmarker.task").write_bytes(b"g")
    r = runner.invoke(cli.app, ["model", "list"])
    assert r.exit_code == 0, r.output


def test_remove_entry_itself_refuses_a_kept_model(dirs):
    f = _slm_file(dirs["slm"])
    _configure(dirs, "commands", "slm_model_path", f)
    entry = reg.find_entry(reg.build_registry(), "slm:qwen2.5-0.5b")
    assert entry is not None
    with pytest.raises(reg.KeptModelError):
        reg.remove_entry(entry)
    assert f.exists()


# --- an interrupted speech-model download -------------------------------------------------


def _partial_dir(hf: Path, repo: str, size: int = 3 * 1024 * 1024) -> Path:
    p = hf / ("models--" + repo.replace("/", "--"))
    (p / "blobs").mkdir(parents=True)
    (p / "blobs" / "abc.1234abcd.incomplete").write_bytes(b"x" * size)
    (p / "refs").mkdir()
    (p / "refs" / "main").write_text("deadbeef", encoding="utf-8")
    return p


def test_an_interrupted_download_is_counted_and_named(dirs):
    _partial_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    entries = reg.build_registry()
    assert reg.disk_usage(entries)["stt"] == 3 * 1024 * 1024 + len("deadbeef")
    entry = reg.find_entry(entries, "stt:base.en")
    assert entry is not None and entry.state == "partial" and not entry.present
    r = runner.invoke(cli.app, ["model", "disk"])
    assert "3.0 MB" in r.output and "1 incomplete" in r.output, r.output
    r = runner.invoke(cli.app, ["model", "list"], env={"COLUMNS": "200"})
    assert "incomplete download, 3.0 MB" in r.output, r.output


def test_an_interrupted_download_shared_by_two_names_is_counted_once(dirs):
    _partial_dir(dirs["hf"], "Systran/faster-whisper-large-v3", size=100)
    assert reg.disk_usage(reg.build_registry())["stt"] == 100 + len("deadbeef")


def test_a_same_named_folder_here_does_not_make_a_download_look_complete(
    dirs, tmp_path, monkeypatch
):
    _partial_dir(dirs["hf"], "Systran/faster-whisper-base.en", size=10)
    (tmp_path / "cwd" / "base.en").mkdir(parents=True)
    (tmp_path / "cwd" / "tiny").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    entries = {e.id: e for e in reg.build_registry()}
    assert entries["stt:base.en"].state == "partial"
    assert entries["stt:tiny"].state == "missing" and entries["stt:tiny"].paths == ()


def test_remove_deletes_an_interrupted_download_and_nothing_beside_it(dirs):
    folder = _partial_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    other = _partial_dir(dirs["hf"], "someorg/another-apps-model", size=10)
    lock = dirs["hf"] / ".locks" / folder.name / "abc.lock"
    lock.parent.mkdir(parents=True)
    lock.write_bytes(b"")
    r = runner.invoke(cli.app, ["model", "remove", "stt:base.en"], input="y\n")
    assert r.exit_code == 0, r.output
    assert not folder.exists(), r.output
    assert "incomplete" in r.output and "3 MB" in r.output
    assert other.exists() and lock.exists()


def test_an_interrupted_download_that_config_points_into_is_kept(dirs):
    folder = _partial_dir(dirs["hf"], "Systran/faster-whisper-base.en", size=10)
    _configure(dirs, "stt", "model", folder)
    _assert_kept(_remove("stt:base.en"), [folder / "refs" / "main"], "[stt] model")


def _cut_off_dir(hf: Path, *files: str) -> Path:
    """An interrupted download as huggingface_hub usually leaves it: it creates
    ``snapshots/<commit>/`` before it fetches a file's bytes."""
    p = _partial_dir(hf, "Systran/faster-whisper-base.en", size=10)
    snapshot = p / "snapshots" / "deadbeef"
    snapshot.mkdir(parents=True)
    for name in files:
        (snapshot / name).write_bytes(b"s")
    return p


@pytest.mark.parametrize(
    "files",
    [
        (),
        ("config.json", "tokenizer.json", "vocabulary.txt"),  # the weights come last
        ("config.json", "model.bin"),
    ],
)
def test_a_download_cut_off_inside_a_snapshot_is_incomplete(dirs, files):
    _cut_off_dir(dirs["hf"], *files)
    entry = reg.find_entry(reg.build_registry(), "stt:base.en")
    assert entry is not None and entry.state == "partial" and entry.paths
    r = runner.invoke(cli.app, ["model", "list"], env={"COLUMNS": "200"})
    assert "incomplete download" in r.output and "[downloaded" not in r.output, r.output


def test_a_weights_link_that_leads_nowhere_is_incomplete(dirs):
    folder = _cut_off_dir(dirs["hf"], "vocabulary.txt")
    _link(folder / "snapshots" / "deadbeef" / "model.bin", folder / "blobs" / "not-there")
    entry = reg.find_entry(reg.build_registry(), "stt:base.en")
    assert entry is not None and entry.state == "partial"


@pytest.mark.parametrize("vocabulary", ["vocabulary.txt", "vocabulary.json"])
def test_a_complete_model_beside_a_stale_download_stays_downloaded(dirs, vocabulary):
    folder = _cut_off_dir(dirs["hf"])  # an empty snapshot and a stale *.incomplete
    complete = folder / "snapshots" / "feedface"
    complete.mkdir()
    for name in ("model.bin", vocabulary):
        (complete / name).write_bytes(b"s")
    entry = reg.find_entry(reg.build_registry(), "stt:base.en")
    assert entry is not None and entry.state == "present"


# --- sizes -------------------------------------------------------------------------------


def test_a_snapshot_link_is_not_counted_twice(dirs):
    folder = dirs["hf"] / "models--Systran--faster-whisper-base.en"
    (folder / "blobs").mkdir(parents=True)
    (folder / "blobs" / "abc").write_bytes(b"x" * 4096)
    (folder / "snapshots" / "x").mkdir(parents=True)
    _link(folder / "snapshots" / "x" / "model.bin", folder / "blobs" / "abc")
    (folder / "snapshots" / "x" / "vocabulary.txt").write_bytes(b"")
    entry = reg.find_entry(reg.build_registry(), "stt:base.en")
    assert entry is not None and entry.present and entry.disk_bytes == 4096


def test_cli_list_shows_the_size_of_every_downloaded_model(dirs):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    (folder / "snapshots" / "x" / "model.bin").write_bytes(b"x" * (3 * 1024 * 1024))
    (dirs["gaze"] / "face_landmarker.task").write_bytes(b"g" * (2 * 1024 * 1024))
    r = runner.invoke(cli.app, ["model", "list"], env={"COLUMNS": "200"})
    rows = {line.split()[0]: line for line in r.output.splitlines() if "[downloaded" in line}
    assert "3.0 MB" in rows["base.en"], r.output
    assert "2.0 MB" in rows["face-landmarker"], r.output


# --- paths the daemon reads another way than this command does ----------------------------


def _home(monkeypatch, path: Path) -> None:
    for var in ("HOME", "USERPROFILE"):  # what `~` reads on POSIX and on Windows
        monkeypatch.setenv(var, str(path))


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("commands", "slm_model_path", "router.gguf"),
        ("commands", "slm_model_path", "links/router.gguf"),
        ("filters.disfluency", "llm_model", "my-router"),  # not written like a path
    ],
)
def test_remove_keeps_a_model_that_a_relative_link_in_home_leads_to(
    dirs, tmp_path, monkeypatch, section, key, value
):
    f = _slm_file(dirs["slm"])
    home = tmp_path / "home"
    (home / value).parent.mkdir(parents=True)
    _link(home / value, f)
    _home(monkeypatch, home)
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path / "elsewhere")
    _configure(dirs, section, key, value)
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], f"[{section}] {key}")


@pytest.mark.parametrize("target", ["snapshots/x/model.bin", "snapshots/x", ""])
def test_remove_keeps_a_speech_model_a_configured_folder_links_into(dirs, tmp_path, target):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    mine = tmp_path / "mymodel"
    mine.mkdir()
    _link(mine / "model.bin", folder / target)
    _configure(dirs, "stt", "model", mine)
    _assert_kept(_remove("stt:base.en"), [folder / "snapshots/x/model.bin"], "[stt] model")


def test_links_in_a_configured_folder_that_lead_elsewhere_block_nothing(dirs, tmp_path):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    mine = tmp_path / "mymodel"
    mine.mkdir()
    (tmp_path / "theirs.bin").write_bytes(b"t")
    _link(mine / "model.bin", tmp_path / "theirs.bin")
    _link(mine / "loop", mine)
    _link(mine / "parent", tmp_path)  # leads back to the cache; not followed further
    _link(mine / "dangling", tmp_path / "gone")
    (mine / "circle").symlink_to(mine / "circle")
    _configure(dirs, "stt", "model", mine)
    r = _remove("stt:base.en")
    assert r.exit_code == 0 and not folder.exists() and mine.exists(), r.output


_needs_permissions = pytest.mark.skipif(
    sys.platform == "win32" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs a user that file permissions apply to",
)


@pytest.fixture
def locked(tmp_path):
    """A folder nobody may list or search, restored afterwards."""
    folder = tmp_path / "locked"
    (folder / "models").mkdir(parents=True)
    folder.chmod(0)
    yield folder
    folder.chmod(0o700)


@_needs_permissions
def test_remove_deletes_nothing_when_a_configured_model_folder_cannot_be_listed(dirs, locked):
    folder = _stt_dir(dirs["hf"], "Systran/faster-whisper-base.en")
    _configure(dirs, "stt", "model", locked / "models")
    _assert_kept(
        _remove("stt:base.en"), [folder / "snapshots/x/model.bin"], "[stt] model",
        "could not be read",
    )


@pytest.mark.parametrize("below", ["config.toml", "yazses/config.toml"])
def test_remove_deletes_nothing_when_the_config_folder_is_a_dangling_link(
    dirs, tmp_path, monkeypatch, below
):
    f = _slm_file(dirs["slm"])
    link = tmp_path / "dot-config"
    try:
        link.symlink_to(tmp_path / "dotfiles-moved", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this machine cannot create symbolic links")
    from yazses.platform import get_platform

    monkeypatch.setattr(get_platform().paths, "config_file", link / below)
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "could not be read")


@_needs_permissions
def test_a_config_that_cannot_be_looked_at_is_not_a_missing_one(
    dirs, locked, monkeypatch
):
    """Python 3.14's ``Path`` tests answer False, not an error, for a locked folder."""
    from yazses.platform import get_platform

    f = _slm_file(dirs["slm"])
    monkeypatch.setattr(get_platform().paths, "config_file", locked / "config.toml")
    monkeypatch.setattr(Path, "exists", lambda self, **kw: os.path.exists(self))
    monkeypatch.setattr(Path, "is_symlink", lambda self: os.path.islink(self))
    _assert_kept(_remove("slm:qwen2.5-0.5b"), [f], "could not be read")


def _from_config(monkeypatch) -> None:
    """As the CLI runs it: the diarization directory comes from the config, not injected."""
    build = reg.build_registry
    monkeypatch.setattr(reg, "build_registry", lambda: build(diarization_dir=None))


@pytest.mark.parametrize("command", [["list"], ["disk"], ["remove", "diarization:sherpa", "-y"]])
def test_an_unknown_home_in_model_dir_neither_crashes_nor_deletes(
    dirs, tmp_path, monkeypatch, command
):
    default = tmp_path / "data" / "diarization"
    default.mkdir(parents=True)
    files = _diarization_files(default)
    _configure(dirs, "recimport", "model_dir", "~yz-no-such-user/models")
    _from_config(monkeypatch)
    r = runner.invoke(cli.app, ["model", *command])
    assert r.exit_code == 0, (r.output, r.exception)
    assert all(f.exists() for f in files)


@_needs_permissions
@pytest.mark.parametrize("command", [["list"], ["disk"], ["remove", "diarization:sherpa", "-y"]])
def test_an_unreadable_model_dir_neither_crashes_nor_deletes(
    dirs, locked, monkeypatch, command
):
    f = dirs["gaze"] / "face_landmarker.task"
    f.write_bytes(b"g")
    _configure(dirs, "recimport", "model_dir", locked / "models")
    _from_config(monkeypatch)
    r = runner.invoke(cli.app, ["model", *command])
    assert r.exit_code == 0, (r.output, r.exception)
    _assert_kept(_remove("gaze:face-landmarker"), [f], "[recimport] model_dir")


@pytest.mark.parametrize(
    ("section", "key"), [("commands", "slm_model_path"), ("stt", "model")]
)
@pytest.mark.parametrize("value", ["$YZ_EMPTY", "${YZ_EMPTY}", " $YZ_EMPTY "])
def test_an_empty_variable_does_not_name_the_current_folder(
    dirs, tmp_path, monkeypatch, section, key, value
):
    f = _slm_file(dirs["slm"])
    monkeypatch.setenv("YZ_EMPTY", "")
    _home(monkeypatch, tmp_path)  # holds every model
    monkeypatch.chdir(tmp_path)
    _configure(dirs, section, key, value)
    r = _remove("slm:qwen2.5-0.5b")
    assert r.exit_code == 0 and not f.exists(), r.output
