#!/usr/bin/env python3
"""Offline, read-only validator for everything YazSes would put on the Hugging Face Hub.

``huggingface/manifest.json`` lists, per destination, the exact files that may ever be
uploaded. This script proves that list is safe and self-consistent *before* the one
workflow that can publish (``.github/workflows/huggingface-publish.yml``) is allowed to
use it. It never talks to the network and it cannot publish: it does not import
``huggingface_hub`` at all, and ``tests/test_hf_preflight.py`` asserts that.

    uv run python scripts/hf_preflight.py                       # validate everything
    uv run python scripts/hf_preflight.py --print-plan          # also list file -> repo
    uv run python scripts/hf_preflight.py --select showcase --require-approved
    uv run python scripts/hf_preflight.py --select showcase --require-approved \\
        --stage-dir "$RUNNER_TEMP/hf-stage"                     # copy ONLY the allowlist

What it checks, per selected destination (every failure is one precise line, and the
exit status is 1 if there is any):

* manifest schema, unknown keys, duplicate keys, unique repo ids and publisher names;
* every allowlist entry matches a real file, nothing is a symlink;
* no forbidden path segment (the private manuscript, design and strategy trees, agent
  config, VCS and CI directories), no dotfile, no PDF, no audio or video unless it is a
  tiny synthetic fixture the manifest names explicitly, no key or database file, and no
  suffix outside a default-deny list;
* per-file and per-destination size limits;
* no secret, token, private key, or home-directory path inside any file (the match is
  never printed);
* Space and Dataset card front matter (valid YAML, required keys, ``app_file`` and
  ``configs`` pointing at files that will be uploaded);
* every local reference in ``index.html``/CSS/Markdown resolves to a file that is in the
  upload set (not merely on disk), no root-absolute, ``file:``, ``http:`` or
  localhost links, and in-page ``#anchors`` exist;
* no HTML, CSS, SVG or JavaScript file contains a recognised way of loading from, or
  sending to, another server: a loading attribute (script, stylesheet, image, font, frame,
  form target), CSS ``url()``, ``@import`` or ``image-set()``, or a script import, worker,
  ``.src =``, ``setAttribute`` of a loading attribute, ``fetch``, ``sendBeacon``,
  ``WebSocket``, ``EventSource`` or ``XMLHttpRequest.open`` with the URL written out as a
  literal. A link a visitor clicks is fine. This is a text scan, so it is NOT complete: a
  URL built at run time or held in a variable is not seen, and a pass does not replace
  reading the code. A Space's ``requirements.txt`` may name packages and versions only,
  never a URL, a repository, a local path or a pip option;
* every uploaded Python file parses, and none contains a recognised form that gives a
  written-out remote address to a network call, runs curl or wget on one, or runs fetched
  content through exec or eval. This too is NOT complete, and model downloads through Hub
  library calls are not judged (the forms seen and not seen are in `check_external_code`);
* the proposed text of the personal profile draft (the quoted lines under its "Short bio"
  and "About text" sections, with the unmarked lines that continue them; its tables and
  notes are not scanned) has the same secret and private-path rules. A Markdown link there
  must be absolute and pass the external-link rule; bare URLs are judged by the same rule,
  bare ``file:``, ``javascript:`` and ``vbscript:`` addresses and HTML tags with attributes
  are refused, and nothing from the draft is printed. A missing or repeated section, a
  fenced block anywhere in the draft, an HTML blockquote, a link reference or footnote
  definition outside the proposed text, or a quote outside those sections or one the check
  cannot parse is an error. This matches source text: it does not decode character
  references or Markdown escapes, see bare ``www.`` addresses, or resolve a host name. The
  draft is in no destination and is never uploaded;
* the benchmark exporter's ``--check`` is current (a read-only subprocess);
* with ``--require-approved``: every selected destination is ``owner_approved`` and
  ``status == "live"``.

Exit status: 0 clean, 1 validation failures, 2 the manifest could not be read or the
command line was wrong.
"""

from __future__ import annotations

import argparse
import ast
import html.parser
import ipaddress
import json
import os
import posixpath
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urlsplit

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = REPO_ROOT / "huggingface" / "manifest.json"

# --- policy constants -------------------------------------------------------------
# These live in code, not in the manifest, so editing the manifest can never widen them.

#: Every uploadable directory lives under this prefix of the repository.
UPLOAD_ROOT = "huggingface"
#: Under UPLOAD_ROOT, these are reference copy and are never uploaded.
NEVER_UPLOAD = ("huggingface/profile",)
#: The personal profile draft. It is in no manifest destination and is never uploaded. Only
#: the quoted text under PROFILE_SECTIONS is proposed profile text and is checked.
PROFILE_DOC = "design/hci-huggingface/HF_PROFILE_TEXT.md"
PROFILE_SECTIONS = ("1. Short bio", "2. About text")
#: A file whose name (without its suffix) says it holds credentials is never uploaded, whatever is in it.
FORBIDDEN_NAME_STEMS = frozenset(
    {"credential", "credentials", "secret", "secrets", "token", "tokens", "password", "passwords", "passwd",
     "id_rsa", "id_ed25519", "id_ecdsa", "private", "apikey", "api_key", "api-key"}
)  # fmt: skip
#: A path segment that can never appear in an uploaded path, or in a source directory.
FORBIDDEN_SEGMENTS = frozenset(
    {
        "paper",
        "design",
        "strategy",
        ".claude",
        ".git",
        ".github",
        ".venv",
        "node_modules",
        "__pycache__",
        "secrets",
        "credentials",
    }
)
AUDIO_SUFFIXES = frozenset({".wav", ".flac", ".mp3", ".ogg", ".m4a", ".opus", ".aac", ".aiff"})
#: Video containers can carry speech too, so they are held to the audio rule.
VIDEO_SUFFIXES = frozenset({".mp4", ".webm", ".mkv", ".mov", ".avi"})
FORBIDDEN_SUFFIXES = frozenset(
    {
        ".pdf",
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".crt",
        ".db",
        ".sqlite",
        ".pyc",
        ".env",
    }
)
#: Default-deny: a suffix not listed here cannot be uploaded.
ALLOWED_SUFFIXES = frozenset(
    {
        ".md", ".html", ".css", ".js", ".json", ".csv", ".txt", ".py", ".yml", ".yaml",
        ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico", ".avif",
        ".woff", ".woff2", ".ttf",
    }
)  # fmt: skip
#: Exact file names that are allowed although they have no suffix. Deliberately a single
#: name: the benchmark dataset card tells users to run ``sha256sum -c SHA256SUMS``.
ALLOWED_BASENAMES = frozenset({"SHA256SUMS"})
TEXT_SUFFIXES = frozenset(
    {".md", ".html", ".css", ".js", ".json", ".csv", ".txt", ".py", ".yml", ".yaml", ".svg"}
)
#: The Hub validates a card's ``short_description`` at 60 characters and refuses the push.
MAX_SHORT_DESCRIPTION = 60
#: A manifest may lower a per-file limit but never raise it past this.
HARD_MAX_FILE_BYTES = 25 * 1024 * 1024
HARD_MAX_TOTAL_BYTES = 100 * 1024 * 1024
#: A synthetic audio fixture must be tiny.
MAX_AUDIO_FIXTURE_BYTES = 256 * 1024
#: Hub limit stated by huggingface_hub for a collection item note.
MAX_NOTE_CHARS = 500
#: Conservative: the Hub web form caps a collection description at 150 characters. This
#: is not documented in huggingface_hub, so it is held as a deliberate safety margin.
MAX_COLLECTION_DESCRIPTION_CHARS = 150

REPO_TYPES = ("space", "dataset", "model")
STATUSES = ("planned", "live")
SPACE_SDKS = ("static", "gradio", "streamlit", "docker")
ITEM_TYPES = ("model", "dataset", "space", "paper")

_REPO_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*$")
_PUBLISHER = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
#: A note written while an item was planned ("Planned: not published yet."). hf_collection.py
#: sends a live item's note verbatim to the public collection, so a leftover would tell every
#: visitor that a live page does not exist. Only these specific phrases: a looser match would
#: fire on an ordinary sentence.
_PLANNED_NOTE = re.compile(
    r"\bplanned\b(?:\s*[:\u2014]|\s+-)|\bnot\s+(?:yet\s+)?(?:published|indexed|live)\b", re.I
)

TOP_KEYS = {"schema_version", "_comment", "oidc_publisher", "destinations", "collection"}
DEST_REQUIRED = {
    "repo_id", "repo_type", "url", "source_dir", "files", "status", "owner_approved",
    "publisher", "delete_remote_files", "max_file_bytes", "required_card_keys",
}  # fmt: skip
DEST_OPTIONAL = {"export_check", "audio_fixtures", "card_only"}
COLLECTION_KEYS = {"owner", "owner_approved", "title", "description", "private", "items"}
ITEM_REQUIRED = {"type", "id", "status", "url", "destination", "note", "evidence"}
PUBLISHER_KEYS = {"provider", "repository", "branch", "workflow", "environment", "docs"}

# (label, compiled bytes regex). Matches are NEVER echoed, only file:line and the label.
LEAK_PATTERNS: tuple[tuple[str, re.Pattern[bytes]], ...] = (
    ("Hugging Face token", re.compile(rb"hf_[A-Za-z0-9]{20,}")),
    ("GitHub token", re.compile(rb"gh[pousr]_[A-Za-z0-9]{30,}")),
    ("GitHub fine-grained token", re.compile(rb"github_pat_[A-Za-z0-9_]{20,}")),
    ("sk- style API key", re.compile(rb"\bsk-[A-Za-z0-9_-]{20,}")),
    ("AWS access key id", re.compile(rb"\bAKIA[0-9A-Z]{16}\b")),
    ("Slack token", re.compile(rb"xox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private key block", re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")),
    ("JSON web token", re.compile(rb"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("npm token", re.compile(rb"\bnpm_[A-Za-z0-9]{30,}")),
    ("PyPI token", re.compile(rb"\bpypi-[A-Za-z0-9_-]{30,}")),
    ("Google API key", re.compile(rb"\bAIza[0-9A-Za-z_-]{35}")),
    ("credentials in a URL", re.compile(rb"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
    (
        "bearer credential",
        re.compile(rb"(?i)authorization:\s*bearer\s+[A-Za-z0-9._-]{16,}"),
    ),
    (
        "secret assignment",
        # Any name that contains one of these words (OPENAI_API_KEY, SECRET_KEY, client_secret,
        # AWS_SECRET_ACCESS_KEY, a quoted JSON key), followed by a 16-character value with no spaces.
        re.compile(
            rb"(?i)(?<![A-Za-z0-9])[A-Za-z0-9_-]*"
            rb"(?:API[_-]?KEY|SECRET|TOKEN|PASSWORD|PASSWD|ACCESS[_-]?KEY|PRIVATE[_-]?KEY)"
            rb"[A-Za-z0-9_-]*['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+=]{16,}"
        ),
    ),
    (
        "home-directory path",
        re.compile(
            rb"(?:/home|/Users)/(?!(?:user|username|you|yourname|name|runner|yazses)\b)"
            rb"[A-Za-z_][A-Za-z0-9._-]*"
        ),
    ),
    (
        "Windows user path",
        re.compile(rb"[A-Za-z]:\\Users\\(?!user\b|username\b|you\b)[A-Za-z_][^\\\s]*\\"),
    ),
    ("work or legacy mailbox", re.compile(rb"(?i)@e4company\.com|@(?:[a-z0-9-]+\.)?unibo\.it")),
)


# --- results ---------------------------------------------------------------------


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def error(self, where: str, message: str) -> None:
        self.errors.append(f"{where}: {message}")

    def warn(self, where: str, message: str) -> None:
        self.warnings.append(f"{where}: {message}")


class ManifestError(Exception):
    """The manifest could not be read as strict JSON."""


def _no_duplicate_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise ManifestError(f"duplicate JSON key {key!r}")
        out[key] = value
    return out


def load_manifest(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ManifestError(f"cannot read {path}: {exc.strerror or exc}") from exc
    try:
        data = json.loads(text, object_pairs_hook=_no_duplicate_pairs)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError(f"{path} must contain a JSON object")
    return data


# --- derived names (also used by the workflow tests) --------------------------------


def oidc_resource(dest: dict) -> str:
    """The `resource` a Trusted Publisher token is scoped to (HF docs, trusted-publishers)."""
    repo_type, repo_id = dest["repo_type"], dest["repo_id"]
    return {"space": f"spaces/{repo_id}", "dataset": f"datasets/{repo_id}"}.get(
        repo_type, repo_id
    )


def hub_url(repo_type: str, repo_id: str) -> str:
    prefix = {"space": "spaces/", "dataset": "datasets/", "paper": "papers/"}.get(repo_type, "")
    return f"https://huggingface.co/{prefix}{repo_id}"


# --- schema ----------------------------------------------------------------------


def _is_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_relative_path(where: str, value: str, report: Report, *, allow_glob: bool) -> bool:
    if "\\" in value or value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        report.error(where, f"{value!r} must be a relative POSIX path")
        return False
    parts = value.split("/")
    if value.endswith("/"):
        parts = parts[:-1]
    if not parts or any(p in ("", ".", "..") for p in parts):
        report.error(where, f"{value!r} has an empty, '.' or '..' segment")
        return False
    if not allow_glob and any(ch in value for ch in "*?["):
        report.error(where, f"{value!r} may not contain wildcards")
        return False
    return True


def validate_schema(manifest: dict, report: Report) -> None:
    for key in manifest:
        if key not in TOP_KEYS:
            report.error("manifest", f"unknown top-level key {key!r}")
    if manifest.get("schema_version") != 1:
        report.error("manifest", "schema_version must be 1")

    publisher = manifest.get("oidc_publisher")
    if not isinstance(publisher, dict):
        report.error("oidc_publisher", "missing or not an object")
    else:
        for key in publisher:
            if key not in PUBLISHER_KEYS:
                report.error("oidc_publisher", f"unknown key {key!r}")
        for key in ("provider", "repository", "branch", "workflow", "environment"):
            if not _is_str(publisher.get(key)):
                report.error("oidc_publisher", f"{key} must be a non-empty string")
        if publisher.get("provider") != "github-actions":
            report.error("oidc_publisher", "provider must be 'github-actions'")

    dests = manifest.get("destinations")
    if not isinstance(dests, dict) or not dests:
        report.error("destinations", "must be a non-empty object")
        dests = {}

    seen_repo: dict[str, str] = {}
    seen_pub: dict[str, str] = {}
    source_dirs: dict[str, str] = {}
    for name, dest in dests.items():
        where = f"destination {name}"
        if not re.match(r"^[a-z0-9][a-z0-9-]*$", name):
            report.error(where, "name must be lowercase letters, digits and hyphens")
        if not isinstance(dest, dict):
            report.error(where, "must be an object")
            continue
        missing = DEST_REQUIRED - dest.keys()
        if missing:
            report.error(where, f"missing keys {sorted(missing)}")
        unknown = dest.keys() - DEST_REQUIRED - DEST_OPTIONAL
        if unknown:
            report.error(where, f"unknown keys {sorted(unknown)}")
        _validate_destination_fields(name, dest, report, seen_repo, seen_pub, source_dirs)

    dirs = sorted(source_dirs.items())
    for i, (a, name_a) in enumerate(dirs):
        for b, name_b in dirs[i + 1 :]:
            if b == a or b.startswith(a + "/"):
                report.error(
                    "destinations",
                    f"{name_a} ({a}) and {name_b} ({b}) overlap; source directories must be disjoint",
                )

    collection = manifest.get("collection")
    if collection is not None:
        _validate_collection(collection, dests, report)
    else:
        report.error("collection", "missing")


def _validate_destination_fields(
    name: str,
    dest: dict,
    report: Report,
    seen_repo: dict[str, str],
    seen_pub: dict[str, str],
    source_dirs: dict[str, str],
) -> None:
    where = f"destination {name}"
    repo_id = dest.get("repo_id")
    if not isinstance(repo_id, str) or not _REPO_ID.match(repo_id):
        report.error(where, f"repo_id {repo_id!r} must look like 'owner/name'")
    elif repo_id.lower() in seen_repo:
        report.error(where, f"repo_id {repo_id!r} duplicates destination {seen_repo[repo_id.lower()]}")
    else:
        seen_repo[repo_id.lower()] = name

    if dest.get("repo_type") not in REPO_TYPES:
        report.error(where, f"repo_type must be one of {REPO_TYPES}")
    if dest.get("status") not in STATUSES:
        report.error(where, f"status must be one of {STATUSES}")
    if not isinstance(dest.get("owner_approved"), bool):
        report.error(where, "owner_approved must be true or false")
    if dest.get("delete_remote_files") is not False:
        report.error(
            where,
            "delete_remote_files must be false: the publish workflow never deletes remote files",
        )

    publisher = dest.get("publisher")
    if not isinstance(publisher, str) or not _PUBLISHER.match(publisher):
        report.error(where, "publisher must be a lowercase slug (3-64 chars)")
    elif publisher in seen_pub:
        report.error(where, f"publisher {publisher!r} is shared with {seen_pub[publisher]}; each destination needs its own")
    else:
        seen_pub[publisher] = name

    cap = dest.get("max_file_bytes")
    if not isinstance(cap, int) or isinstance(cap, bool) or not 0 < cap <= HARD_MAX_FILE_BYTES:
        report.error(where, f"max_file_bytes must be an integer in 1..{HARD_MAX_FILE_BYTES}")

    keys = dest.get("required_card_keys")
    if not isinstance(keys, list) or not keys or not all(_is_str(k) for k in keys):
        report.error(where, "required_card_keys must be a non-empty list of strings")

    url, status = dest.get("url"), dest.get("status")
    if status == "planned" and url is not None:
        report.error(where, "a planned destination must have url null (a URL is a claim; verify first)")
    if status == "live":
        expected = hub_url(str(dest.get("repo_type")), str(repo_id))
        if url != expected:
            report.error(where, f"a live destination's url must be {expected!r}, got {url!r}")

    src = dest.get("source_dir")
    if not isinstance(src, str) or not _check_relative_path(where, str(src), report, allow_glob=False):
        report.error(where, "source_dir must be a relative path")
    else:
        src = src.rstrip("/")
        segments = src.split("/")
        if not src.startswith(UPLOAD_ROOT + "/"):
            report.error(where, f"source_dir {src!r} must be a subdirectory of {UPLOAD_ROOT}/")
        bad = FORBIDDEN_SEGMENTS.intersection(segments)
        if bad:
            report.error(where, f"source_dir contains forbidden segment(s) {sorted(bad)}")
        for blocked in NEVER_UPLOAD:
            if src == blocked or src.startswith(blocked + "/"):
                report.error(where, f"source_dir {src!r} is reference copy and is never uploaded")
        source_dirs[src] = name

    files = dest.get("files")
    if not isinstance(files, list) or not files or not all(isinstance(f, str) for f in files):
        report.error(where, "files must be a non-empty list of strings")
    else:
        for entry in files:
            _check_relative_path(f"{where} files", entry, report, allow_glob=True)

    card_only = dest.get("card_only")
    if card_only is not None:
        if card_only is not True or dest.get("repo_type") != "space" or not str(repo_id).endswith("/README"):
            report.error(where, "card_only may only be true, on a Space whose repo_id is '<org>/README'")

    check = dest.get("export_check")
    if check is not None:
        ok = (
            isinstance(check, list)
            and len(check) == 2
            and isinstance(check[0], str)
            and re.match(r"^scripts/[A-Za-z0-9_.-]+\.py$", check[0])
            and check[1] == "--check"
        )
        if not ok:
            report.error(where, 'export_check must be ["scripts/<name>.py", "--check"]')

    fixtures = dest.get("audio_fixtures", [])
    if not isinstance(fixtures, list):
        report.error(where, "audio_fixtures must be a list")
    else:
        for fx in fixtures:
            if not (
                isinstance(fx, dict)
                and set(fx) == {"path", "synthetic"}
                and isinstance(fx["path"], str)
                and fx["synthetic"] is True
            ):
                report.error(
                    where,
                    'each audio fixture must be {"path": ..., "synthetic": true}; '
                    "real recordings are never allowed",
                )


def _validate_collection(collection: object, dests: dict, report: Report) -> None:
    where = "collection"
    if not isinstance(collection, dict):
        report.error(where, "must be an object")
        return
    for key in collection:
        if key not in COLLECTION_KEYS:
            report.error(where, f"unknown key {key!r}")
    owner = collection.get("owner")
    if not isinstance(owner, str) or not _OWNER.match(owner):
        report.error(where, "owner must be a Hub user or organisation name")
    if not isinstance(collection.get("owner_approved"), bool):
        report.error(where, "owner_approved must be true or false")
    if not _is_str(collection.get("title")):
        report.error(where, "title must be a non-empty string")
    desc = collection.get("description")
    if not _is_str(desc):
        report.error(where, "description must be a non-empty string")
    elif len(desc) > MAX_COLLECTION_DESCRIPTION_CHARS:
        report.error(
            where,
            f"description is {len(desc)} characters; keep it within "
            f"{MAX_COLLECTION_DESCRIPTION_CHARS} (conservative Hub form limit)",
        )
    if not isinstance(collection.get("private", False), bool):
        report.error(where, "private must be true or false")
    items = collection.get("items")
    if not isinstance(items, list) or not items:
        report.error(where, "items must be a non-empty list")
        return
    seen: set[tuple[str, str]] = set()
    for index, item in enumerate(items):
        iw = f"collection item #{index + 1}"
        if not isinstance(item, dict):
            report.error(iw, "must be an object")
            continue
        missing = ITEM_REQUIRED - item.keys()
        unknown = item.keys() - ITEM_REQUIRED
        if missing:
            report.error(iw, f"missing keys {sorted(missing)}")
        if unknown:
            report.error(iw, f"unknown keys {sorted(unknown)}")
        itype, iid, status = item.get("type"), item.get("id"), item.get("status")
        if itype not in ITEM_TYPES:
            report.error(iw, f"type must be one of {ITEM_TYPES}")
        if not _is_str(iid):
            report.error(iw, "id must be a non-empty string")
            continue
        iw = f"collection item {iid}"
        key = (str(itype), str(iid).lower())
        if key in seen:
            report.error(iw, "duplicate item")
        seen.add(key)
        if status not in STATUSES:
            report.error(iw, f"status must be one of {STATUSES}")
        note = item.get("note")
        if not _is_str(note):
            report.error(iw, "note must be a non-empty string")
        elif len(note) > MAX_NOTE_CHARS:
            report.error(iw, f"note is {len(note)} characters; the Hub allows {MAX_NOTE_CHARS}")
        url = item.get("url")
        if status == "planned" and url is not None:
            report.error(iw, "a planned item must have url null (a URL is a claim; verify first)")
        if status == "live":
            expected = hub_url(str(itype), iid)
            if url != expected:
                report.error(iw, f"a live item's url must be {expected!r}, got {url!r}")
            if not _is_str(item.get("evidence")):
                report.error(iw, "a live item needs evidence (how its existence was verified)")
            stale = _PLANNED_NOTE.search(note) if _is_str(note) else None
            if stale:
                report.error(
                    iw, f"is live but its note still says {stale.group(0)!r}; the note is shown "
                    "on the public collection, so rewrite it for the live item"
                )
        dest_name = item.get("destination")
        if dest_name is not None:
            dest = dests.get(dest_name)
            if not isinstance(dest, dict):
                report.error(iw, f"destination {dest_name!r} is not in the manifest")
                continue
            if dest.get("repo_id") != iid or dest.get("repo_type") != itype:
                report.error(iw, f"does not match destination {dest_name} ({dest.get('repo_type')} {dest.get('repo_id')})")
            if status == "live" and dest.get("status") != "live":
                report.error(iw, f"is live but destination {dest_name} is {dest.get('status')}")


# --- selection -------------------------------------------------------------------


class SelectionError(Exception):
    pass


def select_destinations(manifest: dict, target: str, *, require_approved: bool) -> list[str]:
    """Resolve `--select`. `all-approved` is the publishable set; a named target must
    itself be publishable when `require_approved` is set."""
    dests = manifest["destinations"]
    if target == "all":
        names = sorted(dests)
    elif target == "all-approved":
        names = sorted(n for n, d in dests.items() if d["owner_approved"] is True and d["status"] == "live")
        if require_approved and not names:
            raise SelectionError(
                "no destination is both owner_approved and live; nothing to publish "
                "(edit huggingface/manifest.json in a reviewed commit to approve one)"
            )
    elif target in dests:
        names = [target]
    else:
        raise SelectionError(f"unknown destination {target!r}; choose one of {sorted(dests)}")
    if require_approved:
        for name in names:
            dest = dests[name]
            if dest["owner_approved"] is not True:
                raise SelectionError(
                    f"destination {name} has owner_approved=false; refusing to select it for publishing"
                )
            if dest["status"] != "live":
                raise SelectionError(
                    f"destination {name} has status={dest['status']}; the Hub repository must exist "
                    "and be set to live before publishing"
                )
    return names


# --- file resolution -------------------------------------------------------------


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def symlink_on_path(base: Path, path: Path) -> str | None:
    """The first component of `path` below `base` that is a symlink, as a POSIX path, or None.

    Checking only the final component is not enough: `glob("*/x")` and a plain `dir/x` both follow a
    symlinked parent directory, so a link planted in the tree could stage files from anywhere.
    """
    current = base
    for part in path.relative_to(base).parts:
        current = current / part
        if current.is_symlink():
            return current.relative_to(base).as_posix()
    return None


def resolve_files(root: Path, name: str, dest: dict, report: Report) -> list[str]:
    """Allowlist -> sorted list of POSIX paths relative to source_dir. Reports problems."""
    where = f"destination {name}"
    source = root / dest["source_dir"]
    if symlink_on_path(root, source) is not None or not source.is_dir():
        report.error(where, f"source_dir {dest['source_dir']} is not a directory in the working tree")
        return []
    found: set[str] = set()
    matched: set[str] = set()  # files matched by the entry currently being resolved

    def add_file(path: Path) -> None:
        rel = path.relative_to(source).as_posix()
        link = symlink_on_path(source, path)
        if link is not None:
            via = "" if link == rel else f" (through the symlink {link})"
            report.error(where, f"{rel} is a symlink{via}; links are never uploaded")
            return
        if path.is_file():
            found.add(rel)
            matched.add(rel)

    for entry in dest["files"]:
        matched.clear()
        errors_before = len(report.errors)
        if entry.endswith("/"):
            base = source / entry.rstrip("/")
            link = symlink_on_path(source, base)
            if link is not None:
                report.error(where, f"allowlisted directory {entry} is, or sits under, the symlink {link}; links are never uploaded")
                continue
            if not base.is_dir():
                report.error(where, f"allowlisted directory {entry} does not exist")
                continue
            for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
                for d in list(dirnames):
                    if (Path(dirpath) / d).is_symlink():
                        report.error(where, f"{(Path(dirpath) / d).relative_to(source).as_posix()} is a symlinked directory")
                        dirnames.remove(d)
                for filename in filenames:
                    add_file(Path(dirpath) / filename)
        elif any(ch in entry for ch in "*?["):
            for path in sorted(source.glob(entry)):
                add_file(path)
        else:
            path = source / entry
            if not (path.is_file() or path.is_symlink()):
                report.error(where, f"allowlisted file {entry} does not exist under {dest['source_dir']}")
                continue
            add_file(path)
        if not matched and len(report.errors) == errors_before:
            report.error(where, f"allowlist entry {entry!r} matched no files")
    return sorted(found)


def unlisted_files(root: Path, dest: dict, listed: list[str]) -> list[str]:
    """Files sitting in source_dir that the allowlist does not cover (informational)."""
    source = root / dest["source_dir"]
    listed_set = set(listed)
    extra = []
    for path in sorted(source.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        if path.is_file() and path.relative_to(source).as_posix() not in listed_set:
            extra.append(path.relative_to(source).as_posix())
    return extra


# --- per-file checks -------------------------------------------------------------


def check_paths_and_sizes(
    root: Path, name: str, dest: dict, files: list[str], report: Report
) -> None:
    where = f"destination {name}"
    source = root / dest["source_dir"]
    cap = min(dest["max_file_bytes"], HARD_MAX_FILE_BYTES)
    fixtures = {fx["path"] for fx in dest.get("audio_fixtures", []) if isinstance(fx, dict)}
    for fixture in sorted(fixtures - set(files)):
        report.error(where, f"audio fixture {fixture} is not in the upload set")
    total = 0
    for rel in files:
        full = f"{dest['source_dir']}/{rel}"
        parts = rel.split("/")
        bad = FORBIDDEN_SEGMENTS.intersection(parts)
        if bad:
            report.error(where, f"{full}: forbidden path segment(s) {sorted(bad)}")
        if any(p.startswith(".") for p in parts):
            report.error(where, f"{full}: dotfiles are never uploaded")
        if posixpath.splitext(parts[-1])[0].lower() in FORBIDDEN_NAME_STEMS:
            report.error(where, f"{full}: a file named like a credential is never uploaded")
        suffix = posixpath.splitext(parts[-1])[1].lower()
        size = (source / rel).stat().st_size
        total += size
        if suffix in AUDIO_SUFFIXES or suffix in VIDEO_SUFFIXES:
            if rel not in fixtures:
                report.error(
                    where,
                    f"{full}: audio/video is never uploaded unless the manifest names it as a "
                    "synthetic audio_fixture",
                )
            elif size > MAX_AUDIO_FIXTURE_BYTES:
                report.error(where, f"{full}: audio fixture is {size} bytes; limit {MAX_AUDIO_FIXTURE_BYTES}")
        elif suffix in FORBIDDEN_SUFFIXES or parts[-1].lower().startswith(".env"):
            report.error(where, f"{full}: files of type {suffix or parts[-1]!r} are never uploaded")
        elif suffix not in ALLOWED_SUFFIXES and parts[-1] not in ALLOWED_BASENAMES:
            report.error(where, f"{full}: suffix {suffix!r} is not in the upload allowlist")
        if size > cap:
            report.error(where, f"{full}: {size} bytes exceeds the {cap} byte limit")
    if total > HARD_MAX_TOTAL_BYTES:
        report.error(where, f"upload set is {total} bytes; limit {HARD_MAX_TOTAL_BYTES}")


def scan_for_leaks(root: Path, name: str, dest: dict, files: list[str], report: Report) -> None:
    source = root / dest["source_dir"]
    for rel in files:
        data = (source / rel).read_bytes()
        suffix = posixpath.splitext(rel)[1].lower()
        if suffix in TEXT_SUFFIXES:
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                report.error(f"destination {name}", f"{dest['source_dir']}/{rel}: not valid UTF-8")
        for label, pattern in LEAK_PATTERNS:
            for match in pattern.finditer(data):
                line = data.count(b"\n", 0, match.start()) + 1
                report.error(
                    f"destination {name}",
                    f"{dest['source_dir']}/{rel}:{line}: {label} (value not shown)",
                )
                break  # one report per pattern per file is enough


# --- cards -----------------------------------------------------------------------


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys instead of keeping the last."""


def _construct_unique_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False):
    seen: set = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {key!r}", key_node.start_mark
            )
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)

_FRONT_MATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


def parse_front_matter(text: str) -> dict:
    """Return the card's YAML front matter. Raises ValueError with a precise message."""
    match = _FRONT_MATTER.match(text.lstrip("﻿"))
    if not match:
        raise ValueError("no YAML front matter (the file must start with a '---' block)")
    try:
        data = yaml.load(match.group(1), Loader=_StrictLoader)
    except yaml.YAMLError as exc:
        raise ValueError(f"front matter is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("front matter must be a YAML mapping")
    return data


def _matches_any(rel_patterns: list[str], files: list[str]) -> list[str]:
    """Patterns (card data_files style) that match no uploaded file."""
    unmatched = []
    for pattern in rel_patterns:
        pattern = pattern[2:] if pattern.startswith("./") else pattern
        regex = _glob_to_regex(pattern)
        if not any(regex.match(f) for f in files):
            unmatched.append(pattern)
    return unmatched


def _data_file_patterns(value: object) -> list[str] | None:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    if isinstance(value, list) and all(isinstance(v, dict) and "path" in v for v in value):
        out = []
        for v in value:
            p = _data_file_patterns(v["path"])
            if p is None:
                return None
            out.extend(p)
        return out
    return None


def check_card(root: Path, name: str, dest: dict, files: list[str], report: Report) -> None:
    where = f"destination {name}"
    if "README.md" not in files:
        report.error(where, "README.md (the Hub card) must be in the upload set")
        return
    full = f"{dest['source_dir']}/README.md"
    text = (root / dest["source_dir"] / "README.md").read_text(encoding="utf-8", errors="replace")
    try:
        card = parse_front_matter(text)
    except ValueError as exc:
        report.error(where, f"{full}: {exc}")
        return
    for key in dest["required_card_keys"]:
        if card.get(key) in (None, "", [], {}):
            report.error(where, f"{full}: front matter is missing required key {key!r}")
    kind = dest["repo_type"]
    short = card.get("short_description")
    if short is not None and (not isinstance(short, str) or len(short) > MAX_SHORT_DESCRIPTION):
        # The Hub rejects the push ("Too big: expected string to have <=60 characters").
        report.error(
            where,
            f"{full}: short_description must be a string of at most {MAX_SHORT_DESCRIPTION} "
            f"characters (it is {len(short) if isinstance(short, str) else type(short).__name__})",
        )
    if kind == "space":
        if not _is_str(card.get("title")):
            report.error(where, f"{full}: Space card needs a non-empty 'title'")
        sdk = card.get("sdk")
        if sdk not in SPACE_SDKS:
            report.error(where, f"{full}: Space card 'sdk' must be one of {SPACE_SDKS}, got {sdk!r}")
        elif sdk == "static" and dest.get("card_only") is True:
            pass  # an organisation card: the Hub renders README.md alone, no page file needed
        elif sdk == "static":
            entry = card.get("app_file", "index.html")
            if entry not in files:
                report.error(where, f"{full}: static Space needs {entry!r} in the upload set")
        elif sdk in ("gradio", "streamlit"):
            app_file = card.get("app_file")
            if not _is_str(app_file):
                report.error(where, f"{full}: Space card needs 'app_file' for sdk {sdk}")
            elif app_file not in files:
                report.error(where, f"{full}: app_file {app_file!r} is not in the upload set")
        elif _is_str(card.get("app_file")) and card["app_file"] not in files:
            report.error(where, f"{full}: app_file {card['app_file']!r} is not in the upload set")
    elif kind == "dataset":
        license_value = card.get("license")
        if not (_is_str(license_value) or (isinstance(license_value, list) and license_value)):
            report.error(where, f"{full}: Dataset card needs a 'license'")
        configs = card.get("configs")
        if not isinstance(configs, list) or not configs:
            report.error(where, f"{full}: Dataset card needs a non-empty 'configs' list")
        else:
            for config in configs:
                if not isinstance(config, dict) or not _is_str(config.get("config_name")):
                    report.error(where, f"{full}: every config needs a 'config_name'")
                    continue
                cname = config["config_name"]
                data_files = config.get("data_files")
                patterns: list[str] | None
                if isinstance(data_files, dict):
                    patterns = []
                    for split in data_files.values():
                        got = _data_file_patterns(split)
                        patterns = None if (got is None or patterns is None) else patterns + got
                else:
                    patterns = _data_file_patterns(data_files)
                if not patterns:
                    report.error(where, f"{full}: config {cname!r} needs 'data_files'")
                    continue
                for missing in _matches_any(patterns, files):
                    report.error(
                        where,
                        f"{full}: config {cname!r} data_files {missing!r} matches no uploaded file",
                    )


# --- references ------------------------------------------------------------------

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
# A quoted url() may hold parentheses and the other quote; an unquoted one may not.
_CSS_URL = re.compile(
    r"""url\(\s*(?P<q>['"])?(?P<ref>(?(q)(?:(?!(?P=q))[^\\\n]|\\.)+|[^)'"]+?))(?(q)(?P=q))\s*\)""",
    re.IGNORECASE,
)
_CSS_IMPORT = re.compile(r"""@import\s*(['"])(?P<ref>[^'"]+)\1""", re.IGNORECASE)
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
_URL_ATTRS = {"href", "src", "poster", "data", "xlink:href", "data-src"}


class _HtmlRefs(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[tuple[str, int]] = []
        self.ids: set[str] = set()
        self._style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self.getpos()[0]
        for key, value in attrs:
            if value is None:
                continue
            if key in ("id", "name"):
                self.ids.add(value)
            elif key in _URL_ATTRS:
                self.refs.append((value, line))
            elif key in ("srcset", "data-srcset"):
                for candidate in value.split(","):
                    token = candidate.strip().split(" ")[0]
                    if token:
                        self.refs.append((token, line))
            elif key == "style":
                self.refs.extend((m.group("ref"), line) for m in _CSS_URL.finditer(value))
        if tag == "style":
            self._style = True

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._style = False

    def handle_data(self, data: str) -> None:
        if self._style:
            line = self.getpos()[0]
            self.refs.extend((m.group("ref"), line) for m in _CSS_URL.finditer(data))


_BAD_SCHEME = "uses a scheme that is not allowed"
_BAD_URL = "cannot be parsed as a URL"


def _external_problem(ref: str) -> str | None:
    """What is wrong with an absolute URL, in words that repeat no part of it. None if fine."""
    try:
        parts = urlsplit(ref)
        host = (parts.hostname or "").lower()
    except ValueError:
        return _BAD_URL
    scheme = parts.scheme.lower()
    if scheme in ("mailto", "tel", "data"):
        return None
    if scheme not in ("http", "https"):
        return _BAD_SCHEME
    if scheme == "http":
        return "uses http; use https"
    if not host or host in _LOCAL_HOSTS or host.endswith(".local") or host.endswith(".localhost"):
        return "points at a local host"
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None
    if address.is_private or address.is_loopback or address.is_link_local:
        return "points at a private address"
    return None


def _classify_external(ref: str) -> str | None:
    """Return an error message for a bad absolute URL in an upload, or None if it is fine."""
    problem = _external_problem(ref)
    if problem is None:
        return None
    if problem == _BAD_SCHEME:
        return f"scheme {urlsplit(ref).scheme.lower()}: is not allowed in a published page"
    return f"{ref} {problem}"


def resolve_reference(
    ref: str, base_file: str, files: set[str]
) -> tuple[str, str | None, str | None]:
    """Classify one reference found in `base_file` (a path relative to source_dir).

    Returns (kind, target_file, error) where kind is one of: skip, fragment, external,
    local. `error` is a message when the reference is broken.
    """
    ref = ref.strip()
    if not ref:
        return "skip", None, None
    if ref.startswith("#"):
        return "fragment", base_file, None
    if ref.startswith("//"):
        return "external", None, f"{ref} is protocol-relative; use https://"
    if _SCHEME.match(ref):
        return "external", None, _classify_external(ref)
    if ref.startswith("/"):
        return "local", None, f"{ref} is root-absolute; use a relative path so the page works from any base"
    parts = urlsplit(ref)
    path = unquote(parts.path)
    if not path:
        return "skip", None, None
    base_dir = posixpath.dirname(base_file)
    target = posixpath.normpath(posixpath.join(base_dir, path))
    if target == ".." or target.startswith("../"):
        return "local", None, f"{ref} escapes the upload directory"
    if path.endswith("/") or target in ("", "."):
        target = posixpath.join(target, "index.html") if target not in ("", ".") else "index.html"
    if target not in files:
        return "local", None, f"{ref} -> {target} is not in the upload set"
    return "local", target, None


def check_references(root: Path, name: str, dest: dict, files: list[str], report: Report) -> None:
    where = f"destination {name}"
    source = root / dest["source_dir"]
    fileset = set(files)
    ids: dict[str, set[str]] = {}
    html_refs: dict[str, list[tuple[str, int]]] = {}
    for rel in files:
        if rel.endswith((".html", ".htm")):
            parser = _HtmlRefs()
            parser.feed((source / rel).read_text(encoding="utf-8", errors="replace"))
            parser.close()
            ids[rel] = parser.ids
            html_refs[rel] = parser.refs

    def check(rel: str, ref: str, line: int, *, fragments: bool) -> None:
        full = f"{dest['source_dir']}/{rel}:{line}"
        kind, target, error = resolve_reference(ref, rel, fileset)
        if error:
            report.error(where, f"{full}: {error}")
            return
        fragment = urlsplit(ref.strip()).fragment
        if kind in ("fragment", "local") and fragment and target in ids and fragments:
            if unquote(fragment) not in ids[target]:
                report.error(where, f"{full}: #{fragment} does not exist in {target}")

    for rel, refs in html_refs.items():
        for ref, line in refs:
            check(rel, ref, line, fragments=True)

    for rel in files:
        text_suffix = posixpath.splitext(rel)[1].lower()
        if text_suffix == ".css":
            text = (source / rel).read_text(encoding="utf-8", errors="replace")
            for match in list(_CSS_URL.finditer(text)) + list(_CSS_IMPORT.finditer(text)):
                line = text.count("\n", 0, match.start()) + 1
                check(rel, match.group("ref"), line, fragments=False)
        elif text_suffix == ".md":
            _check_markdown(source, dest, rel, fileset, ids, where, report)


_MD_FENCE = re.compile(r"^(```|~~~).*?^\1[ \t]*$", re.DOTALL | re.MULTILINE)
_MD_INLINE_CODE = re.compile(r"`[^`\n]*`")
_MD_LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)")
_MD_REF_DEF = re.compile(r"^\s{0,3}\[[^\]\n]+\]:\s*<?(\S+?)>?(?:\s+.*)?$", re.MULTILINE)
_MD_HTML_ATTR = re.compile(r"""\b(?:src|href)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_MD_HEADING = re.compile(r"^#{1,6}[ \t]+(.+?)[ \t#]*$", re.MULTILINE)


def _slug(heading: str) -> str:
    text = re.sub(r"[`*_]", "", heading).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return re.sub(r"\s", "-", text)


def _check_markdown(
    source: Path,
    dest: dict,
    rel: str,
    fileset: set[str],
    html_ids: dict[str, set[str]],
    where: str,
    report: Report,
) -> None:
    text = (source / rel).read_text(encoding="utf-8", errors="replace")
    body = _FRONT_MATTER.sub("", text.lstrip("﻿"), count=1)
    body = _MD_FENCE.sub("", body)
    anchors = {_slug(m.group(1)) for m in _MD_HEADING.finditer(body)}
    body = _MD_INLINE_CODE.sub("", body)
    candidates: list[tuple[str, int]] = []
    for regex in (_MD_LINK, _MD_REF_DEF, _MD_HTML_ATTR):
        for match in regex.finditer(body):
            candidates.append((match.group(1), body.count("\n", 0, match.start()) + 1))
    for ref, line in candidates:
        full = f"{dest['source_dir']}/{rel}"
        kind, target, error = resolve_reference(ref, rel, fileset)
        if error:
            report.error(where, f"{full}: {error}")
            continue
        fragment = urlsplit(ref.strip()).fragment
        if fragment and kind == "fragment" and unquote(fragment).lower() not in anchors:
            report.warn(where, f"{full}: #{fragment} matches no heading (card anchors are heading slugs)")
        elif fragment and kind == "local" and target in html_ids and unquote(fragment) not in html_ids[target]:
            report.error(where, f"{full}: #{fragment} does not exist in {target}")


# --- external code ---------------------------------------------------------------
# No manifest switch: a published page is self-contained, and a Space installs only named
# packages. For pages this is a text scan for the forms listed below, not a browser and not
# a JavaScript or CSS parser, so a clean result does not prove that a page makes no request.
# Not seen, among others: a URL a script builds at run time or keeps in a variable; a call
# reached through an alias, brackets or `?.`; a comment between the parts of a form; escaped
# characters; `.href =`, `.srcset =` or `setAttribute("href", ...)` (an element's type is
# unknown there); setAttributeNS; markup or CSS held in a script string; `new Request(...)`.
# A listed form inside a script or stylesheet comment or string is still reported.

#: ``<link rel=...>`` values that describe the page and make the browser fetch nothing.
_METADATA_RELS = frozenset({"alternate", "author", "canonical", "help", "license", "me", "next", "prev"})
#: Attributes that make the browser send a request, whatever element carries them.
_LOAD_ATTRS = frozenset(
    {"src", "srcset", "data-src", "data-srcset", "poster", "data", "background", "action", "formaction", "ping"}
)  # fmt: skip
#: On these elements ``href`` is navigation: nothing is fetched until the visitor clicks.
_NAVIGATION_TAGS = frozenset({"a", "area"})
_REMOTE_PREFIXES = ("http:", "https:", "ws:", "wss:", "ftp:", "//")
_REFRESH_URL = re.compile(r"""url\s*=\s*['"]?(?P<ref>[^'"]+)""", re.IGNORECASE)
_REMOTE_LITERAL = r"""\s*['"`]\s*(?P<ref>(?i:(?:https?|wss?):)?//[^'"`\s]+)"""
#: Specific forms that pull code or a resource into the page, or send a request from it, with
#: the URL written as a literal. A URL that is merely a string (a link target, a citation,
#: JSON-LD) matches none of them.
_JS_REMOTE_LOADS = tuple(
    re.compile(prefix + _REMOTE_LITERAL)
    for prefix in (
        r"""\b(?:import|export)\b[^;'"`()]*?\bfrom\b""",
        r"\bimport\b",
        r"\bimport\s*\(",
        r"\bimportScripts\s*\(",
        r"\bnew\s+(?:Shared)?Worker\s*\(",
        r"\.src\s*=",
        r"\bfetch\s*\(",
        r"\bsendBeacon\s*\(",
        r"\b(?:WebSocket|EventSource)\s*\(",
        # XMLHttpRequest.open(method, url). window.open(url, target) has the URL first.
        r"""\.open\s*\(\s*(?:['"`][A-Za-z]*['"`]|[A-Za-z_$][\w$.]*)\s*,""",
        # Only the attributes that load by themselves; "href" may be an ordinary link.
        rf"""\.setAttribute\s*\(\s*['"`](?i:{"|".join(sorted(_LOAD_ATTRS))})['"`]\s*,""",
    )
)
_IMPORT_MAP_URL = re.compile(r':\s*"(?P<ref>(?i:https?:)?//[^"\s]+)"')
_CSS_IMAGE_SET = re.compile(r"image-set\(", re.IGNORECASE)
#: Inside image-set(): a quoted string, a parenthesis, or a character that ends a declaration.
_CSS_TOKEN = re.compile(
    r""""(?P<dq>(?:[^"\\\n]|\\.)*)"|'(?P<sq>(?:[^'\\\n]|\\.)*)'|(?P<punct>[(){};])"""
)
#: A package name, optional extras, optional version specifiers, optional environment marker.
_VERSION = r"(?:===|==|~=|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
_PLAIN_REQUIREMENT = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
    r"(?:\s*\[[A-Za-z0-9._,\s-]*\])?"
    rf"(?:\s*{_VERSION}(?:\s*,\s*{_VERSION})*)?"
    r"(?:\s*;(?:(?!\s-)[^@])*)?"
)
#: The pip input files a Space build reads.
_REQUIREMENT_FILES = frozenset({"requirements.txt", "pre-requirements.txt"})


def _is_remote(ref: str) -> bool:
    # Browsers drop tabs and newlines inside a URL and read a backslash as a slash.
    cleaned = re.sub(r"[\t\r\n]", "", ref).strip().replace("\\", "/")
    return cleaned.lower().startswith(_REMOTE_PREFIXES)


def _image_set_strings(text: str) -> list[tuple[str, int]]:
    """``(string, offset)`` for each string given to image-set() directly. A nested url() is
    left to `_CSS_URL`, and a nested type() names a format, not a file."""
    found = []
    for start in _CSS_IMAGE_SET.finditer(text):
        depth = 1
        for token in _CSS_TOKEN.finditer(text, start.end()):
            punct = token.group("punct")
            if punct is None:
                if depth == 1:
                    found.append((token.group("dq") or token.group("sq") or "", token.start()))
                continue
            if punct in "{};":
                break
            depth += 1 if punct == "(" else -1
            if depth == 0:
                break
    return found


def _css_loads(text: str) -> list[tuple[str, int]]:
    refs = [
        (m.group("ref"), m.start())
        for regex in (_CSS_URL, _CSS_IMPORT)
        for m in regex.finditer(text)
    ]
    refs.extend(_image_set_strings(text))
    return [(ref, text.count("\n", 0, at) + 1) for ref, at in refs if _is_remote(ref)]


def _js_loads(text: str, *, import_map: bool = False) -> list[tuple[str, int]]:
    regexes = (*_JS_REMOTE_LOADS, _IMPORT_MAP_URL) if import_map else _JS_REMOTE_LOADS
    found = {
        (m.group("ref"), text.count("\n", 0, m.start("ref")) + 1)
        for regex in regexes
        for m in regex.finditer(text)
    }
    return sorted(found, key=lambda item: (item[1], item[0]))


class _RemoteLoads(html.parser.HTMLParser):
    """Everything in an HTML or SVG document that is fetched from another server."""

    def __init__(self, line_offset: int = 0) -> None:
        super().__init__(convert_charrefs=True)
        self.loads: list[tuple[str, int]] = []
        self._offset = line_offset
        self._raw: str | None = None  # "style", "script" or "importmap" while inside one

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self._offset + self.getpos()[0]
        values = {key: value or "" for key, value in attrs}
        rels = set(values.get("rel", "").lower().split())
        metadata_link = tag == "link" and bool(rels) and rels <= _METADATA_RELS
        for key, value in values.items():
            refs: list[str] = []
            if key in ("srcset", "data-srcset"):
                refs = [c.split()[0] for c in value.split(",") if c.split()]
            elif key in _LOAD_ATTRS:
                refs = [value]
            elif key in ("href", "xlink:href"):
                if tag not in _NAVIGATION_TAGS and not metadata_link:
                    refs = [value]
            elif key == "style":
                refs = [ref for ref, _ in _css_loads(value)]
            elif key == "srcdoc":
                nested = _RemoteLoads(line - 1)
                nested.feed(value)
                nested.close()
                self.loads.extend(nested.loads)
            elif key.startswith("on"):
                refs = [ref for ref, _ in _js_loads(value)]
            self.loads.extend((ref, line) for ref in refs if _is_remote(ref))
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            match = _REFRESH_URL.search(values.get("content", ""))
            if match and _is_remote(match.group("ref")):
                self.loads.append((match.group("ref"), line))
        if tag == "style":
            self._raw = "style"
        elif tag == "script":
            self._raw = "importmap" if values.get("type", "").lower() == "importmap" else "script"

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script"):
            self._raw = None

    def handle_data(self, data: str) -> None:
        if self._raw is None:
            return
        base = self._offset + self.getpos()[0] - 1
        if self._raw == "style":
            found = _css_loads(data)
        else:
            found = _js_loads(data, import_map=self._raw == "importmap")
        self.loads.extend((ref, base + line) for ref, line in found)


def remote_loads(rel: str, text: str) -> list[tuple[str, int]]:
    """``(url, line)`` for each recognised form in `rel` that makes a visitor's browser load
    from, or send to, another server. A text scan: see the section comment for what it misses."""
    suffix = posixpath.splitext(rel)[1].lower()
    if suffix in (".html", ".htm", ".svg"):
        parser = _RemoteLoads()
        parser.feed(text)
        parser.close()
        return parser.loads
    if suffix == ".css":
        return _css_loads(text)
    if suffix == ".js":
        return _js_loads(text)
    return []


def unsafe_requirement_lines(text: str) -> list[int]:
    """Line numbers that are anything but a comment or a plain named requirement."""
    bad = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = re.sub(r"(?:^|\s)#.*$", "", raw).strip()
        if line and not _PLAIN_REQUIREMENT.fullmatch(line):
            bad.append(number)
    return bad


# --- external requests in Python --------------------------------------------------
# The syntax tree of an uploaded .py file is read; the file is never imported or run. Each
# table below names one specific call whose address argument can be checked.

_VERBS = ("get", "head", "post", "put", "patch", "delete", "options")


def _url_calls() -> dict[str, tuple[int, str]]:
    """Qualified call name -> (position, keyword) of the argument that holds the URL."""
    calls = {
        "urllib.request.urlopen": (0, "url"),
        "urllib.request.urlretrieve": (0, "url"),
        "urllib.request.Request": (0, "url"),
        "urllib.request.build_opener().open": (0, "fullurl"),
        "requests.Request": (1, "url"),
        "httpx.Request": (1, "url"),
        "aiohttp.request": (1, "url"),
        "aiohttp.ClientSession": (0, "base_url"),
        "aiohttp.ClientSession().ws_connect": (0, "url"),
        # Keyword only: no position can match -1.
        "httpx.Client": (-1, "base_url"),
        "httpx.AsyncClient": (-1, "base_url"),
    }
    for owner in ("requests", "requests.Session()", "httpx", "httpx.Client()", "aiohttp.ClientSession()"):
        calls.update({f"{owner}.{verb}": (0, "url") for verb in _VERBS})
        calls[f"{owner}.request"] = (1, "url")
    calls.update({f"{owner}.stream": (1, "url") for owner in ("httpx", "httpx.Client()")})
    return calls


_URL_CALLS = _url_calls()
#: Calls that only describe a request or a client: their result is not fetched content.
_NOT_A_FETCH = frozenset(
    {"urllib.request.Request", "requests.Request", "httpx.Request",
     "aiohttp.ClientSession", "httpx.Client", "httpx.AsyncClient"}
)  # fmt: skip
#: Constructors whose result is followed, so that ``s = requests.Session(); s.get(...)`` is seen.
_CLIENTS = {
    "requests.Session": "requests.Session()",
    "requests.session": "requests.Session()",
    "httpx.Client": "httpx.Client()",
    "httpx.AsyncClient": "httpx.Client()",
    "aiohttp.ClientSession": "aiohttp.ClientSession()",
    "urllib.request.build_opener": "urllib.request.build_opener()",
    "socket.socket": "socket.socket()",
}
_HOST_CALLS = frozenset({"http.client.HTTPConnection", "http.client.HTTPSConnection"})
#: These take an ``address`` tuple whose first item is the host.
_ADDRESS_CALLS = frozenset({"socket.create_connection", "socket.socket().connect", "socket.socket().connect_ex"})
#: Calls that take a shell command line -> the keyword that holds it.
_SHELL_CALLS = {
    "os.system": "command",
    "os.popen": "cmd",
    "subprocess.getoutput": "cmd",
    "subprocess.getstatusoutput": "cmd",
    "asyncio.create_subprocess_shell": "cmd",
}
_PROCESS_CALLS = frozenset(
    {"subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output", "subprocess.Popen"}
)
#: The os calls that start a program -> (position of its path, whether argv is one list or tuple).
_ARGV_CALLS = {
    **{f"os.exec{kind}": (0, "v" in kind) for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")},
    **{f"os.spawn{kind}": (1, "v" in kind) for kind in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")},
    "os.posix_spawn": (0, True),
    "os.posix_spawnp": (0, True),
}
_RUN_CODE = frozenset({"exec", "eval", "builtins.exec", "builtins.eval"})
_KNOWN_ROOTS = frozenset({"urllib", "requests", "httpx", "aiohttp", "http", "socket", "subprocess", "os", "asyncio"})
_PY_REMOTE_PREFIXES = ("http://", "https://", "ws://", "wss://", "ftp://")
#: Shell words that may stand in front of the program a command actually runs.
_SHELL_WORDS = frozenset({"!", "{", "if", "elif", "while", "until", "then", "do", "else"})
#: Programs that run the command after them -> (short option letters that take a value, long
#: options that take a value, number of operands that stand before the command).
_WRAPPERS: dict[str, tuple[str, frozenset[str], int]] = {
    "command": ("", frozenset(), 0),
    "doas": ("aCu", frozenset(), 0),
    "env": ("Cu", frozenset({"--chdir", "--unset"}), 0),
    "exec": ("a", frozenset(), 0),
    "nice": ("n", frozenset({"--adjustment"}), 0),
    "nohup": ("", frozenset(), 0),
    "setsid": ("", frozenset(), 0),
    "stdbuf": ("eio", frozenset({"--error", "--input", "--output"}), 0),
    "sudo": (
        "CDghpRrtTUu",
        frozenset({"--chdir", "--chroot", "--close-from", "--command-timeout", "--group", "--host",
                   "--other-user", "--prompt", "--role", "--type", "--user"}),
        0,
    ),  # fmt: skip
    "time": ("fo", frozenset({"--format", "--output"}), 0),
    "timeout": ("ks", frozenset({"--kill-after", "--signal"}), 1),
}
_SHELLS = frozenset({"sh", "bash", "zsh", "dash"})
#: A shell redirection operator. It does not end a command, although some contain "&" or "|".
_REDIRECTION = re.compile(r"&>>?|[<>]+[&|]?")
#: How many assignments in a row are followed to find what a name stands for.
_MAX_FOLLOWED = 20


class _Scope:
    def __init__(self, parent: _Scope | None, *, is_class: bool = False) -> None:
        self.parent = parent
        self.is_class = is_class
        #: name -> list of ("import", dotted origin), ("value", expression) or ("other", None)
        self.bindings: dict[str, list[tuple[str, object]]] = {}
        self.globals: set[str] = set()
        # Caches, filled only after every binding has been collected. Without them a name
        # assigned many times is resolved again for each of its uses.
        self.real: dict[str, list[tuple[str, object]]] = {}
        self.origins: dict[tuple[str, int], str | None] = {}
        self.fetched: dict[str, bool] = {}

    def bind(self, name: str, kind: str, value: object = None) -> None:
        self.bindings.setdefault(name, []).append((kind, value))


def _bind_node(node: ast.AST, scope: _Scope) -> None:
    """Record the names `node` binds in `scope`."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".")[0]
            scope.bind(alias.asname or top, "import", alias.name if alias.asname else top)
    elif isinstance(node, ast.ImportFrom):
        for alias in node.names:
            if node.level or not node.module:
                scope.bind(alias.asname or alias.name, "other")
            else:
                scope.bind(alias.asname or alias.name, "import", f"{node.module}.{alias.name}")
    elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.withitem)):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.withitem):
            targets, value = [node.optional_vars] if node.optional_vars else [], node.context_expr
        else:
            targets, value = [node.target], node.value
        for target in targets:
            if isinstance(target, ast.Name):
                if value is not None:
                    scope.bind(target.id, "value", value)
            elif isinstance(target, (ast.Tuple, ast.List, ast.Starred)):
                for inner in ast.walk(target):
                    if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store):
                        scope.bind(inner.id, "other")
    elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor)):
        for inner in ast.walk(node.target):
            if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Store):
                scope.bind(inner.id, "other")
    elif isinstance(node, ast.ExceptHandler) and node.name:
        scope.bind(node.name, "other")
    elif isinstance(node, ast.Global):
        scope.globals.update(node.names)


def _collect_calls(tree: ast.Module) -> list[tuple[ast.Call, _Scope]]:
    """Every call with the scope it is written in. Iterative, so a deep tree cannot overflow."""
    module = _Scope(None)
    scopes = [module]
    calls: list[tuple[ast.Call, _Scope]] = []
    stack: list[tuple[ast.AST, _Scope]] = [(child, module) for child in ast.iter_child_nodes(tree)]
    while stack:
        node, scope = stack.pop()
        _bind_node(node, scope)
        if isinstance(node, ast.Call):
            calls.append((node, scope))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            if not isinstance(node, ast.Lambda):
                scope.bind(node.name, "other")
            parent: _Scope = scope
            while parent.is_class and parent.parent is not None:
                parent = parent.parent  # a class body's names are not visible in its methods
            inner = _Scope(parent, is_class=isinstance(node, ast.ClassDef))
            scopes.append(inner)
            if not isinstance(node, ast.ClassDef):
                args = node.args
                for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
                    if arg is not None:
                        inner.bind(arg.arg, "other")
            body = {id(n) for n in (node.body if isinstance(node.body, list) else [node.body])}
            stack.extend((c, inner if id(c) in body else scope) for c in ast.iter_child_nodes(node))
        else:
            stack.extend((c, scope) for c in ast.iter_child_nodes(node))
    for scope in scopes[1:]:
        for name in scope.globals:
            module.bindings.setdefault(name, []).extend(scope.bindings.pop(name, []))
    return sorted(calls, key=lambda item: (item[0].lineno, item[0].col_offset))


def _lookup(name: str, scope: _Scope) -> tuple[_Scope, list[tuple[str, object]]] | None:
    current: _Scope | None = scope
    while current is not None:
        if name in current.bindings:
            if name not in current.real:
                # ``x = None`` is the usual fallback beside an optional import; it says nothing.
                current.real[name] = [
                    (kind, value) for kind, value in current.bindings[name]
                    if not (kind == "value" and isinstance(value, ast.Constant) and value.value is None)
                ]
            return current, current.real[name]
        current = current.parent
    return None


def _origin(bindings: list[tuple[str, object]], owner: _Scope, depth: int) -> str | None:
    """The one dotted name that a name with these bindings stands for, or None."""
    named: list[str] = []
    for kind, value in bindings:
        origin = value if kind == "import" else (
            _qualified(value, owner, depth) if isinstance(value, ast.expr) else None
        )
        if not isinstance(origin, str):
            return None  # one binding that cannot be followed makes the name unknown
        named.append(origin)
    return next((o for o in named if o.split(".")[0] in _KNOWN_ROOTS), named[0] if named else None)


def _qualified(node: ast.AST, scope: _Scope, depth: int = 0) -> str | None:
    """The dotted name `node` stands for, following imports and plain assignments, or None."""
    attributes: list[str] = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    base: str | None = None
    if isinstance(node, ast.Call):
        base = _CLIENTS.get(_qualified(node.func, scope, depth) or "")
    elif isinstance(node, ast.Name):
        found = _lookup(node.id, scope)
        if found is None:
            base = node.id if node.id in ("exec", "eval") else None
        elif depth < _MAX_FOLLOWED:  # this also ends a cycle such as ``a = b; b = a``
            owner, bindings = found
            key = (node.id, depth)
            if key not in owner.origins:
                owner.origins[key] = _origin(bindings, owner, depth + 1)
            base = owner.origins[key]
    if base is None:
        return None
    return ".".join([base, *reversed(attributes)])


def _argument(call: ast.Call, position: int, keyword: str) -> ast.expr | None:
    for item in call.keywords:
        if item.arg == keyword:
            return item.value
    if 0 <= position < len(call.args) and not any(isinstance(a, ast.Starred) for a in call.args[: position + 1]):
        return call.args[position]
    return None


def _literal_str(node: ast.AST | None) -> str | None:
    """The text of a string that is written out in full, including an f-string with no placeholder."""
    parts = node.values if isinstance(node, ast.JoinedStr) else [node]
    texts = [p.value for p in parts if isinstance(p, ast.Constant) and isinstance(p.value, str)]
    return "".join(texts) if len(texts) == len(parts) else None


def _is_this_machine(host: str) -> bool:
    host = host.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def _remote_url(value: str | None) -> str | None:
    """`value` if it is a written-out URL of another machine."""
    value = (value or "").strip()
    if not value.lower().startswith(_PY_REMOTE_PREFIXES):
        return None
    try:
        host = urlsplit(value).hostname
    except ValueError:
        return value  # malformed, but plainly meant as a remote address
    return value if host and not _is_this_machine(host) else None


def _remote_host(value: str | None) -> str | None:
    """`value` (``host``, ``host:port`` or ``[v6]:port``) if it names another machine."""
    value = (value or "").strip()
    if value.startswith("["):
        host = value[1:].partition("]")[0]
    else:
        host = value.partition(":")[0] if value.count(":") == 1 else value
    return value if host and not _is_this_machine(host) else None


def _program(word: str | None) -> str:
    return posixpath.basename((word or "").replace("\\", "/")).lower().removesuffix(".exe")


def _after_options(words: list[str | None], index: int, short: str, long: frozenset[str]) -> int:
    """The index of the first word from `index` that is neither an option nor an option's value."""
    while index < len(words):
        word = words[index]
        if word is None or not word.startswith("-"):
            break
        index += 1
        if word == "--":
            break
        if word.startswith("--"):
            index += word in long
            continue
        for at, letter in enumerate(word[1:], start=1):  # a cluster such as -Eu
            if letter in short:
                index += at == len(word) - 1  # otherwise the value is the rest of the word
                break
    return index


def _program_index(words: list[str | None]) -> int | None:
    """Where the program that really runs stands, past shell words, assignments and wrappers."""
    index = 0
    while index < len(words):
        word = words[index]
        if word is None:
            break
        if word in _SHELL_WORDS or re.match(r"^[A-Za-z_]\w*=", word):
            index += 1
            continue
        wrapper = _program(word)
        if wrapper not in _WRAPPERS:
            break
        short, long, operands = _WRAPPERS[wrapper]
        after = _after_options(words, index + 1, short, long)
        if wrapper == "command" and {"-v", "-V"}.intersection(words[index + 1 : after]):
            return None  # only looks the program up
        index = after + operands
    return index if index < len(words) else None


def _shell_script(args: list[str | None]) -> str | None:
    """The command line a shell is given with -c, also in a cluster of options such as -lc."""
    wanted = False
    index = 0
    while index < len(args):
        word = args[index]
        if word is None:  # not written out: an option before -c, or the command line itself
            if wanted:
                return None
            index += 1
        elif word == "--":
            index += 1
            break
        elif word.startswith("--"):
            index += 2 if word in ("--init-file", "--rcfile") else 1
        elif len(word) > 1 and word[0] in "-+":
            wanted = wanted or (word[0] == "-" and "c" in word)
            index += 1 + word.count("o") + word.count("O")  # each takes the next word
        else:
            break
    return args[index] if wanted and index < len(args) else None


def _downloaded_url(words: list[str | None], depth: int = 0) -> str | None:
    """The remote URL a command fetches, if its program is curl or wget. None marks a word
    that is not written out."""
    index = _program_index(words)
    if index is None:
        return None
    program = _program(words[index])
    rest = words[index + 1 :]
    if program in _SHELLS:
        script = _shell_script(rest) if depth < 3 else None
        return _command_url(script, depth + 1) if script is not None else None
    if program not in ("curl", "wget"):
        return None
    for word in rest:
        if word is not None and word.startswith("-"):
            word = word.partition("=")[2]
        url = _remote_url(word)
        if url:
            return url
    return None


def _without_comment(line: str) -> str:
    """`line` up to its shell comment. "#" starts one only at the start of a word, outside
    quotes; shlex would also cut at the "#" of ``$#``."""
    quote = ""
    word_start = True
    index = 0
    while index < len(line):
        char = line[index]
        if char == "\\" and quote != "'":
            index += 2
            word_start = False
            continue
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and word_start:
            return line[:index]
        word_start = not quote and char in " \t;()<>|&"
        index += 1
    return line


def _command_url(command: str, depth: int = 0) -> str | None:
    """The same, for a shell command line: each simple command in it is judged by itself."""
    for line in command.replace("\\\n", " ").splitlines():
        line = _without_comment(line)
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        try:
            tokens = list(lexer)
        except ValueError:  # an unbalanced quote
            tokens = line.split()
        words: list[str | None] = []
        for token in [*tokens, ";"]:
            if _REDIRECTION.fullmatch(token):
                continue
            if set(token) <= set("();<>|&") and set(token) & set("();|&"):
                url = _downloaded_url(words, depth)
                if url:
                    return url
                words = []
            else:
                words.append(token)
    return None


def _fetches(node: ast.AST, scope: _Scope) -> bool:
    return any(
        isinstance(inner, ast.Call)
        and (name := _qualified(inner.func, scope)) in _URL_CALLS
        and name not in _NOT_A_FETCH
        for inner in ast.walk(node)
    )


def _bound_to_fetches(name: str, scope: _Scope) -> bool:
    """Whether every binding of `name` is an expression with a fetch written in it."""
    found = _lookup(name, scope)
    if not found or not found[1]:
        return False
    owner, bindings = found
    if name not in owner.fetched:
        owner.fetched[name] = all(
            kind == "value" and isinstance(value, ast.expr) and _fetches(value, owner)
            for kind, value in bindings
        )
    return owner.fetched[name]


def _uses_fetched_content(node: ast.expr, scope: _Scope) -> bool:
    """A fetch written inside `node`, or a name in it that is only ever bound to one."""
    return _fetches(node, scope) or any(
        isinstance(inner, ast.Name) and _bound_to_fetches(inner.id, scope) for inner in ast.walk(node)
    )


def _shown_url(url: str) -> str:
    """A URL as it may be printed: without the query string, which can carry a key."""
    shown = re.split(r"[?#]", url.strip(), maxsplit=1)[0]
    return "(URL not shown)" if "@" in shown else shown


def _call_problem(call: ast.Call, name: str, scope: _Scope) -> str | None:
    if name in _URL_CALLS:
        url = _remote_url(_literal_str(_argument(call, *_URL_CALLS[name])))
        if url:
            return f"{name} is given the remote address {_shown_url(url)}"
    elif name in _HOST_CALLS:
        host = _remote_host(_literal_str(_argument(call, 0, "host")))
        if host:
            return f"{name} is given the remote host {_shown_url(host)}"
    elif name in _ADDRESS_CALLS:
        address = _argument(call, 0, "address")
        if isinstance(address, ast.Tuple) and address.elts:
            host = _remote_host(_literal_str(address.elts[0]))
            if host:
                return f"{name} is given the remote host {_shown_url(host)}"
    elif name in _RUN_CODE and call.args and _uses_fetched_content(call.args[0], scope):
        return f"{name} runs content fetched over the network"
    else:
        url = _command_download(call, name)
        if url:
            return f"{name} runs curl or wget on {_shown_url(url)}"
    return None


def _command_download(call: ast.Call, name: str) -> str | None:
    """The remote URL that `call` has curl or wget fetch, if it is a recognised way to run one."""
    if name == "asyncio.create_subprocess_exec":
        return _downloaded_url([_literal_str(a) for a in call.args])
    if name in _ARGV_CALLS:
        at, packed = _ARGV_CALLS[name]
        argv: list[ast.expr] = call.args[at + 1 :]
        if packed:
            first = argv[0] if argv else None
            argv = first.elts if isinstance(first, (ast.List, ast.Tuple)) else []
        if not argv:
            return None
        words = [_literal_str(a) for a in argv]
        # The path names the program; argv[0] stands in for it when the path is not written out.
        return _downloaded_url([_literal_str(call.args[at]) or words[0], *words[1:]])
    if name in _PROCESS_CALLS:
        command = _argument(call, 0, "args")
        if isinstance(command, (ast.List, ast.Tuple)):
            return _downloaded_url([_literal_str(e) for e in command.elts])
    elif name in _SHELL_CALLS:
        command = _argument(call, 0, _SHELL_CALLS[name])
    else:
        return None
    text = _literal_str(command)
    return _command_url(text) if text is not None else None


def python_remote_use(source: bytes) -> list[tuple[int, str]]:
    """``(line, problem)`` for each recognised call in a Python file that fetches from, or
    connects to, another machine. Raises ValueError if the file cannot be parsed."""
    try:
        # Bytes, so that a coding cookie is honoured as the interpreter would honour it.
        tree = ast.parse(source)
        found = []
        for call, scope in _collect_calls(tree):
            name = _qualified(call.func, scope)
            problem = _call_problem(call, name, scope) if name else None
            if problem:
                found.append((call.lineno, problem))
    except SyntaxError as exc:
        # `exc.text` is never shown: the line can hold a key.
        raise ValueError(f"line {exc.lineno or '?'}: {exc.msg}") from exc
    except (ValueError, RecursionError, MemoryError) as exc:
        raise ValueError(type(exc).__name__) from exc
    return found


def check_external_code(root: Path, name: str, dest: dict, files: list[str], report: Report) -> None:
    """Reject published files that reach another server.

    Pages and stylesheets are text-scanned (see the section comment above `remote_loads`),
    and pip input files may name packages only. Python files are parsed with `ast` and never
    run. This is a check of specific forms; these are reported:

    * a remote URL or host written out as one string (an f-string only if it has no
      placeholder) and given to a call listed in ``_URL_CALLS``, ``_HOST_CALLS`` or
      ``_ADDRESS_CALLS`` (urllib.request, requests, httpx, aiohttp, http.client, socket
      connections), also through an import alias, an assigned name or a client or session
      object bound to a name;
    * a curl or wget command with a written-out http, https, ws, wss or ftp URL, run through
      os (system, popen, exec*, spawn*, posix_spawn*), subprocess or asyncio. In front of
      the program it reads past assignments, the shell words in ``_SHELL_WORDS`` and the
      wrappers in ``_WRAPPERS`` with their usual options, and it reads the command line given
      to sh, bash, zsh or dash with ``-c``, up to three shells deep;
    * exec or eval of an expression with a listed fetching call in it, or of a name whose
      every assignment (apart from ``= None``) is such an expression.

    A file that cannot be parsed is rejected. This machine (localhost, loopback addresses)
    is not another server, and a URL that is only text is allowed.

    Not judged: Hugging Face Hub model downloads through library calls (``WhisperModel(name)``,
    ``hf_hub_download``, ``from_pretrained`` and the like). Whether those need a rule is an
    open owner question.

    Not seen, among others:

    * an address, command line or argument list that is built at run time (concatenation,
      formatting, an f-string with a placeholder even after a written-out host) or kept in a
      variable, and an address without one of those schemes (``curl example.org``);
    * other network libraries and other calls; objects stored in attributes or containers,
      ``import *``, dynamic imports, a name that also has a binding that cannot be followed,
      and a long chain of assignments;
    * keyword arguments to os exec*, spawn* and posix_spawn* calls: only positional
      arguments are read;
    * fetched content passed on through a second name, unpacked into several names, or saved
      to a file that is later named by its path and run;
    * content read through http.client or a socket and then given to exec or eval: only the
      listed URL-opening calls count as fetching;
    * in commands: other wrappers and launchers (xargs, find -exec, ssh, busybox,
      ``env -S``), other shells and other programs that download (pip, git, ``python -c``),
      a string given to the shell's ``eval`` or piped into a shell, a substitution in
      backticks or inside quotes, a redirection written before the program, a command
      line passed as a list together with ``shell=True``, and a command that follows a
      comment line ending in a backslash (continuations are joined before comments are cut).

    A pass does not replace reading the code.
    """
    where = f"destination {name}"
    source = root / dest["source_dir"]
    for rel in files:
        suffix = posixpath.splitext(rel)[1].lower()
        pip_input = posixpath.basename(rel) in _REQUIREMENT_FILES
        if not pip_input and suffix not in (".html", ".htm", ".svg", ".css", ".js", ".py"):
            continue
        full = f"{dest['source_dir']}/{rel}"
        if suffix == ".py":
            try:
                problems = python_remote_use((source / rel).read_bytes())
            except ValueError as exc:
                report.error(
                    where,
                    f"{full}: cannot be parsed as Python ({exc}), so it cannot be checked for "
                    "remote requests",
                )
                continue
            for line, problem in problems:
                report.error(where, f"{full}:{line}: {problem}; a published file may not do this")
            continue
        # Invalid UTF-8 is reported by scan_for_leaks; keep going so every failure is listed.
        text = (source / rel).read_text(encoding="utf-8", errors="replace")
        if pip_input:
            for line in unsafe_requirement_lines(text):
                # The line is not echoed: an index URL can carry a password.
                report.error(
                    where,
                    f"{full}:{line}: only a package name with version specifiers is allowed "
                    "(no URL, repository, local path or pip option)",
                )
            continue
        for ref, line in remote_loads(rel, text):
            report.error(
                where,
                f"{full}:{line}: loads {_shown_url(ref)} from another server, or sends to it; "
                "ship the file in the upload set or remove the request",
            )


# --- export check ----------------------------------------------------------------


def _clean_env() -> dict[str, str]:
    """The environment for the exporter's --check: no tokens, no network to the Hub."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("HF_", "HUGGING", "GH_", "GITHUB_TOKEN"))
        and "TOKEN" not in k.upper()
        and "SECRET" not in k.upper()
    }
    env["HF_HUB_OFFLINE"] = "1"
    return env


def run_export_check(root: Path, name: str, dest: dict, report: Report) -> None:
    check = dest.get("export_check")
    if not check:
        return
    where = f"destination {name}"
    script = root / check[0]
    if not script.is_file():
        report.error(where, f"export script {check[0]} does not exist, so the export cannot be checked")
        return
    try:
        result = subprocess.run(
            [sys.executable, str(script), check[1]],
            cwd=root,
            env=_clean_env(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
    except subprocess.TimeoutExpired:
        report.error(where, f"{check[0]} --check timed out after 300 s")
        return
    if result.returncode != 0:
        tail = " | ".join((result.stdout + result.stderr).strip().splitlines()[-5:])
        report.error(
            where,
            f"{check[0]} --check exited {result.returncode}: the exported data is stale. {tail}",
        )


# --- plan, staging ---------------------------------------------------------------


def format_plan(manifest: dict, names: list[str], resolved: dict[str, list[str]], root: Path) -> str:
    lines = ["Publish plan (dry run; nothing is uploaded by this script):"]
    for name in names:
        dest = manifest["destinations"][name]
        lines.append(
            f"- {name}: {dest['repo_type']} {dest['repo_id']}  "
            f"[status={dest['status']}, owner_approved={str(dest['owner_approved']).lower()}, "
            f"publisher={dest['publisher']}, oidc_resource={oidc_resource(dest)}]"
        )
        files = resolved.get(name, [])
        if not files:
            lines.append("    (no files resolved)")
        for rel in files:
            size = (root / dest["source_dir"] / rel).stat().st_size
            lines.append(f"    {dest['source_dir']}/{rel} -> {rel}  ({size} bytes)")
        lines.append("    remote files not listed above are left untouched (delete_remote_files=false)")
    return "\n".join(lines)


def stage(root: Path, stage_dir: Path, name: str, dest: dict, files: list[str]) -> Path:
    """Copy exactly the allowlisted files to stage_dir/<name>. Returns that directory."""
    stage_dir = stage_dir.resolve()
    root = root.resolve()
    forbidden_zone = root / UPLOAD_ROOT
    if stage_dir == root or stage_dir in root.parents or stage_dir == forbidden_zone or forbidden_zone in stage_dir.parents:
        raise SelectionError(f"stage directory {stage_dir} must be outside the repository's {UPLOAD_ROOT}/ tree")
    target = stage_dir / name
    if target.exists():
        shutil.rmtree(target)
    for rel in files:
        out = target / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / dest["source_dir"] / rel, out)
    return target


# --- personal profile draft ------------------------------------------------------
# Not an upload: the draft is read in place, and only its proposed text is judged. That text
# is every quoted line of the two proposed sections, plus the unmarked lines that follow one
# without a blank line (Markdown keeps them in the quote). The check does not parse Markdown:
# a construct that could put proposed text anywhere else is an error instead. The tables,
# the sources and the owner's notes in the draft are internal and are not scanned.
# No message repeats anything from the draft: a secret can sit in any part of a link.

_H2 = re.compile(r"^##[ \t]+(.+?)[ \t]*$")
#: A quote marker the check reads: at most three spaces before it.
_QUOTE_LINE = re.compile(r"^ {0,3}>")
#: A quote marker anywhere Markdown might see one: any indent, also behind list markers.
_ANY_QUOTE_LINE = re.compile(r"^[ \t]*(?:(?:[-+*]|\d{1,9}[.)])[ \t]+)*>")
_QUOTE_MARKS = re.compile(r"^ {0,3}(?:>[ \t]*)+")
_FENCE_LINE = re.compile(r"^[ \t]*(?:(?:>|[-+*](?=[ \t])|\d{1,9}[.)](?=[ \t]))[ \t]*)*(?:```|~~~)")
_HTML_QUOTE = re.compile(r"<[ \t]*blockquote\b", re.IGNORECASE)
#: The start of a link reference definition (a footnote definition looks the same).
_REF_DEF_LINE = re.compile(
    r"^[ \t]*(?:(?:[-+*]|\d{1,9}[.)])[ \t]+)*\[(?:\\.|[^\[\]\\])+\]:", re.MULTILINE
)
#: A bare URL. Square brackets belong to it only around an IPv6 host.
_PROFILE_URL = re.compile(
    r"""[A-Za-z][A-Za-z0-9+.-]*://(?:[^\s<>"'`\[\]/?#]*\[[^\s\[\]/]*\])?[^\s<>"'`\[\]]*"""
)
#: Schemes that are refused even without "//" and outside Markdown link syntax.
_BARE_SCHEME = re.compile(r"(?<![A-Za-z0-9])(?:file|javascript|vbscript):(?=\S)", re.IGNORECASE)
#: The destination of a Markdown link, wherever it is written (also inside a code span).
_LINK_TARGETS = (
    re.compile(r"\]\(\s*<?([^)\s>]*)"),  # inline link or image
    re.compile(r"\[(?:\\.|[^\]\\])+\]:\s*<?([^\s>]*)"),  # reference definition
    re.compile(r"<([A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s<>]*)>"),  # autolink
)
_HTML_WITH_ATTRIBUTE = re.compile(r"<[A-Za-z][A-Za-z0-9-]*[\s/][^<>]*=")
_PLAIN_HOST = re.compile(r"[a-z0-9_-]+(?:\.[a-z0-9_-]+)*")
_NUMERIC_LABEL = re.compile(r"\d+|0x[0-9a-f]*")
_UNKNOWN_HOST = "has a host the check cannot parse"


def profile_sections(lines: list[str], title: str) -> list[tuple[int, int]]:
    """(heading index, end index) of every '## <title>...' section: 0-based, end excluded."""
    headings = [(index, match.group(1)) for index, line in enumerate(lines) if (match := _H2.match(line))]
    ends = [index for index, _ in headings[1:]] + [len(lines)]
    return [(index, end) for (index, text), end in zip(headings, ends) if text.startswith(title)]


def quoted_text(lines: list[str], heading: int, end: int) -> list[tuple[int, str]]:
    """The proposed text of one section as (1-based file line, text without quote markers)."""
    block: list[tuple[int, str]] = []
    quoted = False
    for index in range(heading + 1, end):
        line = lines[index]
        if _QUOTE_LINE.match(line):
            quoted = True
            block.append((index + 1, _QUOTE_MARKS.sub("", line)))
        elif not line.strip(" \t"):  # Markdown's blank line; other whitespace does not end a quote
            quoted = False
        elif quoted:
            block.append((index + 1, line))
    return block


def _unreadable_lines(lines: list[str], proposed: set[int]) -> list[tuple[int, str]]:
    """(1-based line, reason) for constructs that could hide proposed text from `quoted_text`.
    `proposed` holds the 0-based indexes of the lines inside the proposed sections."""
    found: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if _FENCE_LINE.match(line):
            found.append((index + 1, "a fenced block; the check cannot parse one, so remove it"))
        if _HTML_QUOTE.search(line):
            found.append((index + 1, "an HTML blockquote; write proposed text as a Markdown quote"))
        if not _ANY_QUOTE_LINE.match(line):
            continue
        if index not in proposed:
            found.append((index + 1, "a quote outside the proposed sections; it would not be checked"))
        elif not _QUOTE_LINE.match(line):
            found.append(
                (index + 1, "a quote the check cannot parse (indented four or more, a tab, or in a list item)")
            )
    return found


def _trim_url(url: str) -> str:
    """Drop the sentence punctuation and Markdown marks that follow a bare URL."""
    while url and (url[-1] in ".,;:!?*_~|" or (url[-1] == ")" and url.count(")") > url.count("("))):
        url = url[:-1]
    return url


def _profile_link_problem(ref: str) -> str | None:
    """The upload rule for an external link, made stricter where there is no upload set to
    resolve against or where a host is spelled in a way the rule cannot judge."""
    if "\\" in ref:
        return "contains a backslash"
    if ref.startswith("//"):
        return "is protocol-relative; use https://"
    if not _SCHEME.match(ref):
        return "is not an absolute https link (a relative link or #anchor does not work on a profile)"
    problem = _external_problem(ref)
    if problem or not ref.lower().startswith("https:"):
        return problem
    host = urlsplit(ref).hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not _PLAIN_HOST.fullmatch(host) or _NUMERIC_LABEL.fullmatch(host.rsplit(".", 1)[-1]):
            return _UNKNOWN_HOST
    return None


def _profile_link_errors(text: str) -> list[tuple[int, str]]:
    """(1-based line, reason) for every refused link or HTML form. No reason quotes the text."""
    found: list[tuple[int, str]] = []

    def add(offset: int, reason: str) -> None:
        found.append((text.count("\n", 0, offset) + 1, reason))

    for pattern in _LINK_TARGETS:
        for match in pattern.finditer(text):
            problem = _profile_link_problem(match.group(1))
            if problem:
                add(match.start(1), f"a link {problem} (link not shown)")
    for match in _PROFILE_URL.finditer(text):
        problem = _profile_link_problem(_trim_url(match.group(0)))
        if problem:
            add(match.start(), f"a link {problem} (link not shown)")
    for match in _BARE_SCHEME.finditer(text):
        add(match.start(), f"a link {_BAD_SCHEME} (link not shown)")
    for match in _HTML_WITH_ATTRIBUTE.finditer(text):
        add(match.start(), "raw HTML with attributes is not allowed in proposed text")
    return sorted(set(found))


def check_profile_text(root: Path, report: Report) -> None:
    """The secret and private-path rules of the uploads, and stricter link rules, applied to
    the proposed profile text. A missing file, a missing or repeated section, a section with
    no quoted text and a construct the check cannot parse are errors, never a silent pass."""
    where = "profile text"
    path = root / PROFILE_DOC
    if not path.is_file():
        report.error(where, f"{PROFILE_DOC} is missing, so the proposed profile text cannot be checked")
        return
    try:
        lines = path.read_text(encoding="utf-8-sig").split("\n")
    except UnicodeDecodeError:
        report.error(where, f"{PROFILE_DOC} is not valid UTF-8")
        return

    proposed: list[tuple[int, str]] = []
    inside: set[int] = set()
    for title in PROFILE_SECTIONS:
        sections = profile_sections(lines, title)
        if not sections:
            report.error(where, f"{PROFILE_DOC}: section '## {title}' is missing; its text cannot be checked")
        elif len(sections) > 1:
            numbers = ", ".join(str(heading + 1) for heading, _ in sections)
            report.error(where, f"{PROFILE_DOC}: section '## {title}' appears {len(sections)} times (lines {numbers})")
        for heading, end in sections:
            inside.update(range(heading + 1, end))
            block = quoted_text(lines, heading, end)
            if not any(text.strip() for _, text in block):
                report.error(
                    where,
                    f"{PROFILE_DOC}:{heading + 1}: section '## {title}' has no proposed text (no blockquote under it)",
                )
            proposed.extend(block)

    for number, reason in _unreadable_lines(lines, inside):
        report.error(where, f"{PROFILE_DOC}:{number}: {reason}")

    # Blank every line that is not proposed text, so a match reports its real file line.
    masked = [""] * len(lines)
    outside = list(lines)
    for number, text in proposed:
        masked[number - 1] = text
        outside[number - 1] = ""
    # A definition elsewhere in the draft would give a reference-style link in the proposed
    # text a target that is not checked. (Definitions inside it are checked as links.)
    rest = "\n".join(outside)
    for match in _REF_DEF_LINE.finditer(rest):
        number = rest.count("\n", 0, match.start()) + 1
        report.error(where, f"{PROFILE_DOC}:{number}: a link reference definition; write links inline instead")
    joined = "\n".join(masked)
    data = joined.encode("utf-8")
    for label, pattern in LEAK_PATTERNS:
        match = pattern.search(data)
        if match:
            line = data.count(b"\n", 0, match.start()) + 1
            report.error(where, f"{PROFILE_DOC}:{line}: {label} (value not shown)")
    for number, reason in _profile_link_errors(joined):
        report.error(where, f"{PROFILE_DOC}:{number}: {reason}")


# --- driver ----------------------------------------------------------------------


def validate_destination(
    root: Path, name: str, dest: dict, report: Report, *, run_export: bool
) -> list[str]:
    files = resolve_files(root, name, dest, report)
    if not files:
        return files
    check_paths_and_sizes(root, name, dest, files, report)
    scan_for_leaks(root, name, dest, files, report)
    check_card(root, name, dest, files, report)
    check_references(root, name, dest, files, report)
    check_external_code(root, name, dest, files, report)
    for extra in unlisted_files(root, dest, files):
        report.warn(
            f"destination {name}",
            f"{dest['source_dir']}/{extra} is not allowlisted and will NOT be uploaded",
        )
    if run_export:
        run_export_check(root, name, dest, report)
    return files


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Offline, read-only validator for the Hugging Face publish manifest.",
        epilog="Exit status: 0 clean, 1 validation failures, 2 unreadable manifest or bad usage.",
    )
    p.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    p.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root (default: this checkout)")
    p.add_argument("--select", default="all", help="a destination name, 'all', or 'all-approved'")
    p.add_argument("--require-approved", action="store_true",
                   help="refuse any selected destination that is not owner_approved and live")
    p.add_argument("--print-plan", action="store_true", help="list which files would go to which repo")
    p.add_argument("--skip-export-check", action="store_true",
                   help="do not run the benchmark exporter's --check")
    p.add_argument("--stage-dir", type=Path,
                   help="after a clean validation, copy exactly the allowlisted files to DIR/<name>")
    p.add_argument("--github-output", action="store_true",
                   help="append selected=<json list> to the file named by $GITHUB_OUTPUT")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = args.root.resolve()
    try:
        manifest = load_manifest(args.manifest)
    except ManifestError as exc:
        print(f"hf_preflight: ERROR: {exc}", file=sys.stderr)
        return 2

    report = Report()
    validate_schema(manifest, report)
    if report.errors:
        return _finish(report, 0)
    check_profile_text(root, report)

    try:
        names = select_destinations(manifest, args.select, require_approved=args.require_approved)
    except SelectionError as exc:
        print(f"hf_preflight: ERROR: {exc}", file=sys.stderr)
        return 1

    resolved: dict[str, list[str]] = {}
    for name in names:
        resolved[name] = validate_destination(
            root, name, manifest["destinations"][name], report,
            run_export=not args.skip_export_check,
        )

    if args.print_plan:
        print(format_plan(manifest, names, resolved, root))

    if not report.errors and args.stage_dir:
        for name in names:
            target = stage(root, args.stage_dir, name, manifest["destinations"][name], resolved[name])
            print(f"staged {len(resolved[name])} file(s) for {name} in {target}")

    if not report.errors and args.github_output:
        out = os.environ.get("GITHUB_OUTPUT")
        if not out:
            print("hf_preflight: ERROR: --github-output needs $GITHUB_OUTPUT", file=sys.stderr)
            return 2
        with open(out, "a", encoding="utf-8") as handle:
            handle.write(f"selected={json.dumps(names)}\n")

    return _finish(report, len(names))


def _finish(report: Report, checked: int) -> int:
    for warning in report.warnings:
        print(f"WARNING {warning}", file=sys.stderr)
    if report.errors:
        for error in report.errors:
            print(f"FAIL {error}", file=sys.stderr)
        print(f"hf_preflight: {len(report.errors)} failure(s)", file=sys.stderr)
        return 1
    print(f"hf_preflight: OK ({checked} destination(s) checked, {len(report.warnings)} warning(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
