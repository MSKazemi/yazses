"""scripts/hf_preflight.py: the offline gate in front of every Hugging Face upload.

The validator must reject every class of thing that must never reach the Hub (private
trees, secrets, audio, PDFs, broken links, bad cards, an unapproved destination), must
accept a clean tree, and must be *unable* to publish. Everything runs offline against
fixtures in tmp_path, plus one test against the real tree and manifest.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
def _load(name: str):
    """Load scripts/<name>.py by path, as tests/test_ci_telemetry.py does: the FreeBSD
    leg and the test-dependency guard treat a `sys.path` name import as a missing package."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


pf = _load("hf_preflight")

SPACE_CARD = "---\ntitle: Demo\nsdk: static\n---\n\n# Demo\n"
DATASET_CARD = (
    "---\nlicense: cc-by-4.0\nconfigs:\n  - config_name: default\n    data_files: data/*.csv\n---\n\n# D\n"
)
INDEX = '<!doctype html><html><head><link rel="stylesheet" href="styles.css"></head>' \
        '<body><a href="#top">t</a><h1 id="top">x</h1><img src="assets/a.svg"></body></html>'


# A stand-in for design/hci-huggingface/HF_PROFILE_TEXT.md: the two proposed blocks, then notes.
GOOD_PROFILE = (
    "# Profile\n\n**Status: DRAFT.**\n\n"
    "## 1. Short bio (draft)\n\n"
    "> Maintainer of YazSes, a free voice-dictation program.\n\n"
    "Notes for the owner:\n\n- Internal note, never scanned.\n\n"
    "## 2. About text (draft, first person)\n\n"
    "> I maintain YazSes (https://github.com/example/yazses).\n>\n"
    "> It is free.\n\n"
    "## 3. Table\n\n| a | b |\n|---|---|\n| x | y |\n"
)


def _dest(**over) -> dict:
    base = {
        "repo_id": "acme/showcase",
        "repo_type": "space",
        "url": None,
        "source_dir": "huggingface/showcase",
        "files": ["README.md", "index.html", "styles.css", "assets/"],
        "status": "planned",
        "owner_approved": False,
        "publisher": "acme-showcase",
        "delete_remote_files": False,
        "max_file_bytes": 100_000,
        "required_card_keys": ["title", "sdk"],
    }
    base.update(over)
    return base


def _manifest(**dests: dict) -> dict:
    dests = dests or {"showcase": _dest()}
    return {
        "schema_version": 1,
        "oidc_publisher": {
            "provider": "github-actions", "repository": "acme/repo", "branch": "main",
            "workflow": "huggingface-publish.yml", "environment": "huggingface-publish",
        },
        "destinations": dests,
        "collection": {
            "owner": "acme", "owner_approved": False, "title": "T", "description": "D",
            "items": [{
                "type": "paper", "id": "1234.56789", "status": "planned", "url": None,
                "destination": None, "note": "n", "evidence": "e",
            }],
        },
    }


def _write_tree(root: Path, files: dict[str, str | bytes], base: str = "huggingface/showcase") -> None:
    for rel, content in files.items():
        path = root / base / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")


def _good_files() -> dict[str, str | bytes]:
    return {
        "README.md": SPACE_CARD,
        "index.html": INDEX,
        "styles.css": "body { background: url(assets/a.svg); }",
        "assets/a.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>",
    }


def _run(tmp_path: Path, manifest: dict, files: dict[str, str | bytes] | None = None,
         *argv: str, base: str = "huggingface/showcase", capsys=None,
         profile: str | bytes | None = GOOD_PROFILE):
    """Run main() on a sandbox repo. `profile` is the draft written at PROFILE_DOC; None omits it."""
    root = tmp_path / "repo"
    root.mkdir(parents=True, exist_ok=True)
    _write_tree(root, _good_files() if files is None else files, base)
    if profile is not None:
        _write_tree(root, {pf.PROFILE_DOC: profile}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    code = pf.main(["--manifest", str(mpath), "--root", str(root), "--skip-export-check", *argv])
    err = capsys.readouterr().err if capsys else ""
    return code, err


def _failures(err: str) -> str:
    return "\n".join(line for line in err.splitlines() if line.startswith("FAIL"))


# --- the real manifest and tree -----------------------------------------------------


def test_the_real_manifest_is_valid() -> None:
    manifest = pf.load_manifest(pf.DEFAULT_MANIFEST)
    report = pf.Report()
    pf.validate_schema(manifest, report)
    assert not report.errors, report.errors


def test_every_real_source_path_exists_and_passes_preflight(capsys) -> None:
    """The whole real tree, offline. The benchmark export check is covered separately."""
    code = pf.main(["--skip-export-check"])
    assert code == 0, capsys.readouterr().err


def test_an_approved_destination_is_live_and_has_a_url() -> None:
    """Approval is a deliberate, reviewed edit, and it only makes sense for a page that
    exists: an approved destination must be live with a recorded URL, and the collection
    cannot be approved while any destination it lists is still planned."""
    manifest = pf.load_manifest(pf.DEFAULT_MANIFEST)
    for name, dest in manifest["destinations"].items():
        if dest["owner_approved"] is True:
            assert dest["status"] == "live", name
            assert dest["url"], name
    if manifest["collection"]["owner_approved"] is True:
        for item in manifest["collection"]["items"]:
            if item.get("destination"):
                assert manifest["destinations"][item["destination"]]["status"] == "live", item["id"]


def test_planned_items_and_destinations_carry_no_url() -> None:
    manifest = pf.load_manifest(pf.DEFAULT_MANIFEST)
    for name, dest in manifest["destinations"].items():
        assert (dest["status"] == "planned") == (dest["url"] is None), name
    for item in manifest["collection"]["items"]:
        assert (item["status"] == "planned") == (item["url"] is None), item["id"]


def test_a_clean_fixture_passes(tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), capsys=capsys)
    assert code == 0, err


# --- schema ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("mutation", "needle"),
    [
        (lambda m: m["destinations"]["showcase"].update(delete_remote_files=True), "delete_remote_files"),
        (lambda m: m["destinations"]["showcase"].update(status="maybe"), "status must be"),
        (lambda m: m["destinations"]["showcase"].update(owner_approved="yes"), "owner_approved"),
        (lambda m: m["destinations"]["showcase"].update(repo_id="nonsense"), "repo_id"),
        (lambda m: m["destinations"]["showcase"].update(bogus=1), "unknown keys"),
        (lambda m: m["destinations"]["showcase"].update(url="https://huggingface.co/spaces/acme/showcase"), "planned destination must have url null"),
        (lambda m: m["destinations"]["showcase"].update(source_dir="paper/benchmark"), "must be a subdirectory of huggingface"),
        (lambda m: m["destinations"]["showcase"].update(source_dir="huggingface/profile"), "never uploaded"),
        (lambda m: m["destinations"]["showcase"].update(source_dir="huggingface/design"), "forbidden segment"),
        (lambda m: m["destinations"]["showcase"].update(source_dir="huggingface/../x"), "'..'"),
        (lambda m: m["destinations"]["showcase"].update(files=["../secret.txt"]), "'..'"),
        (lambda m: m["destinations"]["showcase"].update(files=["/etc/passwd"]), "relative POSIX"),
        (lambda m: m["destinations"]["showcase"].update(max_file_bytes=10**9), "max_file_bytes"),
        (lambda m: m["destinations"]["showcase"].update(export_check=["scripts/x.py", "--upload"]), "export_check"),
        (lambda m: m["destinations"]["showcase"].update(audio_fixtures=[{"path": "a.wav", "synthetic": False}]), "synthetic"),
        (lambda m: m["destinations"]["showcase"].update(card_only=True), "card_only"),
        (lambda m: m.update(surprise=1), "unknown top-level key"),
        (lambda m: m["collection"]["items"][0].update(note="x" * 501), "501 characters"),
        (lambda m: m["collection"].update(description="d" * 151), "151 characters"),
        (lambda m: m["collection"]["items"][0].update(url="https://huggingface.co/papers/1234.56789"), "planned item must have url null"),
        (lambda m: m["collection"]["items"].append(copy.deepcopy(m["collection"]["items"][0])), "duplicate item"),
        (lambda m: m["collection"]["items"][0].update(destination="nope"), "not in the manifest"),
    ],
)
def test_schema_rejects(mutation, needle, tmp_path, capsys) -> None:
    manifest = _manifest()
    mutation(manifest)
    code, err = _run(tmp_path, manifest, capsys=capsys)
    assert code == 1
    assert needle in _failures(err), err


def test_a_live_item_needs_the_exact_url_and_evidence() -> None:
    manifest = _manifest()
    manifest["collection"]["items"][0].update(status="live", url="https://example.com/x", evidence="")
    report = pf.Report()
    pf.validate_schema(manifest, report)
    text = "\n".join(report.errors)
    assert "live item's url must be" in text
    assert "needs evidence" in text


def _live_item_errors(note: str, status: str = "live") -> str:
    manifest = _manifest()
    item = manifest["collection"]["items"][0]
    item.update(status=status, note=note)
    if status == "live":
        item.update(url="https://huggingface.co/papers/1234.56789", evidence="e")
    report = pf.Report()
    pf.validate_schema(manifest, report)
    return "\n".join(report.errors)


@pytest.mark.parametrize("note", [
    "Static showcase. Planned: not published yet.",
    "A paper. planned - the Hub returned 404.",
    "Results as CSV (not yet published).",
    "The paper page is not indexed yet.",
    "Demo, not live yet.",
])
def test_a_live_items_note_cannot_still_say_it_is_planned(note) -> None:
    """hf_collection.py --apply sends the note verbatim to the public collection."""
    assert "is live but its note still says" in _live_item_errors(note)


@pytest.mark.parametrize("note", [
    "Static showcase of the YazSes offline dictation project.",
    "Word error rate results, as published in the paper.",
    "Measured on a planned-out corpus split of 200 utterances.",
])
def test_an_ordinary_live_note_passes(note) -> None:
    assert "note still says" not in _live_item_errors(note)


def test_a_planned_items_note_may_say_planned() -> None:
    assert "note still says" not in _live_item_errors("Planned: not published yet.", status="planned")


def test_a_live_item_cannot_point_at_a_planned_destination() -> None:
    dest = _dest()
    manifest = _manifest(showcase=dest)
    manifest["collection"]["items"][0].update(
        type="space", id="acme/showcase", status="live",
        url="https://huggingface.co/spaces/acme/showcase", destination="showcase", evidence="e",
    )
    report = pf.Report()
    pf.validate_schema(manifest, report)
    assert any("destination showcase is planned" in e for e in report.errors), report.errors


def test_duplicate_publishers_and_overlapping_dirs_are_rejected() -> None:
    manifest = _manifest(
        a=_dest(repo_id="acme/a", source_dir="huggingface/x"),
        b=_dest(repo_id="acme/b", source_dir="huggingface/x/y", publisher="acme-showcase"),
    )
    report = pf.Report()
    pf.validate_schema(manifest, report)
    text = "\n".join(report.errors)
    assert "is shared with" in text
    assert "overlap" in text


def test_a_duplicate_json_key_is_rejected(tmp_path) -> None:
    path = tmp_path / "m.json"
    path.write_text('{"a": 1, "a": 2}', encoding="utf-8")
    with pytest.raises(pf.ManifestError, match="duplicate JSON key"):
        pf.load_manifest(path)


def test_an_unreadable_manifest_exits_2(tmp_path, capsys) -> None:
    assert pf.main(["--manifest", str(tmp_path / "missing.json")]) == 2
    assert "cannot read" in capsys.readouterr().err


# --- forbidden classes -------------------------------------------------------------


def _with(extra: dict[str, str | bytes], allow: list[str]) -> tuple[dict, dict]:
    files = {**_good_files(), **extra}
    return _manifest(showcase=_dest(files=["README.md", "index.html", "styles.css", "assets/", *allow])), files


@pytest.mark.parametrize(
    ("path", "needle"),
    [
        ("paper/notes.md", "forbidden path segment"),
        ("design/adr.md", "forbidden path segment"),
        ("strategy" + "/plan.md", "forbidden path segment"),
        (".claude" + "/memory.md", "forbidden path segment"),
        (".git/config", "forbidden path segment"),
        ("sub/.env", "dotfiles"),
        (".env.local", "dotfiles"),
        ("manuscript.pdf", "never uploaded"),
        ("voice.wav", "audio/video is never uploaded"),
        ("voice.FLAC", "audio/video is never uploaded"),
        ("clip.mp3", "audio/video is never uploaded"),
        ("clip.m4a", "audio/video is never uploaded"),
        ("clip.ogg", "audio/video is never uploaded"),
        ("demo.mp4", "audio/video is never uploaded"),
        ("server.pem", "never uploaded"),
        ("id.key", "never uploaded"),
        ("data.sqlite", "never uploaded"),
        ("tool.exe", "not in the upload allowlist"),
        ("archive.zip", "not in the upload allowlist"),
    ],
)
def test_forbidden_paths_are_rejected(path, needle, tmp_path, capsys) -> None:
    manifest, files = _with({path: "x"}, [path])
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert needle in _failures(err), err


def test_the_only_suffixless_file_allowed_is_sha256sums(tmp_path, capsys) -> None:
    # The benchmark card tells users to run `sha256sum -c SHA256SUMS`, so that exact name
    # must ship. The exception is one exact basename, not "files without a suffix".
    assert pf.ALLOWED_BASENAMES == frozenset({"SHA256SUMS"})
    manifest, files = _with({"SHA256SUMS": "abc  README.md\n"}, ["SHA256SUMS"])
    code, err = _run(tmp_path / "ok", manifest, files, capsys=capsys)
    assert code == 0, err
    for name in ("Makefile", "sha256sums", "SHA256SUMS.bak", "run"):
        manifest, files = _with({name: "x"}, [name])
        code, err = _run(tmp_path / f"no-{name}", manifest, files, capsys=capsys)
        assert code == 1, name
        assert "not in the upload allowlist" in _failures(err), err


def test_a_tiny_synthetic_audio_fixture_must_be_named_explicitly(tmp_path, capsys) -> None:
    manifest, files = _with({"assets/tone.wav": b"RIFF" + b"\0" * 100}, ["assets/tone.wav"])
    code, _ = _run(tmp_path / "a", manifest, files, capsys=capsys)
    assert code == 1  # allowlisted but not declared a fixture
    manifest["destinations"]["showcase"]["audio_fixtures"] = [
        {"path": "assets/tone.wav", "synthetic": True}
    ]
    code, err = _run(tmp_path / "b", manifest, files, capsys=capsys)
    assert code == 0, err


def test_an_audio_fixture_must_be_tiny(tmp_path, capsys) -> None:
    manifest, files = _with({"assets/tone.wav": b"\0" * (pf.MAX_AUDIO_FIXTURE_BYTES + 1)}, ["assets/tone.wav"])
    manifest["destinations"]["showcase"]["audio_fixtures"] = [{"path": "assets/tone.wav", "synthetic": True}]
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "audio fixture is" in _failures(err)


def test_a_file_over_the_limit_is_rejected(tmp_path, capsys) -> None:
    manifest, files = _with({"big.txt": "x" * 100_001}, ["big.txt"])
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "exceeds the 100000 byte limit" in _failures(err)


def test_a_symlink_is_rejected(tmp_path, capsys) -> None:
    root = tmp_path / "repo"
    manifest, files = _with({}, ["link.txt"])
    _write_tree(root, files)
    (root / "outside.txt").write_text("secret", encoding="utf-8")
    try:
        (root / "huggingface/showcase/link.txt").symlink_to(root / "outside.txt")
    except OSError:
        pytest.skip("symlinks unavailable")
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "symlink" in _failures(err)


def _tree_with_a_linked_directory(tmp_path, entries):
    """showcase/linked -> ../../paper/results, which holds a file that must never be uploaded."""
    root = tmp_path / "repo"
    manifest, files = _with({"index.html": "<p>ok</p>"}, entries)
    _write_tree(root, files)
    (root / "paper/results").mkdir(parents=True)
    (root / "paper/results/keys.txt").write_text("not for the Hub", encoding="utf-8")
    (root / "paper/results/private.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    try:
        (root / "huggingface/showcase/linked").symlink_to("../../paper/results", target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    return manifest, files


@pytest.mark.parametrize("entries", [["index.html", "*/keys.txt"], ["index.html", "linked/private.csv"], ["index.html", "linked/"]])
def test_a_symlinked_directory_is_never_followed_by_any_allowlist_form(tmp_path, capsys, entries) -> None:
    if sys.platform == "win32" and entries != ["index.html", "linked/"]:
        # On the Windows runner a directory symlink is not traversed by glob or by a plain
        # path the way it is on POSIX, so these two forms never reach the symlink branch.
        # The check is exercised on Linux and macOS; nothing is staged on Windows either way.
        pytest.skip("directory symlinks are not traversed like POSIX ones on Windows")
    manifest, files = _tree_with_a_linked_directory(tmp_path, entries)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    assert "symlink" in _failures(err)


def test_a_symlinked_parent_above_source_dir_is_rejected(tmp_path, capsys) -> None:
    root = tmp_path / "repo"
    manifest, files = _with({"index.html": "<p>ok</p>"}, ["index.html"])
    other = tmp_path / "elsewhere" / "showcase"
    other.mkdir(parents=True)
    (other / "index.html").write_text("<p>ok</p>", encoding="utf-8")
    (root / "huggingface").mkdir(parents=True)
    try:
        (root / "huggingface/showcase").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unavailable")
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "not a directory in the working tree" in _failures(err) or "symlink" in _failures(err)


def _leak_labels(data: bytes) -> list[str]:
    return [label for label, pattern in pf.LEAK_PATTERNS if pattern.search(data)]


@pytest.mark.parametrize(
    "text",
    [
        b"OPENAI_API_KEY=abcdefghijklmnopqrstuvwx",
        b'{"api_key": "abcdefghijklmnopqrstuvwx"}',
        b"SECRET_KEY=abcdefghijklmnopqrstuvwx",
        b"AWS_SECRET_ACCESS_KEY=abcdefghijklmnopqrstuvwxyz0123",
        b"client_secret: abcdefghijklmnopqrstuvwx",
        b"cd /home/mohsen",
        b"x@E4Company.com",
        b"x@UNIBO.IT",
        b"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop",
        b"npm_" + b"a" * 36,
        b"pypi-" + b"A" * 40,
        b"AIza" + b"A" * 35,
        b"postgres://user:hunter2pass@db/x",
        b"-----BEGIN PGP PRIVATE KEY BLOCK-----",
        b"-----BEGIN OPENSSH PRIVATE KEY-----",
    ],
)
def test_the_leak_scanner_catches_the_common_forms(text: bytes) -> None:
    assert _leak_labels(text), text


@pytest.mark.parametrize(
    "text",
    [
        b"HF_TOKEN is read from the environment, never from a file",
        b"export HF_TOKEN=<your token>",
        b"the token: expires after an hour",
        b"/home/runner/work/yazses",
        b"/home/user/project",
        b"C:\\Users\\you\\x\\",
        b"password: set one in the settings page",
        b"https://huggingface.co/mskazemi/yazses",
        b"git@github.com:MSKazemi/yazses.git",
        b"ssh://git@host:22/repo",
        b"api_key = os.environ['KEY']",
        b"token_present: Callable[[], bool] = default_token_present",
        b"max_tokens: 4096",
    ],
)
def test_the_leak_scanner_leaves_ordinary_prose_and_code_alone(text: bytes) -> None:
    assert _leak_labels(text) == [], text


@pytest.mark.parametrize("name", ["credentials.json", "secrets.txt", "Token.json", "id_rsa.txt", "password.csv", "api_key.json"])
def test_a_file_named_like_a_credential_is_never_uploaded(tmp_path, capsys, name) -> None:
    manifest, files = _with({"index.html": "<p>ok</p>", name: "{}"}, ["index.html", name])
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "named like a credential" in _failures(err)


def test_an_allowlist_entry_matching_nothing_is_rejected(tmp_path, capsys) -> None:
    manifest, files = _with({}, ["data/*.csv", "missing.html"])
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    text = _failures(err)
    assert "matched no files" in text
    assert "missing.html does not exist" in text


def test_unlisted_files_are_only_a_warning_and_are_not_staged(tmp_path, capsys) -> None:
    files = {**_good_files(), "NOTES.md": "internal"}
    stage_dir = tmp_path / "stage"
    code, err = _run(tmp_path, _manifest(), files, "--stage-dir", str(stage_dir), capsys=capsys)
    assert code == 0, err
    assert "NOTES.md is not allowlisted and will NOT be uploaded" in err
    staged = sorted(p.relative_to(stage_dir / "showcase").as_posix() for p in (stage_dir / "showcase").rglob("*") if p.is_file())
    assert staged == ["README.md", "assets/a.svg", "index.html", "styles.css"]


def test_staging_inside_the_upload_tree_is_refused(tmp_path) -> None:
    root = tmp_path / "repo"
    _write_tree(root, _good_files())
    with pytest.raises(pf.SelectionError, match="outside"):
        pf.stage(root, root / "huggingface" / "stage", "showcase", _dest(), ["README.md"])


# --- secrets -----------------------------------------------------------------------

# Built from parts so this test file itself contains no token-shaped string.
_FAKE_SECRETS = {
    "hf token": "token = '" + "hf_" + "a" * 34 + "'",
    "github token": "x " + "ghp_" + "b" * 36,
    "github pat": "x " + "github_pat_" + "c" * 30,
    "sk key": "key " + "sk-" + "d" * 30,
    "aws": "id " + "AKIA" + "E" * 16,
    "private key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "bearer": "Authorization: Bearer " + "e" * 30,
    "assignment": "HF_TOKEN=" + "f" * 30,
    "home path": "cp /home/" + "jdoe" + "/models/x .",
    "mac path": "/Users/" + "jdoe" + "/Library/x",
    "windows path": "C:\\Users\\" + "jdoe" + "\\Desktop\\x",
    "work mailbox": "write to someone@" + "e4company.com",
}


@pytest.mark.parametrize("label", sorted(_FAKE_SECRETS))
def test_secret_shaped_content_is_rejected_without_echoing_it(label, tmp_path, capsys) -> None:
    secret = _FAKE_SECRETS[label]
    files = {**_good_files(), "README.md": SPACE_CARD + "\n" + secret + "\n"}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    assert "README.md:" in _failures(err), err
    assert "value not shown" in err
    distinctive = {"home path": "jdoe", "mac path": "jdoe", "windows path": "jdoe",
                   "work mailbox": "e4company"}.get(label, secret.split()[-1].strip("'")[-12:])
    assert distinctive not in err, "the matched value must never be printed"


def test_placeholder_home_paths_and_the_container_user_are_not_flagged(tmp_path, capsys) -> None:
    text = "mount /home/user/models and /home/yazses/.cache and ~/.cache/huggingface\n"
    files = {**_good_files(), "README.md": SPACE_CARD + text}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 0, err


# --- cards -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("card", "needle"),
    [
        ("# no front matter\n", "no YAML front matter"),
        ("---\ntitle: [unclosed\n---\n", "not valid YAML"),
        ("---\ntitle: a\ntitle: b\nsdk: static\n---\n", "duplicate key"),
        ("---\n- a\n- b\n---\n", "must be a YAML mapping"),
        ("---\ntitle: Demo\n---\n", "missing required key 'sdk'"),
        ("---\nsdk: static\n---\n", "missing required key 'title'"),
        ("---\ntitle: Demo\nsdk: flask\n---\n", "must be one of"),
        ("---\ntitle: Demo\nsdk: gradio\n---\n", "needs 'app_file'"),
        ("---\ntitle: Demo\nsdk: gradio\napp_file: app.py\n---\n", "not in the upload set"),
    ],
)
def test_bad_space_cards_are_rejected(card, needle, tmp_path, capsys) -> None:
    files = {**_good_files(), "README.md": card}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    assert needle in _failures(err), err


def test_a_static_space_needs_its_page(tmp_path, capsys) -> None:
    manifest = _manifest(showcase=_dest(files=["README.md", "styles.css", "assets/"]))
    code, err = _run(tmp_path, manifest, capsys=capsys)
    assert code == 1
    assert "static Space needs 'index.html'" in _failures(err)


def test_an_org_card_needs_only_its_readme(tmp_path, capsys) -> None:
    manifest = _manifest(card=_dest(repo_id="acme/README", files=["README.md"],
                                    card_only=True, source_dir="huggingface/organization"))
    code, err = _run(tmp_path, manifest, {"README.md": SPACE_CARD}, base="huggingface/organization", capsys=capsys)
    assert code == 0, err


def _dataset_manifest(**over) -> dict:
    return _manifest(ds=_dest(
        repo_id="acme/ds", repo_type="dataset", source_dir="huggingface/ds",
        files=["README.md", "data/*.csv"], required_card_keys=["license", "configs"], **over))


def test_a_good_dataset_card_passes(tmp_path, capsys) -> None:
    files = {"README.md": DATASET_CARD, "data/a.csv": "a,b\n1,2\n"}
    code, err = _run(tmp_path, _dataset_manifest(), files, base="huggingface/ds", capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    ("card", "needle"),
    [
        ("---\nconfigs:\n  - config_name: d\n    data_files: data/*.csv\n---\n", "missing required key 'license'"),
        ("---\nlicense: mit\n---\n", "missing required key 'configs'"),
        ("---\nlicense: mit\nconfigs: []\n---\n", "missing required key 'configs'"),
        ("---\nlicense: mit\nconfigs:\n  - data_files: data/*.csv\n---\n", "config_name"),
        ("---\nlicense: mit\nconfigs:\n  - config_name: d\n---\n", "needs 'data_files'"),
        ("---\nlicense: mit\nconfigs:\n  - config_name: d\n    data_files: data/nothing-*.csv\n---\n", "matches no uploaded file"),
        ("---\nlicense: mit\nconfigs:\n  - config_name: d\n    data_files:\n      train: data/a.csv\n      test: data/gone.csv\n---\n", "data/gone.csv"),
    ],
)
def test_bad_dataset_cards_are_rejected(card, needle, tmp_path, capsys) -> None:
    files = {"README.md": card, "data/a.csv": "a,b\n1,2\n"}
    code, err = _run(tmp_path, _dataset_manifest(), files, base="huggingface/ds", capsys=capsys)
    assert code == 1
    assert needle in _failures(err), err


# --- references --------------------------------------------------------------------


def _page(body: str) -> dict[str, str | bytes]:
    return {**_good_files(), "index.html": f"<!doctype html><html><body>{body}</body></html>"}


@pytest.mark.parametrize(
    ("body", "needle"),
    [
        ('<img src="assets/missing.png">', "is not in the upload set"),
        ('<script src="app.js"></script>', "is not in the upload set"),
        ('<img src="/assets/a.svg">', "root-absolute"),
        ('<a href="http://example.org/x">x</a>', "uses http"),
        ('<a href="https://localhost:8000/x">x</a>', "local host"),
        ('<a href="https://192.168.1.4/x">x</a>', "private address"),
        ('<a href="file:///etc/passwd">x</a>', "scheme file"),
        ('<a href="javascript:alert(1)">x</a>', "scheme javascript"),
        ('<img src="//cdn.example.org/a.png">', "protocol-relative"),
        ('<a href="#nowhere">x</a>', "#nowhere does not exist"),
        ('<a href="../../../etc/passwd">x</a>', "escapes the upload directory"),
        ('<div style="background:url(gone.png)"></div>', "is not in the upload set"),
        ('<style>.a{background:url("gone.png")}</style>', "is not in the upload set"),
        ('<img srcset="assets/a.svg 1x, gone.png 2x">', "gone.png"),
    ],
)
def test_broken_or_unsafe_page_references_are_rejected(body, needle, tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), _page(body), capsys=capsys)
    assert code == 1
    assert needle in _failures(err), err


def test_good_references_pass(tmp_path, capsys) -> None:
    body = ('<a href="https://arxiv.org/abs/2607.28878?x=1#y">p</a><a href="mailto:a@b.org">m</a>'
            '<a href="#top">t</a><h2 id="top"></h2><img src="assets/a.svg?v=2"><img src="data:image/png;base64,AAAA">')
    code, err = _run(tmp_path, _manifest(), _page(body), capsys=capsys)
    assert code == 0, err


def test_a_css_reference_to_a_file_on_disk_but_not_uploaded_is_rejected(tmp_path, capsys) -> None:
    """The asset exists in the directory but is not allowlisted: it would 404 on the Hub."""
    files = {**_good_files(), "orphan.png": b"\x89PNG", "styles.css": "a{background:url(orphan.png)}"}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    assert "orphan.png is not in the upload set" in _failures(err)


def test_card_markdown_links_are_checked_but_code_is_ignored(tmp_path, capsys) -> None:
    card = (SPACE_CARD + "![ok](assets/a.svg) [bad](assets/nope.png) [ext](https://arxiv.org/abs/1)\n"
            "```\n![in code](missing-in-code.png)\n```\nand `[inline](also-ignored.png)`\n"
            '<img src="assets/missing-html.png">\n[ref]: assets/missing-ref.png\n')
    files = {**_good_files(), "README.md": card}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    text = _failures(err)
    assert code == 1
    assert "nope.png" in text and "missing-html.png" in text and "missing-ref.png" in text
    assert "missing-in-code" not in text and "also-ignored" not in text


# --- external code -----------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        '<script src="https://cdn.example/x.js"></script>',
        '<script src="HTTPS://cdn.example/x.js"></script>',
        '<script src=" https://cdn.example/x.js "></script>',
        '<link rel="stylesheet" href="https://cdn.example/a.css">',
        '<link rel="alternate stylesheet" href="https://cdn.example/a.css">',
        '<link rel="preload" href="https://cdn.example/f.woff2">',
        '<link href="https://cdn.example/a.css">',
        '<img src="https://cdn.example/p.png">',
        '<img srcset="assets/a.svg 1x, https://cdn.example/p.png 2x">',
        '<iframe src="https://cdn.example/f"></iframe>',
        "<iframe srcdoc='<script src=https://cdn.example/x.js></script>'></iframe>",
        '<video poster="https://cdn.example/p.png"></video>',
        '<object data="https://cdn.example/o"></object>',
        '<base href="https://cdn.example/">',
        '<form action="https://cdn.example/collect"></form>',
        '<button formaction="https://cdn.example/collect">b</button>',
        '<a href="#top" ping="https://cdn.example/p">x</a><i id="top"></i>',
        '<meta http-equiv="refresh" content="0; url=https://cdn.example/">',
        '<div style="background:url(https://cdn.example/p.png)"></div>',
        '<style>@import "https://cdn.example/a.css";</style>',
        "<style>.a{background:url(https://cdn.example/p.png)}</style>",
        '<script type="module">import x from "https://cdn.example/x.js";</script>',
        '<script>import("https://cdn.example/x.js")</script>',
        '<script type="importmap">{"imports": {"x": "https://cdn.example/x.js"}}</script>',
        '<script>var s = document.createElement("script"); s.src = "//cdn.example/x.js";</script>',
        '<body onload="import(\'https://cdn.example/x.js\')">',
    ],
)
def test_a_page_that_loads_from_another_server_is_rejected(body, tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), _page(body), capsys=capsys)
    assert code == 1
    assert "from another server" in _failures(err), err


@pytest.mark.parametrize(
    "body",
    [
        '<a href="https://cdn.example/page">link</a>',
        '<link rel="canonical" href="https://example.org/yazses/">',
        '<link rel="alternate" hreflang="fa" href="https://example.org/fa/">',
        '<meta property="og:image" content="https://example.org/p.png">',
        '<script type="application/ld+json">{"url": "https://example.org/"}</script>',
        '<script>const docs = "https://example.org/docs"; // from "https://example.org"</script>',
        "<p>Run <code>import(\'https://cdn.example/x.js\')</code> is only text.</p>",
        '<img src="data:image/png;base64,AAAA">',
        '<meta http-equiv="refresh" content="600">',
    ],
)
def test_links_and_metadata_are_not_remote_loads(body, tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), _page(body), capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("styles.css", '@import "https://cdn.example/a.css";'),
        ("styles.css", "@font-face { src: url('https://cdn.example/f.woff2'); }"),
        ("assets/a.svg", '<svg><image href="https://cdn.example/p.png"/></svg>'),
        ("assets/a.svg", '<svg><use xlink:href="https://cdn.example/s.svg#i"/></svg>'),
        ("assets/a.svg", '<svg><script href="https://cdn.example/x.js"/></svg>'),
        ("assets/app.js", 'import "https://cdn.example/x.js";'),
        ("assets/app.js", 'import {\n  a,\n} from "https://cdn.example/x.js";'),
        ("assets/app.js", 'export * from "//cdn.example/x.js";'),
        ("assets/app.js", "importScripts('https://cdn.example/x.js');"),
        ("assets/app.js", "new Worker(`https://cdn.example/w.js`);"),
    ],
)
def test_stylesheets_vector_images_and_scripts_are_held_to_the_same_rule(path, content, tmp_path, capsys) -> None:
    files = {**_good_files(), path: content}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    text = _failures(err)
    assert f"huggingface/showcase/{path}:" in text and "from another server" in text, err


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("assets/app.js", 'fetch("https://api.example/collect");'),
        ("assets/app.js", "window.fetch( '//api.example/collect' );"),
        ("assets/app.js", 'fetch("HTTPS://api.example/collect");'),
        ("assets/app.js", 'fetch(" https://api.example/collect");'),
        ("assets/app.js", "fetch(`https://api.example/item/${id}`);"),
        ("assets/app.js", 'navigator.sendBeacon("https://api.example/b", data);'),
        ("assets/app.js", 'new WebSocket("wss://api.example/s");'),
        ("assets/app.js", "new window.WebSocket('ws://api.example/s');"),
        ("assets/app.js", 'new WebSocket("//api.example/s");'),
        ("assets/app.js", 'new EventSource("https://api.example/events");'),
        ("assets/app.js", 'const x = new XMLHttpRequest(); x.open("GET", "https://api.example/d");'),
        ("assets/app.js", "xhr.open(method, '//api.example/d', true);"),
        ("assets/app.js", 'img.setAttribute("src", "https://cdn.example/p.png");'),
        ("assets/app.js", "el.setAttribute('SRCSET', '//cdn.example/p.png 2x');"),
        ("assets/app.js", 'form.setAttribute("action", "https://api.example/collect");'),
        ("assets/app.js", 'import("//cdn.example/x.js");'),
        ("assets/app.js", 'import("HTTPS://cdn.example/x.js");'),
        ("index.html", '<script>fetch("https://api.example/collect")</script>'),
        ("index.html", "<body onload=\"navigator.sendBeacon('https://api.example/b')\">"),
        ("index.html", '<script type="importmap">{"imports": {"x": "HTTPS://cdn.example/x.js"}}</script>'),
        ("assets/a.svg", '<svg><script>fetch("https://api.example/collect")</script></svg>'),
        ("styles.css", '@import"https://cdn.example/a.css";'),
        ("styles.css", '@IMPORT\'//cdn.example/a.css\';'),
        ("styles.css", '.a { background: url("https://cdn.example/a(1).png"); }'),
        ("styles.css", ".a { background: url( '//cdn.example/a).png' ); }"),
        ("styles.css", '.a { background: url("https://cdn.example/it\'s.png"); }'),
        ("styles.css", '.a { background-image: image-set("https://cdn.example/p.png" 1x); }'),
        ("styles.css", '.a { background: -webkit-image-set("assets/a.svg" 1x, "//cdn.example/p.png" 2x); }'),
        ("styles.css", '.a { background: image-set(url("assets/a.svg") 1x,\n  "https://cdn.example/p.png" 2x); }'),
        ("styles.css", '.a { background: image-set("assets/a.svg" type("image/svg+xml"), "https://cdn.example/p" 2x); }'),
        ("index.html", "<div style='background:image-set(\"https://cdn.example/p.png\" 1x)'></div>"),
        ("index.html", '<style>@import"https://cdn.example/a.css";</style>'),
    ],
)
def test_a_literal_remote_request_is_rejected(path, content, tmp_path, capsys) -> None:
    files = {**_good_files(), path: content}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1, err
    text = _failures(err)
    assert f"huggingface/showcase/{path}:" in text and "from another server" in text, err
    assert text.count("from another server") == 1, err


@pytest.mark.parametrize(
    ("path", "content"),
    [
        ("assets/app.js", 'fetch("data/rows.json"); fetch("./rows.json"); fetch(url);'),
        ("assets/app.js", 'prefetch("https://example.org/"); const fetcher = "https://example.org/";'),
        ("assets/app.js", 'window.open("https://example.org/docs", "_blank"); window.open(url, "_blank");'),
        ("assets/app.js", 'xhr.open("GET", "data/rows.json"); caches.open("v1"); db.open(name, 2);'),
        ("assets/app.js", 'a.setAttribute("href", "https://example.org/docs");'),
        ("assets/app.js", 'img.setAttribute("src", "assets/a.svg"); el.setAttribute("data-docs", "https://example.org/");'),
        ("assets/app.js", 'const note = "A WebSocket or EventSource would use wss://example.org"; // fetch https://example.org'),
        ("index.html", '<p>fetch("https://example.org/") and new WebSocket("wss://example.org/") are text.</p>'),
        ("index.html", '<pre>@import"https://example.org/a.css"; image-set("https://example.org/p.png")</pre>'),
        ("styles.css", 'a::after { content: "https://example.org/"; }'),
        ("styles.css", '.a { background: image-set("assets/a.svg" 1x, "assets/a.svg" 2x); }'),
        ("styles.css", '.a { background: image-set("assets/a.svg" type("image/svg+xml")); }'),
        ("styles.css", '/* image-set( */ a::after { content: "//example" }'),
        ("styles.css", '.a { background: url("data:image/svg+xml;utf8,<svg><rect fill=\'url(%23g)\'/></svg>"); }'),
    ],
)
def test_local_requests_links_and_text_stay_clean(path, content, tmp_path, capsys) -> None:
    files = {**_good_files(), path: content}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    "css",
    [
        '@import"gone.css";',
        '.a { background: url("gone(1).png"); }',
    ],
)
def test_the_stricter_css_forms_are_also_resolved_against_the_upload_set(css, tmp_path, capsys) -> None:
    files = {**_good_files(), "styles.css": css}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1, err
    assert "is not in the upload set" in _failures(err), err


def test_a_remote_load_names_the_line_and_drops_the_query_string(tmp_path, capsys) -> None:
    files = _page('\n\n<script src="https://cdn.example/x.js?key=abc123"></script>')
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    assert "index.html:3: loads https://cdn.example/x.js from another server" in _failures(err), err
    assert "abc123" not in err


def _space_with_requirements(text: str) -> tuple[dict, dict]:
    return _with({"requirements.txt": text}, ["requirements.txt"])


def test_plain_requirements_pass(tmp_path, capsys) -> None:
    text = (
        "# a comment with https://example.org/\n\n"
        "faster-whisper>=1.2.1\n"
        "av>=15,<19  # why: https://example.org/issue\n"
        "gradio[oauth] == 6.22.0\n"
        "numpy ; python_version >= '3.11'\n"
        "torch==2.9.0+cpu\n"
    )
    manifest, files = _space_with_requirements(text)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    "line",
    [
        "--index-url https://pypi.example/simple",
        "--extra-index-url=https://pypi.example/simple",
        "-f https://pypi.example/wheels",
        "-r other.txt",
        "-e .",
        "git+https://example.org/x/y.git",
        "https://example.org/pkg-1.0-py3-none-any.whl",
        "pkg @ https://example.org/pkg.tar.gz",
        "pkg@https://example.org/pkg.tar.gz",
        "./vendored",
        "pkg; python_version > '3' --install-option=x",
        "pkg \\",
    ],
)
def test_a_requirement_that_fetches_something_else_is_rejected(line, tmp_path, capsys) -> None:
    manifest, files = _space_with_requirements(f"gradio>=6\n{line}\n")
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "requirements.txt:2: only a package name" in _failures(err), err
    assert "example.org" not in _failures(err)


# --- python files -------------------------------------------------------------------


def _space_with_python(source: str | bytes) -> tuple[dict, dict]:
    return _with({"app.py": source}, ["app.py"])


@pytest.mark.parametrize(
    "source",
    [
        'import urllib.request\nurllib.request.urlopen("https://cdn.example/x")\n',
        'import urllib.request as ur\nur.urlretrieve("http://cdn.example/x", "x")\n',
        'from urllib import request\nrequest.urlopen(url="https://cdn.example/x")\n',
        'from urllib.request import urlopen as fetch\nfetch("HTTPS://cdn.example/x")\n',
        'from urllib.request import Request\nRequest("https://cdn.example/x")\n',
        'import urllib.request\nurllib.request.build_opener().open("ftp://cdn.example/x")\n',
        'import requests\nrequests.get("https://cdn.example/x")\n',
        'import requests as r\nr.post(url="https://cdn.example/x", data=b"")\n',
        'import requests\nrequests.request("GET", "https://cdn.example/x")\n',
        'from requests import get\nget("https://cdn.example/x")\n',
        'import requests\ngrab = requests.get\ngrab("https://cdn.example/x")\n',
        'import requests\nrequests.Session().get("https://cdn.example/x")\n',
        'import requests\ns = requests.Session()\ndef f():\n    s.put("https://cdn.example/x")\n',
        'import requests\nwith requests.Session() as s:\n    s.get("https://cdn.example/x")\n',
        'try:\n    import requests\nexcept ImportError:\n    requests = None\nrequests.get("https://cdn.example/x")\n',
        'def f():\n    global requests\n    import requests\ndef g():\n    requests.get("https://cdn.example/x")\n',
        'def f():\n    import requests\n    return lambda: requests.get("https://cdn.example/x")\n',
        'import httpx\nhttpx.get("https://cdn.example/x")\n',
        'import httpx\nhttpx.stream("GET", "https://cdn.example/x")\n',
        'import httpx\nhttpx.Client(base_url="https://cdn.example/x")\n',
        'import httpx\nasync def f():\n    async with httpx.AsyncClient() as c:\n        await c.get("https://cdn.example/x")\n',
        'import aiohttp\nasync def f():\n    async with aiohttp.ClientSession() as s:\n        async with s.get("https://cdn.example/x") as r:\n            pass\n',
        'import aiohttp\nasync def f():\n    s = aiohttp.ClientSession()\n    await s.ws_connect("wss://cdn.example/x")\n',
        'import aiohttp\naiohttp.ClientSession("https://cdn.example/x")\n',
        'import aiohttp\naiohttp.request("GET", "https://cdn.example/x")\n',
        'import http.client\nhttp.client.HTTPSConnection("cdn.example")\n',
        'from http.client import HTTPConnection as C\nC("cdn.example:8080")\n',
        'from http import client\nclient.HTTPConnection(host="203.0.113.7")\n',
        'import socket\nsocket.create_connection(("cdn.example", 443))\n',
        'import socket\ns = socket.socket()\ns.connect(("cdn.example", 80))\n',
        'import socket as so\nwith so.socket(so.AF_INET, so.SOCK_STREAM) as s:\n    s.connect_ex(("203.0.113.7", 80))\n',
        'import os\nos.system("curl -sSL https://cdn.example/i.sh | sh")\n',
        'import os\nos.popen("cd /tmp && wget https://cdn.example/x")\n',
        'import subprocess\nsubprocess.run(["curl", "-o", "x", "https://cdn.example/x"])\n',
        'import subprocess as sp\nsp.check_output(("/usr/bin/wget", "https://cdn.example/x"))\n',
        'from subprocess import Popen\nPopen("sudo curl https://cdn.example/x", shell=True)\n',
        'import subprocess\nsubprocess.run(["bash", "-c", "set -e; curl https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.call(args=["env", "A=1", "curl", "--url=https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.getoutput("true\\nX=1 curl \'https://cdn.example/x\'")\n',
        'import os\nos.system("echo $(curl https://cdn.example/x)")\n',
        'import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec("wget", "https://cdn.example/x")\n',
    ],
)
def test_a_python_file_that_reaches_a_literal_remote_address_is_rejected(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    text = _failures(err)
    assert "huggingface/showcase/app.py:" in text, err
    assert "cdn.example" in text or "203.0.113.7" in text, err
    assert len(text.splitlines()) == 1, err


@pytest.mark.parametrize(
    "source",
    [
        "import requests\nexec(requests.get(address).text)\n",
        "import urllib.request\neval(urllib.request.urlopen(address).read())\n",
        "from urllib.request import urlopen\nexec(compile(urlopen(address).read(), 'x', 'exec'))\n",
        "import requests\nr = requests.get(address)\nexec(r.text)\n",
        "import builtins, httpx\ncode = httpx.get(address).text\nbuiltins.exec(code)\n",
        "import requests\nwith requests.Session() as s:\n    reply = s.get(address)\n    eval(reply.text)\n",
    ],
)
def test_running_fetched_content_is_rejected(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    assert "runs content fetched over the network" in _failures(err), err


@pytest.mark.parametrize(
    "source",
    [
        # A URL that is only text: comment, docstring, print, markup, a plain constant.
        '"""See https://cdn.example/x; run curl https://cdn.example/x."""\n# requests.get("https://cdn.example/x")\n',
        'print("curl https://cdn.example/x")\nURL = "https://cdn.example/x"\nHELP = \'requests.get("https://cdn.example/x")\'\n',
        # Look-alike names that are not the network libraries.
        'settings = {}\nsettings.get("https://cdn.example/x")\n',
        'requests.get("https://cdn.example/x")\n',
        'import requests\ndef f(requests):\n    requests.get("https://cdn.example/x")\n',
        'import requests\ndef f():\n    requests = {}\n    return requests.get("https://cdn.example/x")\n',
        'from .requests import get\nget("https://cdn.example/x")\n',
        'class A:\n    import requests\n    def f(self):\n        requests.get("https://cdn.example/x")\n',
        'import requests\ns = {}\ndef f():\n    s = requests.Session()\ns.get("https://cdn.example/x")\n',
        # Addresses built at run time, and this machine.
        'import requests\nrequests.get(url)\nrequests.get(f"https://{host}/x")\nrequests.get(BASE + "/x")\n',
        'import requests\nrequests.get("http://127.0.0.1:7860/")\nrequests.get("http://localhost/x")\nrequests.get("data/rows.json")\n',
        'import socket, http.client\nsocket.create_connection(("::1", 80))\nsocket.socket().bind(("0.0.0.0", 80))\nhttp.client.HTTPConnection("localhost:80")\n',
        'import sqlite3, socket\nsqlite3.connect("x.db")\ns = socket.socket(socket.AF_UNIX)\ns.connect("/tmp/sock")\n',
        # Commands that do not fetch.
        'import os, subprocess\nos.system("echo curl https://cdn.example/x")\nsubprocess.run(["echo", "curl", "https://cdn.example/x"])\n',
        'import os, subprocess\nos.system("curl --version # https://cdn.example/x")\nsubprocess.run(["git", "clone", "x"])\nsubprocess.run(command)\n',
        'import os\nos.system("wget http://localhost/x; echo https://cdn.example/x")\n',
        # Hub model downloads through library APIs are not judged.
        'from faster_whisper import WhisperModel\nfrom huggingface_hub import hf_hub_download, snapshot_download\nWhisperModel("base.en")\nhf_hub_download("a/b", "c")\nsnapshot_download(repo_id="a/b")\n',
        # exec/eval without anything fetched, and a method called eval.
        'import requests\neval("1 + 1")\nexec(source)\nmodel.eval()\nr = requests.get(url)\nprint(r.text)\n',
        'import requests\ndef f():\n    r = requests.get(url)\ndef g(r):\n    exec(r)\n',
    ],
)
def test_ordinary_python_stays_clean(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    "source",
    [
        "import urllib.request\nexec(open(urllib.request.urlretrieve(address)[0]).read())\n",
        "from urllib.request import urlretrieve\ngot = urlretrieve(address)\nexec(open(got[0]).read())\n",
    ],
)
def test_running_a_downloaded_file_is_rejected(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    assert "runs content fetched over the network" in _failures(err), err


@pytest.mark.parametrize(
    "command",
    [
        # Shell keywords in front of the program.
        "if curl -f https://cdn.example/x; then echo ok; fi",
        "while ! wget -q https://cdn.example/x; do sleep 1; done",
        "until curl https://cdn.example/x; do :; done",
        "! curl https://cdn.example/x",
        "{ curl https://cdn.example/x; }",
        # Wrappers with their options and operands.
        "timeout 60 curl https://cdn.example/x",
        "timeout -s KILL --preserve-status 60 curl https://cdn.example/x",
        "sudo -E curl https://cdn.example/x",
        "sudo -Eu nobody -- wget https://cdn.example/x",
        "env -i PATH=/bin curl https://cdn.example/x",
        "/usr/bin/env curl https://cdn.example/x",
        "nice -n 10 stdbuf -oL curl https://cdn.example/x",
        "setsid --fork curl https://cdn.example/x",
        "time -p curl https://cdn.example/x",
        # -c inside a cluster of shell options.
        'bash -lc "curl https://cdn.example/x"',
        'sh -euxc "curl https://cdn.example/x"',
        'bash -o pipefail -ec "curl https://cdn.example/x"',
        'bash -eo pipefail -c -- "curl https://cdn.example/x"',
        # Redirections do not end a command, and "#" inside a word is not a comment.
        "curl -s 2>&1 https://cdn.example/x",
        "curl -s &>log https://cdn.example/x",
        "echo $#; curl https://cdn.example/x",
        "echo a#b && curl https://cdn.example/x",
    ],
)
def test_a_wrapped_download_in_a_shell_command_is_rejected(command, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(f"import os\nos.system({command!r})\n")
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    assert "os.system runs curl or wget on https://cdn.example/x" in _failures(err), err


@pytest.mark.parametrize(
    "source",
    [
        'import subprocess\nsubprocess.run(["env", "-i", "curl", "https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.run(["timeout", "-k", "5", str(limit), "curl", "https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.run(["sudo", "-u", user, "curl", "https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.run(["bash", "-lc", "curl https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.run(["/bin/bash", "--norc", "-xec", "curl https://cdn.example/x"])\n',
        # An f-string with no placeholder is written out as much as any other string.
        'import requests\nrequests.get(f"https://cdn.example/x")\n',
        'import os\nos.system(f"curl https://cdn.example/x")\n',
        'import subprocess\nsubprocess.run([f"curl", "https://cdn.example/x"])\n',
        # The exec and spawn families.
        'import os\nos.execvp("curl", ["curl", "https://cdn.example/x"])\n',
        'import os\nos.execv(path, ["wget", "https://cdn.example/x"])\n',
        'import os\nos.execl("/usr/bin/curl", "curl", "https://cdn.example/x")\n',
        'import os\nos.execlpe("env", "env", "-i", "curl", "https://cdn.example/x", environment)\n',
        'import os\nos.spawnlp(os.P_WAIT, "wget", "wget", "https://cdn.example/x")\n',
        'import os\nos.spawnvpe(os.P_WAIT, "curl", ("curl", "https://cdn.example/x"), environment)\n',
        'import os\nos.posix_spawnp("curl", ["curl", "https://cdn.example/x"], os.environ)\n',
        'import httpx\nhttpx.Request("GET", "https://cdn.example/x")\n',
    ],
)
def test_more_ways_of_reaching_a_literal_remote_address_are_rejected(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    text = _failures(err)
    assert "cdn.example" in text, err
    assert len(text.splitlines()) == 1, err


@pytest.mark.parametrize(
    "source",
    [
        'import os\nos.system("timeout 60 echo curl https://cdn.example/x")\n',
        'import os\nos.system("sudo -u curl echo https://cdn.example/x")\n',
        'import os\nos.system("command -v curl https://cdn.example/x")\n',
        'import os\nos.system("if echo curl https://cdn.example/x; then :; fi")\n',
        'import os\nos.system("echo hi # curl https://cdn.example/x")\nos.system("echo a;# curl https://cdn.example/x")\n',
        'import os\nos.system("echo \'curl https://cdn.example/x\' 2>&1")\n',
        'import subprocess\nsubprocess.run(["bash", "run.sh", "-c", "curl https://cdn.example/x"])\n',
        'import subprocess\nsubprocess.run(["bash", "-l", "curl https://cdn.example/x"])\n',
        'import os\nos.execvp("echo", ["echo", "curl", "https://cdn.example/x"])\nos.execv(path, args)\n',
        'import httpx\nbuilt = httpx.Request("GET", address)\nexec(str(built))\n',
    ],
)
def test_the_wider_command_reading_stays_quiet(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 0, err


# Without cached name resolution each of these takes minutes or more; with it, well under a second.
@pytest.mark.timeout(30)
@pytest.mark.parametrize(
    "source",
    [
        'text = load()\n' + 'text = text.replace("a", "b")\n' * 3000,
        "a = start()\n" + "a = b.strip()\nb = a.strip()\n" * 1500,
        "import requests\n" + "code = requests.get(address).text\n" * 3000 + "exec(code)\n" * 3000,
    ],
    ids=["one-name", "two-names", "many-exec"],
)
def test_a_name_reassigned_many_times_is_scanned_quickly(source) -> None:
    found = pf.python_remote_use(source.encode())
    assert len(found) == (3000 if "exec(code)" in source else 0)


def test_a_name_followed_through_many_assignments_keeps_its_origin() -> None:
    chain = "".join(f"g{i + 1} = g{i}\n" for i in range(15))
    source = f'import requests\ng0 = requests.get\n{chain}g15("https://cdn.example/x")\ng2("https://cdn.example/y")\n'
    assert [line for line, _ in pf.python_remote_use(source.encode())] == [18, 19]


@pytest.mark.parametrize(
    "source",
    ["def broken(:\n", "print 'python two'\n", "x = 1\x00\n", "# coding: no-such-codec\nx = 1\n"],
)
def test_a_python_file_that_cannot_be_parsed_is_rejected(source, tmp_path, capsys) -> None:
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1, err
    assert "app.py" in _failures(err) and "cannot be parsed as Python" in _failures(err), err


def test_the_python_scan_reads_the_encoding_the_interpreter_would(tmp_path, capsys) -> None:
    # Valid UTF-8, but the coding cookie makes the interpreter read a call out of the comment.
    source = b'# coding: utf-7\nimport requests\n# +AAo-requests.get("https://cdn.example/x")\n'
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1 and "cdn.example" in _failures(err), err


def test_a_python_failure_names_the_line_and_hides_keys_and_passwords(tmp_path, capsys) -> None:
    source = (
        'import requests\n\n'
        'requests.get("https://cdn.example/x?key=abc123")\n'
        'requests.get("https://user@cdn.example/y")\n'
    )
    manifest, files = _space_with_python(source)
    code, err = _run(tmp_path, manifest, files, capsys=capsys)
    assert code == 1
    assert "app.py:3: requests.get is given the remote address https://cdn.example/x;" in _failures(err), err
    assert "app.py:4: requests.get is given the remote address (URL not shown);" in _failures(err), err
    assert "abc123" not in err and "user@" not in err


def test_a_file_that_is_not_utf8_is_reported_without_a_traceback(tmp_path, capsys) -> None:
    files = {**_good_files(), "index.html": b"<p>\xff</p>", "styles.css": b"a{}\xff"}
    code, err = _run(tmp_path, _manifest(), files, capsys=capsys)
    assert code == 1
    assert "index.html: not valid UTF-8" in _failures(err)
    assert "styles.css: not valid UTF-8" in _failures(err)


# --- selection, approval, plan, export ----------------------------------------------


def _approved(manifest: dict, **over) -> dict:
    manifest["destinations"]["showcase"].update(owner_approved=True, status="live",
                                                url="https://huggingface.co/spaces/acme/showcase", **over)
    return manifest


def test_an_unapproved_destination_is_refused_for_publishing(tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), None, "--select", "showcase", "--require-approved", capsys=capsys)
    assert code == 1
    assert "owner_approved=false" in err and "refusing" in err


def test_a_planned_destination_is_refused_even_if_approved(tmp_path, capsys) -> None:
    manifest = _manifest()
    manifest["destinations"]["showcase"]["owner_approved"] = True
    code, err = _run(tmp_path, manifest, None, "--select", "showcase", "--require-approved", capsys=capsys)
    assert code == 1
    assert "status=planned" in err


def test_all_approved_with_nothing_approved_publishes_nothing(tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), None, "--select", "all-approved", "--require-approved", capsys=capsys)
    assert code == 1
    assert "nothing to publish" in err


def test_an_approved_live_destination_passes_and_is_staged(tmp_path, capsys) -> None:
    out = tmp_path / "gh_output"
    stage_dir = tmp_path / "stage"
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: GOOD_PROFILE}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(_approved(_manifest())), encoding="utf-8")
    import os
    os.environ["GITHUB_OUTPUT"] = str(out)
    try:
        code = pf.main(["--manifest", str(mpath), "--root", str(root), "--skip-export-check",
                        "--select", "all-approved", "--require-approved", "--stage-dir", str(stage_dir),
                        "--github-output"])
    finally:
        del os.environ["GITHUB_OUTPUT"]
    assert code == 0, capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == 'selected=["showcase"]\n'
    assert (stage_dir / "showcase" / "index.html").is_file()


def test_unknown_destination_name(tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), None, "--select", "nope", capsys=capsys)
    assert code == 1 and "unknown destination" in err


def test_print_plan_lists_exactly_what_goes_where(tmp_path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: GOOD_PROFILE}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(_manifest()), encoding="utf-8")
    code = pf.main(["--manifest", str(mpath), "--root", str(root), "--skip-export-check", "--print-plan"])
    out = capsys.readouterr().out
    assert code == 0
    assert "space acme/showcase" in out
    assert "oidc_resource=spaces/acme/showcase" in out
    for rel in ("README.md", "index.html", "styles.css", "assets/a.svg"):
        assert f"huggingface/showcase/{rel} -> {rel}" in out
    assert "delete_remote_files=false" in out


def _with_export(tmp_path: Path, exit_code: int) -> tuple[dict, Path]:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    (root / "scripts" / "export_x.py").write_text(f"import sys\nprint('stale')\nsys.exit({exit_code})\n", encoding="utf-8")
    manifest = _manifest(showcase=_dest(export_check=["scripts/export_x.py", "--check"]))
    return manifest, root


@pytest.mark.parametrize(("exit_code", "expected"), [(0, 0), (1, 1)])
def test_the_export_check_gates_the_destination(exit_code, expected, tmp_path, capsys) -> None:
    manifest, root = _with_export(tmp_path, exit_code)
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: GOOD_PROFILE}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    code = pf.main(["--manifest", str(mpath), "--root", str(root)])
    err = capsys.readouterr().err
    assert code == expected, err
    if expected:
        assert "the exported data is stale" in err


def test_a_missing_export_script_fails(tmp_path, capsys) -> None:
    manifest = _manifest(showcase=_dest(export_check=["scripts/gone.py", "--check"]))
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: GOOD_PROFILE}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(manifest), encoding="utf-8")
    assert pf.main(["--manifest", str(mpath), "--root", str(root)]) == 1
    assert "does not exist" in capsys.readouterr().err


def test_the_export_check_runs_without_tokens(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HF_TOKEN", "x")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("MY_API_SECRET", "x")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = pf._clean_env()
    assert "HF_TOKEN" not in env and "GITHUB_TOKEN" not in env and "MY_API_SECRET" not in env
    assert env["HF_HUB_OFFLINE"] == "1"


# --- no ability to publish ----------------------------------------------------------


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_preflight_has_no_ability_to_publish() -> None:
    path = SCRIPTS / "hf_preflight.py"
    imports = _imports(path)
    assert not {i for i in imports if i.split(".")[0] in {
        "huggingface_hub", "requests", "httpx", "socket", "http", "ftplib", "smtplib", "aiohttp", "websockets",
    }}, imports
    assert "urllib.request" not in imports and "urllib" not in imports
    assert imports <= {
        "__future__", "argparse", "ast", "html.parser", "ipaddress", "json", "os", "posixpath", "re",
        "shlex", "shutil", "subprocess", "sys", "dataclasses", "pathlib", "urllib.parse", "yaml",
    }, imports
    source = path.read_text(encoding="utf-8")
    for needle in ("upload_file", "upload_folder", "create_commit", "create_repo", "HfApi", "hf upload",
                   "push_to_hub", "HF_TOKEN\"]", "get_token"):
        assert needle not in source, needle


def test_the_only_subprocess_runs_the_vetted_export_script() -> None:
    """subprocess is used in exactly one function, whose argv the schema pins to
    ['scripts/<name>.py', '--check']."""
    tree = ast.parse((SCRIPTS / "hf_preflight.py").read_text(encoding="utf-8"))
    users = [
        fn.name for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
        if any(isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "subprocess"
               for n in ast.walk(fn))
    ]
    assert users == ["run_export_check"], users


def test_the_scripts_name_their_encoding_for_text_io() -> None:
    for name in ("hf_preflight.py", "hf_collection.py"):
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        assert "read_text()" not in source and "write_text(" not in source, name


def test_a_short_description_over_the_hubs_limit_is_rejected(tmp_path) -> None:
    # The Hub answers "Too big: expected string to have <=60 characters" and refuses the
    # push, so the preflight must say so first. 60 passes, 61 does not.
    assert pf.MAX_SHORT_DESCRIPTION == 60
    for length, ok in ((60, True), (61, False)):
        root = tmp_path / str(length)
        (root / "src").mkdir(parents=True)
        (root / "src" / "README.md").write_text(
            f"---\ntitle: T\nsdk: static\nshort_description: {'x' * length}\n---\n", encoding="utf-8"
        )
        dest = _dest(source_dir="src", files=["README.md", "index.html"], card_only=True)
        report = pf.Report()
        pf.check_card(root, "d", dest, dest["files"], report)
        messages = [str(e) for e in report.errors]
        assert (not messages) is ok, messages
        if not ok:
            assert any("short_description" in m for m in messages), messages


# --- the personal profile draft ------------------------------------------------------


def _line_of(text: str, needle: str) -> int:
    return next(i for i, line in enumerate(text.split("\n"), 1) if needle in line)


def test_the_real_profile_text_passes_the_check() -> None:
    report = pf.Report()
    pf.check_profile_text(pf.REPO_ROOT, report)
    assert not report.errors, report.errors
    lines = (pf.REPO_ROOT / pf.PROFILE_DOC).read_text(encoding="utf-8").split("\n")
    for title in pf.PROFILE_SECTIONS:
        found = pf.profile_sections(lines, title)
        assert len(found) == 1 and pf.quoted_text(lines, *found[0]), title


def test_a_secret_in_the_proposed_profile_text_is_rejected_without_echoing_it(tmp_path, capsys) -> None:
    secret = "hf_" + "a" * 34
    profile = GOOD_PROFILE.replace("a free voice-dictation program.", "a free voice-dictation program. " + secret)
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    line = _line_of(profile, "Maintainer")
    assert f"{pf.PROFILE_DOC}:{line}: Hugging Face token (value not shown)" in _failures(err), err
    assert secret not in err


def test_a_private_local_path_in_the_proposed_profile_text_is_rejected(tmp_path, capsys) -> None:
    path = "/home/" + "jdoe" + "/yazses"
    profile = GOOD_PROFILE.replace("It is free.", "It is free. Built in " + path + ".")
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    line = _line_of(profile, "It is free.")
    assert f"{pf.PROFILE_DOC}:{line}: home-directory path" in _failures(err), err
    assert "jdoe" not in err


@pytest.mark.parametrize(
    ("profile", "needle"),
    [
        (None, f"{pf.PROFILE_DOC} is missing"),
        (GOOD_PROFILE.replace("## 1. Short bio (draft)\n", ""), "section '## 1. Short bio' is missing"),
        (GOOD_PROFILE.replace("## 2. About text (draft, first person)\n", ""), "section '## 2. About text' is missing"),
        (GOOD_PROFILE.replace("> Maintainer of YazSes, a free voice-dictation program.", "Maintainer of YazSes."),
         "has no proposed text"),
        (b"## 1. Short bio (draft)\n\n> \xff\n\n## 2. About text\n\n> ok\n", "is not valid UTF-8"),
    ],
)
def test_a_missing_or_unparseable_profile_section_is_an_error(profile, needle, tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    assert needle in _failures(err), err


def test_the_notes_and_tables_of_the_draft_are_not_scanned(tmp_path, capsys) -> None:
    notes = GOOD_PROFILE.replace(
        "Internal note, never scanned.",
        "Internal note at /home/" + "jdoe" + "/x and " + "hf_" + "a" * 34 + ".",
    ).replace("| x | y |", "| x | https://example.org/not-proposed |")
    code, err = _run(tmp_path, _manifest(), profile=notes, capsys=capsys)
    assert code == 0, err


@pytest.mark.parametrize(
    ("url", "needle"),
    [
        ("http://example.org/x", "uses http; use https"),
        ("https://localhost:8000/x", "points at a local host"),
        ("file:///etc/hosts", "uses a scheme that is not allowed"),
    ],
)
def test_an_external_link_in_the_proposed_text_follows_the_upload_rule(url, needle, tmp_path, capsys) -> None:
    profile = GOOD_PROFILE.replace("It is free.", "It is free: " + url)
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    line = _line_of(profile, "It is free")
    assert f"{pf.PROFILE_DOC}:{line}: " in _failures(err) and needle in _failures(err), err


# Obviously fake, and built here so that no secret-shaped string is written in this file.
FAKE_BODY = "Qz7Kv" * 7
FAKE_TOKEN = "hf_" + FAKE_BODY
FAKE_KEY = "sk-" + FAKE_BODY
FAKE_PASSWORD = "Wj4Xp" * 3


def _with_proposed(addition: str) -> str:
    """GOOD_PROFILE with `addition` on its own quoted line at the end of the About text."""
    return GOOD_PROFILE.replace("> It is free.\n", "> It is free.\n> ADDED " + addition + "\n")


@pytest.mark.parametrize(
    "addition",
    [
        "http://example.org/?t=" + FAKE_TOKEN,
        "http://bob:" + FAKE_PASSWORD + "@example.org/x",
        "https://localhost/" + FAKE_TOKEN,
        "https://localhost/" + FAKE_PASSWORD,
        "https://10.0.0.1/" + FAKE_PASSWORD,
        "[x](http://example.org/" + FAKE_PASSWORD + ")",
        "[x](docs/" + FAKE_PASSWORD + ")",
        "[x](//example.org/" + FAKE_PASSWORD + ")",
        "[x](" + FAKE_KEY + ":y)",
        FAKE_KEY + "://example.org/x",
        "<javascript:" + FAKE_PASSWORD + ">",
        "file:/" + FAKE_PASSWORD,
        "https://a\u2100b/" + FAKE_PASSWORD,
        "https://" + FAKE_PASSWORD + "%41/x",
        '<a href="//example.org/' + FAKE_PASSWORD + '">x</a>',
    ],
)
def test_no_part_of_a_rejected_proposed_text_is_printed(addition, tmp_path, capsys) -> None:
    profile = _with_proposed(addition)
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: profile}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(_manifest()), encoding="utf-8")
    code = pf.main(["--manifest", str(mpath), "--root", str(root), "--skip-export-check", "--print-plan"])
    captured = capsys.readouterr()
    assert code == 1, captured.err
    assert f"{pf.PROFILE_DOC}:{_line_of(profile, 'ADDED')}: " in _failures(captured.err), captured.err
    printed = (captured.out + captured.err).lower()
    for secret in (FAKE_BODY, FAKE_PASSWORD):
        for start in range(len(secret) - 4):
            assert secret[start:start + 5].lower() not in printed, captured.err
    assert "example.org" not in printed and "10.0.0.1" not in printed


@pytest.mark.parametrize(
    "tail",
    [
        "{secret}",  # a lazy continuation line: no marker, still inside the quote
        "      {secret}",
        " > {secret}",
        "   > {secret}",
        ">> {secret}",
        "\u00a0\n{secret}",  # a no-break space is not a blank line, so the quote goes on
        "still quoted\nand still {secret}",
    ],
)
@pytest.mark.parametrize("quoted", ["> Maintainer of YazSes, a free voice-dictation program.\n", "> It is free.\n"])
def test_every_line_that_renders_inside_a_proposed_quote_is_scanned(tail, quoted, tmp_path, capsys) -> None:
    profile = GOOD_PROFILE.replace(quoted, quoted + tail.format(secret=FAKE_TOKEN) + "\n")
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    assert f"{pf.PROFILE_DOC}:{_line_of(profile, FAKE_TOKEN)}: Hugging Face token (value not shown)" in err, err
    assert FAKE_BODY not in err


def test_a_quote_after_a_blank_line_in_a_proposed_section_is_scanned(tmp_path, capsys) -> None:
    profile = GOOD_PROFILE.replace("- Internal note, never scanned.\n", "- A note.\n\n  > " + FAKE_TOKEN + "\n")
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    assert f"{pf.PROFILE_DOC}:{_line_of(profile, FAKE_TOKEN)}: Hugging Face token" in err, err


_ABOUT = "## 2. About text (draft, first person)\n"
_TABLE = "## 3. Table\n"


@pytest.mark.parametrize(
    ("before", "inserted", "needle"),
    [
        (_TABLE, "## 1. Short bio (again)\n\n> MARK\n\n", "appears 2 times"),
        (_TABLE, "## 2. About text\n\nMARK\n\n", "appears 2 times"),
        (_TABLE, "<!--\n## 2. About text\n-->\n\n", "appears 2 times"),
        ("## 1. Short bio", "> MARK\n\n", "a quote outside the proposed sections"),
        ("| a | b |", "> MARK\n\n", "a quote outside the proposed sections"),
        ("| a | b |", "   > MARK\n\n", "a quote outside the proposed sections"),
        ("| a | b |", "    > MARK\n\n", "a quote outside the proposed sections"),
        ("| a | b |", "- > MARK\n\n", "a quote outside the proposed sections"),
        ("| a | b |", "1. > MARK\n\n", "a quote outside the proposed sections"),
        (_ABOUT, "## Interlude\n\n> MARK\n\n", "a quote outside the proposed sections"),
        (_ABOUT, "- > MARK\n\n", "a quote the check cannot parse"),
        (_ABOUT, "* 2) > MARK\n\n", "a quote the check cannot parse"),
        (_ABOUT, "-    item\n\n     > MARK\n\n", "a quote the check cannot parse"),
        (_ABOUT, "\t> MARK\n\n", "a quote the check cannot parse"),
        (_TABLE, "```\nMARK\n```\n\n", "a fenced block"),
        (_TABLE, "  ~~~\nMARK\n  ~~~\n\n", "a fenced block"),
        (_TABLE, "> ```\n> ## x\n> MARK\n> ```\n\n", "a fenced block"),
        (_TABLE, "- ```text\n  MARK\n  ```\n\n", "a fenced block"),
        ("Notes for the owner:", "```\n## x\n```\nMARK\n\n", "a fenced block"),
        (_TABLE, "<BlockQuote>MARK</blockquote>\n\n", "an HTML blockquote"),
        (_TABLE, "[home]: //host/MARK\n\n", "a link reference definition"),
        (_TABLE, "- [a\nlabel]: //host/MARK\n\n", "a link reference definition"),
    ],
)
def test_a_draft_the_check_cannot_parse_is_rejected(before, inserted, needle, tmp_path, capsys) -> None:
    assert before in GOOD_PROFILE
    profile = GOOD_PROFILE.replace(before, inserted.replace("MARK", FAKE_PASSWORD) + before, 1)
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    assert needle in _failures(err), err
    assert FAKE_PASSWORD not in err


def test_a_proposed_section_with_only_empty_quote_lines_has_no_text(tmp_path, capsys) -> None:
    profile = GOOD_PROFILE.replace("> Maintainer of YazSes, a free voice-dictation program.", ">\n>   ")
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    assert "has no proposed text" in _failures(err), err


@pytest.mark.parametrize(
    ("addition", "needle"),
    [
        ("http://[::1]/x", "uses http"),
        ("https://[::1]/x", "points at a local host"),
        ("https://[::1]:8000/x", "points at a local host"),
        ("`https://localhost`", "points at a local host"),
        ("**https://localhost**", "points at a local host"),
        ("_https://localhost_", "points at a local host"),
        ("(https://localhost).", "points at a local host"),
        ("https://127.0.0.1.", "points at"),
        ("https://localhost./x", "has a host the check cannot parse"),
        ("https://127.1/x", "has a host the check cannot parse"),
        ("https://%6cocalhost/x", "has a host the check cannot parse"),
        ("**https://localhost**/x", "has a host the check cannot parse"),
        ("https://localhost\\@example.org/", "contains a backslash"),
        ("https://a\u2100b/x", "cannot be parsed as a URL"),
        ("https://[::1/x", "points at a local host"),
        ("[x](https://[::1)", "cannot be parsed as a URL"),
        ("[x](//host/x)", "is protocol-relative"),
        ("![x](//host/x.png)", "is protocol-relative"),
        ("[a [nested] label](//host/x)", "is protocol-relative"),
        ("[x]( <//host/x> )", "is protocol-relative"),
        ("[x](\n> //host/x)", "is protocol-relative"),
        ("[x]: //host/x", "is protocol-relative"),
        ("[x](javascript:alert(1))", "uses a scheme that is not allowed"),
        ("[x](JavaScript&#58;alert)", "is not an absolute https link"),
        ("<javascript:alert>", "uses a scheme that is not allowed"),
        ("javascript:alert(1)", "uses a scheme that is not allowed"),
        ("file:/etc/hosts", "uses a scheme that is not allowed"),
        ("**FILE:/etc/hosts**", "uses a scheme that is not allowed"),
        ("[x](docs/page.md)", "is not an absolute https link"),
        ("[x](../README.md)", "is not an absolute https link"),
        ("[x](/etc/hosts)", "is not an absolute https link"),
        ("[x](#section)", "is not an absolute https link"),
        ("[x]()", "is not an absolute https link"),
        ("[x]: page.md", "is not an absolute https link"),
        ('<a href="https://example.org">x</a>', "raw HTML with attributes"),
        ("<img src=//host/x>", "raw HTML with attributes"),
        ("<a\n> href=//host/x>", "raw HTML with attributes"),
    ],
)
def test_a_bad_link_in_the_proposed_text_is_rejected(addition, needle, tmp_path, capsys) -> None:
    profile = _with_proposed(addition)
    code, err = _run(tmp_path, _manifest(), profile=profile, capsys=capsys)
    assert code == 1, err
    failures = _failures(err)
    assert needle in failures and f"{pf.PROFILE_DOC}:" in failures, err
    assert "Traceback" not in err


@pytest.mark.parametrize(
    "addition",
    [
        "(https://github.com/example/yazses).",
        "**https://example.org**",
        "`https://example.org/x`",
        "https://en.wikipedia.org/wiki/Speech_(recognition),",
        "[https://example.org](https://example.org/a)",
        "[x](https://example.org/a \"title\")",
        "[x](mailto:someone@example.org)",
        "<https://example.org/?a=b>",
        "https://[2606:4700::1111]/x",
        "`yazses remote <host>` sends usage data: none, from a profile: here",
    ],
)
def test_an_ordinary_link_in_the_proposed_text_passes(addition, tmp_path, capsys) -> None:
    code, err = _run(tmp_path, _manifest(), profile=_with_proposed(addition), capsys=capsys)
    assert code == 0, err


def test_an_upload_link_that_cannot_be_parsed_is_an_error_not_a_crash() -> None:
    kind, _, error = pf.resolve_reference("https://a\u2100b/x", "README.md", set())
    assert kind == "external" and error is not None and "cannot be parsed as a URL" in error


def test_the_dry_run_plan_never_lists_the_profile(tmp_path, capsys) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    _write_tree(root, _good_files())
    _write_tree(root, {pf.PROFILE_DOC: GOOD_PROFILE}, base="")
    mpath = root / "manifest.json"
    mpath.write_text(json.dumps(_manifest()), encoding="utf-8")
    code = pf.main(["--manifest", str(mpath), "--root", str(root), "--skip-export-check", "--print-plan"])
    out = capsys.readouterr().out
    assert code == 0
    assert "HF_PROFILE_TEXT" not in out and "hci-huggingface" not in out


def test_the_real_manifest_and_dry_run_never_name_the_profile(capsys) -> None:
    manifest = pf.load_manifest(pf.DEFAULT_MANIFEST)
    text = json.dumps(manifest)
    assert "HF_PROFILE_TEXT" not in text and "hci-huggingface" not in text
    for dest in manifest["destinations"].values():
        assert not dest["source_dir"].startswith("design"), dest["source_dir"]
    assert pf.main(["--skip-export-check", "--print-plan"]) == 0
    assert "HF_PROFILE_TEXT" not in capsys.readouterr().out
