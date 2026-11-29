"""One registry of every model YazSes can use, and a pure ``ensure_model`` (#929, epic #928).

YazSes knows its models in five places that never met: the Whisper table in
``stt/download.py``, the GGUF table in ``commands/model_manager.py``, the Kokoro files in
``tts/download.py``, the sherpa files in ``recimport/download.py`` and the MediaPipe asset in
``gaze/download.py`` (plus the Silero VAD, which ships inside its wheel). This module reads
all of them **without changing them** and answers three questions per model: what is it, is it
on disk, and which feature owns it.

Two halves, both pure:

* :func:`build_registry` -- a read-only listing. Locations are injected, so a test points it at
  a tmp dir; the defaults resolve the real ones lazily, so a base install imports this module.
* :func:`ensure_model` -- decides what to do about one model under a policy
  (``auto`` | ``ask`` | ``never``). It takes ``is_cached`` and ``download`` as callables and
  never touches the network itself; the egress inventory (ADR-019) is unchanged because the
  only code that can fetch stays in the modules it already lists.

A config key for the download policy (proposed in ADR-035, not yet in ``config.py``) would
feed *policy*; adding it is an L3 change awaiting owner sign-off (ADR-030). Until then
callers pass ``"auto"``, which is today's behaviour. Routed through :func:`ensure_model` so
far: the Read-Back voice (``tts/kokoro.py``), the FaceLandmarker asset
(``gaze/download.py``), and, by way of ``system/hfcache.load_cache_first``, the pyannote
pipeline and the ECAPA speaker encoder. ADR-035 lists the fetches that are not yet.
Those last two have no row in :func:`build_registry`.
"""
from __future__ import annotations

import errno
import os
import shutil
import stat
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from pathlib import Path

__all__ = [
    "KINDS",
    "POLICIES",
    "ModelEntry",
    "EnsureResult",
    "KeptModelError",
    "ConfiguredPath",
    "build_registry",
    "configured_paths",
    "find_entry",
    "ensure_model",
    "remove_entry",
    "disk_usage",
]

KINDS: tuple[str, ...] = ("stt", "vad", "slm", "tts", "diarization", "gaze")
POLICIES: tuple[str, ...] = ("auto", "ask", "never")

#: Owning feature (as named by ``yazses features``) per kind.
_OWNERS = {
    "stt": "dictation",
    "vad": "meeting",
    "slm": "commands",
    "tts": "read-back",
    "diarization": "diarize",
    "gaze": "gaze",
}

#: Approximate download sizes in MB, for the ``ask`` message and ``model list``. Estimates for
#: the faster-whisper checkpoints, shown with "~"; an unknown name shows no size.
_STT_SIZE_MB = {
    "tiny": 75, "tiny.en": 75, "base": 141, "base.en": 141, "small": 464, "small.en": 464,
    "medium": 1400, "medium.en": 1400, "large": 2900, "large-v1": 2900, "large-v2": 2900,
    "large-v3": 2900, "large-v3-turbo": 1600, "turbo": 1600, "distil-small.en": 330,
    "distil-medium.en": 790, "distil-large-v2": 1500, "distil-large-v3": 1500,
    "distil-large-v3.5": 1500,
}


@dataclass(frozen=True)
class ModelEntry:
    kind: str
    name: str
    owner: str
    size_mb: int | None
    state: str  # "present" | "partial" (unfinished speech download) | "missing" | "bundled"
    #: What ``remove`` deletes (a directory for stt, files otherwise); empty for ``bundled``.
    paths: tuple[Path, ...] = ()
    #: Bytes ``paths`` hold on disk.
    disk_bytes: int = 0
    description: str = ""
    #: Why ``remove`` must leave this model alone, worded for the user; empty when it may.
    keep_reason: str = ""

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.name}"

    @property
    def present(self) -> bool:
        return self.state in ("present", "bundled")


@dataclass(frozen=True)
class EnsureResult:
    #: "ready" (already there) | "downloaded" | "missing" (not fetched; see message) | "failed"
    status: str
    kind: str
    name: str
    message: str = ""
    path: Path | None = None
    #: What *download* raised, when status is "failed".
    error: Exception | None = None

    @property
    def ok(self) -> bool:
        return self.status in ("ready", "downloaded")

    def raise_for_failure(self) -> None:
        """Re-raise what a failed download raised, unchanged; otherwise do nothing.

        For a caller whose own error handling already words a network failure. A
        ``missing`` result is a policy decision, not a failure, so it raises nothing.
        """
        if self.error is not None:
            raise self.error


class KeptModelError(Exception):
    """:func:`remove_entry` was asked to delete a model that has to stay."""


def _size_of(paths: tuple[Path, ...]) -> int:
    """Bytes the paths hold.

    Links found inside a folder are not counted: a Hugging Face snapshot links to a blob in
    the same folder, and removal frees nothing that a link points to outside it.
    """
    total = 0
    for p in paths:
        try:
            if p.is_dir():
                for root, _dirs, names in os.walk(p):
                    total += sum(_regular_size(os.path.join(root, n)) for n in names)
            elif p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def _regular_size(path: str) -> int:
    try:
        info = os.lstat(path)
    except OSError:  # a running download renames its files
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


@dataclass(frozen=True)
class ConfiguredPath:
    """A file or folder the user's config names."""

    key: str  # "[section] key", as the user would find it
    path: Path
    #: A model setting also protects what lies inside the folder it names, and is matched
    #: by its parts when relative. Any other setting only stops its own deletion.
    is_model: bool
    #: Links directly inside the folder a model setting names: it is read through them.
    links: tuple[Path, ...] = ()
    #: Why that folder could not be looked into; empty when it could, or there is none.
    unreadable: str = ""


#: A bare value with one of these suffixes is a file name, not a model name.
_MODEL_SUFFIXES = (".bin", ".gguf", ".onnx", ".task")

#: Errors that mean there is no folder to look into: nothing there, a file, or text that
#: cannot be a file name (a URL, on Windows).
_NO_FOLDER = (errno.ENOENT, errno.ENOTDIR, errno.EINVAL, errno.ENAMETOOLONG)


def _links_in(folder: Path) -> tuple[tuple[Path, ...], str]:
    """The links directly inside *folder*, and why it could not be looked into ("").

    One level only, and no link is entered, so a loop of links costs nothing.
    """
    links: list[Path] = []
    try:
        with os.scandir(folder) as found:
            for item in found:
                try:
                    os.lstat(item.path)  # raises in a folder that lists but cannot be searched
                except FileNotFoundError:  # removed while we looked
                    continue
                if _is_link(Path(item.path)):
                    links.append(Path(item.path))
    except OSError as exc:
        if exc.errno not in _NO_FOLDER:
            return (), str(exc)
    return tuple(links), ""


def configured_paths(config: object) -> tuple[ConfiguredPath, ...]:
    """Every string setting that can name a file or folder.

    Walks the whole config, so a setting added later is covered without being listed here.
    An absolute value (after ``~`` and environment variables) always counts, and so does a
    relative one that exists from the current directory or from the home folder. A relative
    model setting also counts when it is written like a path, because the daemon may start
    in another directory. A bare name such as ``base.en`` is not a path.
    """
    found: list[ConfiguredPath] = []

    def walk(node: object, section: str) -> None:
        for f in fields(node):  # type: ignore[arg-type]
            value = getattr(node, f.name)
            if is_dataclass(value):
                walk(value, f"{section}.{f.name}" if section else f.name)
                continue
            if not isinstance(value, str) or not value.strip() or "\0" in value:
                continue
            text = value.strip()
            is_model = "model" in f.name or f.name in ("voices_path", "adapter_path")
            # Every spelling a reader may use: most take the value as written (a folder name
            # can end in a space), and not every one of them expands variables.
            for spelling in dict.fromkeys((value, text, os.path.expandvars(text))):
                if not spelling.strip():  # an empty variable; Path("") would mean "here"
                    continue
                path_like = is_model and (
                    "/" in spelling
                    or os.sep in spelling
                    or spelling.lower().endswith(_MODEL_SUFFIXES)
                    or f.name.endswith(("_dir", "_path"))
                )
                try:
                    path = Path(spelling).expanduser()
                except (OSError, RuntimeError, ValueError):  # e.g. an unknown ``~user``
                    continue
                places = []
                if path.is_absolute() or path_like or os.path.exists(path):
                    places.append(path)
                if not path.is_absolute():  # a service starts in the home folder
                    try:
                        at_home = Path.home() / path
                    except RuntimeError:  # no home folder to be found
                        at_home = None
                    if at_home is not None and os.path.exists(at_home):
                        places.append(at_home)
                for place in places:
                    links, unreadable = _links_in(place) if is_model else ((), "")
                    found.append(ConfiguredPath(
                        f"[{section}] {f.name}", place, is_model, links, unreadable
                    ))

    walk(config, "")
    return tuple(found)


def _real(path: Path) -> str:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):  # an unreachable drive, a deleted working directory
        return str(path)


def _same_place(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):  # one of them is not there
        return os.path.normcase(_real(a)) == os.path.normcase(_real(b))


def _within(inner: Path, outer: Path) -> bool:
    """True when *inner* is *outer* or lies under it, as written or once links are followed."""
    try:
        written = Path(os.path.abspath(inner))
    except OSError:  # a relative path and a deleted working directory
        written = inner
    forms = (written, Path(_real(inner)))
    return any(_same_place(p, outer) for form in forms for p in (form, *form.parents))


def _may_name(relative: Path, ours: Path) -> bool:
    """True when *relative*, read from some directory, could be *ours*, hold it or be in it."""
    want = [x.casefold() for x in Path(os.path.normpath(relative)).parts if x != ".."]
    if not want:
        return False
    for form in (ours, Path(_real(ours))):
        have = [x.casefold() for x in form.parts]
        holds = any(have[i : i + len(want)] == want for i in range(len(have)))
        inside = any(have[-n:] == want[:n] for n in range(1, len(want)))
        if holds or inside:
            return True
    return False


def _removal_hits(ours: Path, theirs: ConfiguredPath) -> bool:
    """True when deleting *ours* would touch what the setting *theirs* names."""
    # Deleting ours deletes the configured path, or what a link in its folder leads to.
    if any(_within(p, ours) for p in (theirs.path, *theirs.links)):
        return True
    if not theirs.is_model:
        return False
    if _within(ours, theirs.path):  # ours is in the folder a model setting names
        return True
    return not theirs.path.is_absolute() and _may_name(theirs.path, ours)


def _is_link(path: Path) -> bool:
    """True for a symbolic link, or a Windows directory junction."""
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)  # Windows only
    return stat.S_ISLNK(info.st_mode) or (
        junction is not None and getattr(info, "st_reparse_tag", None) == junction
    )


def _keep_reason(entry: ModelEntry, configured: tuple[ConfiguredPath, ...]) -> str:
    """Why *entry* must not be deleted, or "" when it may be."""
    for theirs in configured:
        for p in entry.paths:
            if _removal_hits(p, theirs):
                advice = (
                    "Delete it yourself if you no longer want it."
                    if theirs.key.endswith("model_dir")
                    else f"To remove it with this command, change or remove {theirs.key} first."
                )
                return (
                    f"{p} is covered by {theirs.key} = {theirs.path} in your config, and "
                    f"`model remove` never deletes a path you set there. {advice}"
                )
    for theirs in configured:
        if theirs.unreadable:
            return (
                f"the folder {theirs.key} = {theirs.path} in your config could not be read "
                f"({theirs.unreadable}), so YazSes cannot tell whether it leads to this model."
            )
    for p in entry.paths:
        # A speech model is its own folder, and a relocated cache root above it is normal.
        # The other models are loose files, so a linked folder may be shared with anything.
        for link in (p,) if entry.kind == "stt" else (p, p.parent):
            if _is_link(link):
                return (
                    f"{link} is a symbolic link to {os.path.realpath(link)}, which may hold "
                    "files YazSes did not download. Delete them yourself if you no longer "
                    "want them."
                )
    return ""


def _read_user_config() -> tuple[object | None, str]:
    """The user's config, and why removal cannot rely on it ("" when it can)."""
    unknown = "so YazSes cannot tell which paths are yours. `yazses doctor` shows the problem."
    try:
        from yazses.config import load_config_checked
        from yazses.platform import get_platform

        config_file = get_platform().paths.config_file
        dangling = False
        try:
            os.stat(config_file)  # unlike Path.exists, never calls a locked folder empty
        except FileNotFoundError:
            # The loader reads a dangling link, to the file or a folder above it, as
            # "no config"; the user's settings are unknown.
            dangling = any(
                _is_link(p) and not os.path.exists(p)
                for p in (config_file, *config_file.parents)
            )
        loaded = load_config_checked(config_file)
    except Exception as exc:  # noqa: BLE001 -- a broken config must not break a listing
        return None, f"your config could not be read ({exc}), {unknown}"
    # A problem with neither section nor key is about the whole file, not one setting.
    if dangling or any(not p.section and not p.key for p in loaded.problems):
        return loaded.config, f"your config could not be read, {unknown}"
    return loaded.config, ""


def _holds_a_speech_model(folder: Path) -> bool:
    """True when a snapshot in *folder* holds what CTranslate2 loads: weights and vocabulary.

    huggingface_hub creates ``snapshots/<commit>/`` before it fetches a file's bytes, so
    the folder being there says nothing about the download having finished.
    """
    try:
        return any(
            (s / "model.bin").is_file() and any(v.is_file() for v in s.glob("vocabulary.*"))
            for s in (folder / "snapshots").iterdir()
        )
    except OSError:
        return False


def _stt_entries(hf_cache: Path) -> list[ModelEntry]:
    from yazses.stt.download import WHISPER_MODELS, whisper_repo_id

    out: list[ModelEntry] = []
    for name in sorted(WHISPER_MODELS):
        repo = whisper_repo_id(name) or name
        folder = hf_cache / ("models--" + repo.replace("/", "--"))
        on_disk = folder.is_dir()
        # A folder without a loadable snapshot is what an interrupted download leaves
        # behind. Asked of the folder itself: `stt.download.is_cached` also answers yes for
        # a directory called *name* in the working directory, which `remove` leaves alone.
        if not on_disk:
            state = "missing"
        else:
            state = "present" if _holds_a_speech_model(folder) else "partial"
        paths = (folder,) if on_disk else ()
        out.append(ModelEntry(
            "stt", name, _OWNERS["stt"], _STT_SIZE_MB.get(name), state, paths, _size_of(paths),
            f"faster-whisper {name}",
        ))
    return out


def _slm_entries(slm_dir: Path) -> list[ModelEntry]:
    from yazses.commands.model_manager import MIN_SIZE_FRACTION, REGISTRY

    out: list[ModelEntry] = []
    for info in REGISTRY.values():
        f = slm_dir / info.filename
        try:
            ok = f.is_file() and f.stat().st_size >= info.size_mb * 1024 * 1024 * MIN_SIZE_FRACTION
        except OSError:
            ok = False
        paths = (f,) if ok else ()
        out.append(ModelEntry(
            "slm", info.id, _OWNERS["slm"], info.size_mb,
            "present" if ok else "missing", paths, _size_of(paths), info.description,
        ))
    return out


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError:  # an unreadable folder: we saw no file, so `remove` deletes none
        return False


def _file_entry(kind: str, name: str, files: tuple[Path, ...], size_mb: int, desc: str) -> ModelEntry:
    ok = bool(files) and all(_is_file(f) for f in files)
    paths = tuple(f for f in files if _is_file(f))
    return ModelEntry(
        kind, name, _OWNERS[kind], size_mb, "present" if ok else "missing", paths,
        _size_of(paths), desc,
    )


def build_registry(
    *,
    hf_cache: Path | None = None,
    slm_dir: Path | None = None,
    tts_dir: Path | None = None,
    diarization_dir: Path | None = None,
    gaze_dir: Path | None = None,
) -> list[ModelEntry]:
    """Every model of every kind, with its on-disk state. Read-only; never downloads.

    Each directory argument, when given, replaces the real location (tests pass tmp dirs).
    The user's config is always read: it decides which models ``remove`` has to keep.
    """
    config, config_problem = _read_user_config()
    if hf_cache is None:
        from yazses.stt.download import hub_cache_dir

        hf_cache = hub_cache_dir()
    if slm_dir is None:
        from yazses.commands.model_manager import _CACHE_BASE

        slm_dir = _CACHE_BASE  # not models_dir(): listing must not create the directory
    if tts_dir is None:
        from yazses.tts.download import model_dir as tts_model_dir

        tts_dir = tts_model_dir()
    if diarization_dir is None:
        diarization_dir = _default_diarization_dir(config)
    if gaze_dir is None:
        from yazses.gaze.download import model_dir as gaze_model_dir

        gaze_dir = gaze_model_dir()

    from yazses.recimport.diarizer import _EMB_MODEL, _SEG_MODEL

    entries = _stt_entries(hf_cache)
    entries.append(ModelEntry(
        "vad", "silero", _OWNERS["vad"], 0, "bundled", (), 0,
        "Silero VAD ships inside the silero-vad wheel (optional `silero` extra); no download",
    ))
    entries += _slm_entries(slm_dir)
    entries.append(_file_entry(
        "tts", "kokoro",
        (tts_dir / "kokoro-v1.0.onnx", tts_dir / "voices-v1.0.bin"), 340,
        "Kokoro-82M int8 voice for the Read-Back Loop",
    ))
    sherpa = () if diarization_dir is None else (
        diarization_dir / _SEG_MODEL, diarization_dir / _EMB_MODEL
    )
    entries.append(_file_entry(
        "diarization", "sherpa", sherpa, 45, "sherpa-onnx segmentation + speaker embedding",
    ))
    entries.append(_file_entry(
        "gaze", "face-landmarker", (gaze_dir / "face_landmarker.task",), 4,
        "MediaPipe FaceLandmarker",
    ))
    configured = configured_paths(config) if config is not None else ()
    return [
        replace(e, keep_reason=config_problem or _keep_reason(e, configured)) if e.paths else e
        for e in entries
    ]


def _default_diarization_dir(config: object | None) -> Path | None:
    """Where the sherpa files are, or None when the configured folder cannot be worked out."""
    from yazses.recimport.diarizer import model_dir

    try:
        return model_dir(getattr(config, "recimport", None))
    except (OSError, RuntimeError, ValueError):  # e.g. an unknown ``~user``
        return None


def find_entry(entries: list[ModelEntry], ident: str) -> ModelEntry | None:
    """Resolve ``kind:name`` or a bare name that is unambiguous across kinds."""
    ident = (ident or "").strip()
    for e in entries:
        if e.id == ident:
            return e
    matches = [e for e in entries if e.name == ident]
    return matches[0] if len(matches) == 1 else None


def remove_entry(entry: ModelEntry) -> list[Path]:
    """Delete what *entry* has on disk and return the paths removed.

    Touches only the paths the registry itself resolved, never following a link out of
    them. Raises :class:`KeptModelError`, deleting nothing, for an entry with a
    ``keep_reason``: a path set in config, a linked file or folder, or a config or
    configured model folder that cannot be read. An entry with no ``paths`` (bundled, or
    nothing found on disk) removes nothing.
    """
    if entry.keep_reason:
        raise KeptModelError(entry.keep_reason)
    removed: list[Path] = []
    for p in entry.paths:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)
        removed.append(p)
    return removed


def disk_usage(entries: list[ModelEntry]) -> dict[str, int]:
    """Bytes on disk per kind (every kind present, zero when nothing is installed)."""
    usage = {k: 0 for k in KINDS}
    seen: set[tuple[Path, ...]] = set()
    for e in entries:
        if e.paths in seen:  # aliases (large / large-v3) share one cache folder
            continue
        seen.add(e.paths)
        usage[e.kind] += e.disk_bytes
    return usage


def _fetch_command(kind: str, name: str) -> str:
    """The command that fetches this model on purpose, or "" when YazSes has none.

    ``yazses model download`` knows Whisper short names and the intent-routing GGUFs
    only; pointing anyone else at it ends in "Unknown model". ``--download-models``
    fetches the sherpa diarization files and nothing else.
    """
    if kind == "diarization" and name == "sherpa":
        return "yazses transcribe --download-models"
    if kind == "slm":
        return f"yazses model download {name}"
    if kind == "stt":
        from yazses.stt.download import is_whisper_model

        if is_whisper_model(name):
            return f"yazses model download {name}"
    return ""


def ensure_model(
    kind: str,
    name: str,
    policy: str = "auto",
    *,
    is_cached: Callable[[str], bool],
    download: Callable[[str], Path | None],
    size_mb: int | None = None,
    manual_hint: str = "",
) -> EnsureResult:
    """Make *name* available, or say exactly why it is not -- under *policy*.

    * ``auto``  -- fetch it when absent (today's behaviour).
    * ``ask``   -- never fetch; report what is missing and its size so the caller can start
      anyway and tell the user, naming the command that fetches it (or *manual_hint* when
      YazSes has no such command for this model).
    * ``never`` -- never fetch; report the manual route (*manual_hint*, e.g. a model URL).

    Pure: the only side effects are whatever the injected *download* does, and it is called
    only under ``auto``. A *download* that raises an ``Exception`` yields ``failed``
    carrying the error and its text (the caller owns the wording of a network failure).
    """
    if kind not in KINDS:
        raise ValueError(f"unknown model kind {kind!r}; expected one of {', '.join(KINDS)}")
    if policy not in POLICIES:
        raise ValueError(f"unknown download policy {policy!r}; expected one of {', '.join(POLICIES)}")
    if is_cached(name):
        return EnsureResult("ready", kind, name)

    size = f" (~{size_mb} MB)" if size_mb else ""
    hint = f" Get it by hand: {manual_hint}" if manual_hint else ""
    if policy == "ask":
        command = _fetch_command(kind, name)
        route = f" Fetch it with: {command}" if command else hint
        return EnsureResult(
            "missing", kind, name,
            f"{kind} model {name!r}{size} is not on this machine. Nothing was downloaded."
            f"{route}",
        )
    if policy == "never":
        return EnsureResult(
            "missing", kind, name,
            f"{kind} model {name!r}{size} is not on this machine and downloads are off.{hint}",
        )
    try:
        path = download(name)
    except Exception as exc:  # noqa: BLE001 -- the caller words the failure
        return EnsureResult("failed", kind, name, str(exc), error=exc)
    return EnsureResult("downloaded", kind, name, path=path)
