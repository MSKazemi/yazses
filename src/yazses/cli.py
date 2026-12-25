"""YazSes CLI. Talks to the daemon over IPC where possible, with a
PID-file fallback for status.
"""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Literal, Optional

import typer
from typer.core import TyperGroup

from yazses import branding
from yazses.hotkeys.names import SETTABLE_HOTKEYS, SUPPORTED_HOTKEYS, canonical
from yazses.ipc.client import IpcCallError, IpcTimeoutError, IpcUnreachableError, IpcUntrustedError
from yazses.ipc.protocol import METHOD_NOT_FOUND
from yazses.platform import get_paths, get_platform
from yazses.system.logtail import tail_records
from yazses.system.outcomes import describe_outcomes
from yazses.system.relaunch import Mode, command_for

# `yazses.system.updater` is imported inside `update()` rather than here: it pulls
# `urllib.request` and `http.client` (~21 ms) for a network stack that only that one
# command uses, and every invocation — `status`, `stop`, each Tab-completion — was
# paying it. Guarded by tests/test_cli_startup_cost.py.

# `-h` is accepted everywhere alongside `--help`. Sub-apps each need their own
# copy (Typer does not propagate context settings into added sub-typers).
CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}

# rich help-panel section titles — group related commands in `yazses --help`
# instead of one long flat list.
_DAEMON = "Daemon"
_DICTATION = "Dictation & correction"
_SETUP = "Setup & calibration"
_LEARNING = "Learning & tuning"
_REMOTE = "Remote"
_MAINT = "Updates & maintenance"

def _examples(*lines: str) -> str:
    """Build an Examples epilog. Lines are joined with blank lines so rich keeps
    each on its own row (a single newline would be collapsed into a space)."""
    return "[bold]Examples[/bold]\n\n" + "\n\n".join(lines)


def _maybe_point_at_project(data_dir, *, succeeded: bool) -> None:
    """Show the one-time project pointer, if this is the moment for it.

    Wrapped here so no command has to know the policy. It never raises: a cosmetic
    message must not be able to fail a command that has already succeeded.
    """
    try:
        from yazses.system import nudge, streams

        if not nudge.should_show(
            data_dir, succeeded=succeeded, interactive=streams.stdout_isatty()
        ):
            return
        typer.echo("")
        typer.echo(nudge.message())
        nudge.mark_shown(data_dir)
    except Exception:  # noqa: BLE001 — never let a nicety break a working command
        pass


def _daemon_is_running() -> bool | None:
    """Whether a daemon is running, or ``None`` when that cannot be asked. Never raises."""
    try:
        return bool(get_platform().lifecycle.is_running())
    except Exception:  # noqa: BLE001 — this only words an error that already happened
        return None


def _ipc_failure_message(exc: IpcCallError, running: bool | None) -> str:
    """One sentence and a next step for a daemon request that failed.

    The order matters: a timeout *is* an ``IpcUnreachableError``, and reporting a slow
    daemon as "not running" invites a second run of something it may already have done.
    """
    if isinstance(exc, IpcTimeoutError):
        waited = f" within {exc.timeout_s:g} s" if exc.timeout_s else " in time"
        return (
            f"YazSes did not answer{waited}. It may still be doing what you asked — check "
            "`yazses status` before running this again, and `yazses logs` if it stays slow."
        )
    if isinstance(exc, IpcUntrustedError):
        return exc.error.message
    if isinstance(exc, IpcUnreachableError):
        if running:
            return (
                "YazSes is running but not answering yet (it may still be starting). Try "
                "again in a moment; `yazses logs` shows why if it stays that way."
            )
        return "Daemon is not running. Start it with: yazses start"
    error = getattr(exc, "error", None)
    if getattr(error, "code", None) == METHOD_NOT_FOUND:
        return "The running daemon is older than this command — run `yazses restart`."
    reason = getattr(error, "message", "") or str(exc)
    return f"YazSes could not complete the request: {reason}\n  `yazses logs` has the details."


class _FriendlyGroup(TyperGroup):
    """The root command group: ordinary failures end in a sentence, not a traceback.

    Here rather than around each command, so a command added tomorrow is covered, and
    here rather than in `main()`, so the tests that invoke the app see the same thing
    a user does. Only failures with a known next step are caught.
    """

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except IpcCallError as exc:
            typer.echo(_ipc_failure_message(exc, _daemon_is_running()), err=True)
        except PermissionError as exc:
            from yazses.system.configedit import READ_ONLY

            if exc.strerror == READ_ONLY:
                typer.echo(
                    f"{exc.filename} is read-only, so it was not changed.\n"
                    "  Make it writable, then run the command again.",
                    err=True,
                )
                raise typer.Exit(1)
            typer.echo(
                f"Permission denied: {exc.filename or exc}\n"
                "  Check that the file and its folder belong to you; running YazSes with "
                "sudo or as another user can leave files you cannot change.",
                err=True,
            )
        except OSError as exc:
            from yazses.system.configedit import WriteFailedError

            if not isinstance(exc, WriteFailedError):
                raise
            typer.echo(f"{exc.filename} was not saved: {exc.strerror}.", err=True)
        except RuntimeError as exc:
            # Imported here: the config editor is not part of every command's start-up.
            from yazses.system.configedit import ConfigEditBusyError, ConfigEditValidationError

            if isinstance(exc, ConfigEditValidationError):
                typer.echo(str(exc), err=True)
            elif isinstance(exc, ConfigEditBusyError):
                typer.echo(f"{exc}\n  Wait a moment, then run the command again.", err=True)
            else:
                raise
        raise typer.Exit(1)


_APP_EPILOG = (
    _examples(
        "yazses quickstart            new here? the 3 steps to get dictating",
        "yazses start                 start dictating — hold the hotkey, speak, release",
        "yazses status                is it running? show state, model, and hotkey",
        "yazses doctor                check mic, keyboard, and injection prerequisites",
        "yazses mic-level --set       calibrate the mic threshold to your voice",
        "yazses test                  type a test phrase to confirm injection works",
        "yazses features              browse every capability + what's on/off",
        "yazses features info <name>  what a capability does + a usage example",
    )
    + "\n\n[bold]Tab completion[/bold]\n\n"
    + "yazses --install-completion  enable <Tab> completion for your shell\n\n"
    + "yazses --show-completion     print the completion script to inspect/customise"
    + "\n\n[bold]Help & contact[/bold]\n\n"
    + "yazses about                 author, links, and where to report issues\n\n"
    + f"Report a bug or request a feature: {branding.ISSUES}\n\n"
    + f"Contact: {branding.EMAIL}"
)

app = typer.Typer(
    name="yazses",
    cls=_FriendlyGroup,
    help=branding.TAGLINE,
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,          # bare `yazses` shows help instead of an error
    rich_markup_mode="rich",
    epilog=_APP_EPILOG,
)

model_app = typer.Typer(
    name="model",
    help="Manage speech and other models (list / download / remove).",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(model_app, rich_help_panel=_SETUP)

language_app = typer.Typer(
    name="language",
    help="Inspect dictation-language profiles and effective STT language state.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(language_app, rich_help_panel=_SETUP)


@language_app.command("list")
def language_list() -> None:
    """List the high-level language profiles YazSes can resolve coherently."""
    from yazses.language import list_profiles

    for profile in list_profiles():
        aliases = [a for a in profile.aliases if a.lower() != profile.id.lower()]
        alias_text = f"  aliases: {', '.join(aliases)}" if aliases else ""
        script = profile.output_script or "none"
        typer.echo(
            f"{profile.id:<6}  {profile.label}  "
            f"(speech={profile.speech_language}, script={script}, "
            f"recommended={profile.recommended_engine}/{profile.recommended_model})"
            f"{alias_text}"
        )


@language_app.command("status")
def language_status(
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit a machine-readable status object.",
    ),
) -> None:
    """Show the speech language, Han script, engine/model, multilingual support, and coherence."""
    import json

    from yazses.config import load_config
    from yazses.language import derive_status

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    status = derive_status(cfg)
    from yazses.language.service import inspect_language_requirements

    requirements = inspect_language_requirements(cfg, cfg.stt)
    missing_imports = requirements.missing_imports
    blocked = requirements.blocked_reason
    model_cached = requirements.model_cached

    script_dependency_available = not bool(missing_imports)
    dictation_ready = bool(
        status.coherent
        and model_cached
        and script_dependency_available
        and not blocked
    )
    # Resolved by the grammar registry's own resolver, the one the daemon calls.
    commands_enabled = status.commands_enabled
    command_language = status.command_language if commands_enabled else "disabled"
    if not commands_enabled:
        command_support = "disabled"
    elif status.command_grammar_available:
        command_support = "available"
    else:
        command_support = "unavailable"

    payload = {
        "speech_language": status.speech_language,
        "output_script": status.output_script,
        "command_language": command_language,
        "command_support": command_support,
        "engine": status.engine,
        "model": status.model,
        # #515: the checkpoint that would actually load, whether it is multilingual
        # (null = a custom checkpoint with no language data), and the cited verdict.
        "effective_model": status.effective_model,
        "multilingual": status.multilingual,
        "language_support": status.language_support,
        "support_source": status.support_source,
        "profile_match": status.profile_match,
        "custom_model": status.custom_model,
        "coherent": status.coherent,
        "dictation_ready": dictation_ready,
        "problems": list(status.problems),
        "warnings": list(status.warnings),
        "requirements": {
            "model_cached": model_cached,
            "script_dependency_available": script_dependency_available,
            "blocked_reason": blocked or "",
        },
    }

    if json_output:
        typer.echo(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        speech = status.speech_language or "auto"
        script = status.output_script or "model/default"
        profile = status.profile_match or "(custom / no exact profile)"
        if status.custom_model and status.profile_match:
            profile += " — custom model"
        typer.echo(f"Speech:        {speech}")
        typer.echo(f"Script:        {script}")
        typer.echo(f"STT:           {status.engine} / {status.model}")
        if status.effective_model and status.effective_model != status.model:
            typer.echo(f"Loads:         {status.effective_model} ({status.engine} default)")
        multilingual = {True: "yes", False: "no (English-only)", None: "unknown"}[
            status.multilingual
        ]
        typer.echo(f"Multilingual:  {multilingual}")
        support = {
            "supported": "supported",
            "unsupported": "NOT SUPPORTED — dictation is refused",
            "unknown": "unverified (custom checkpoint)",
        }.get(status.language_support, status.language_support)
        if status.support_source:
            support += f"  [source: {status.support_source}]"
        typer.echo(f"Language fit:  {support}")
        typer.echo(f"Profile match: {profile}")
        typer.echo(
            f"Model cache:   {'ready' if model_cached else 'missing'}"
        )
        if status.output_script:
            typer.echo(
                "Script dep:    "
                + ("ready" if script_dependency_available else "missing OpenCC")
            )
        if not commands_enabled:
            typer.echo("Commands:      disabled")
        elif not status.command_grammar_available:
            typer.echo(
                f"Commands:      no Tier-1 grammar for {command_language or 'auto'!r}"
            )
        else:
            grammar = (
                "Mandarin Tier-1 (edit/navigation subset)"
                if command_language == "zh"
                else "English Tier-1"
            )
            origin = "pinned" if status.command_language_pinned else "auto"
            typer.echo(f"Commands:      {grammar} [{origin}]")
        typer.echo(
            f"Dictation:     {'ready' if dictation_ready else 'NOT READY'}"
        )
        typer.echo(f"Status:        {'coherent' if status.coherent else 'INVALID'}")
        for problem in status.problems:
            typer.echo(f"  - {problem}", err=True)
        for warning in status.warnings:
            typer.echo(f"  - warning: {warning}", err=True)
        if blocked:
            typer.echo(f"  - prerequisite blocker: {blocked}", err=True)

    if not status.coherent:
        raise typer.Exit(1)


def _echo_language_set_plan(plan, candidate_stt, missing_imports, packages, blocked, model_cached):
    """Human-readable preview generated from the same plan the writer consumes."""
    from yazses.language import get_profile

    profile = get_profile(plan.canonical_profile)
    typer.echo(f"Language profile: {profile.id} — {profile.label}")
    if plan.mutations:
        typer.echo("Changes:")
        for mutation in plan.mutations:
            typer.echo(
                f"  [{mutation.section}] {mutation.key}: "
                f"{mutation.before!r} -> {mutation.after!r}"
            )
            if mutation.reason:
                typer.echo(f"    reason: {mutation.reason}")
    else:
        typer.echo("Changes: none")
    if plan.command_language_after and (
        plan.command_language_after != plan.command_language_before
    ):
        typer.echo(
            f"Command grammar: {plan.command_language_before or 'none'} -> "
            f"{plan.command_language_after} (follows [stt] language)"
        )
    for warning in plan.warnings:
        typer.echo(f"Warning: {warning}")

    typer.echo("Requirements:")
    if (candidate_stt.engine or "").strip().lower() == "faster-whisper":
        state = "cached" if model_cached else "not cached"
        typer.echo(f"  model: {candidate_stt.model} ({state})")
    if (candidate_stt.chinese_script or "").strip():
        if missing_imports:
            typer.echo(
                "  Chinese script dependency: missing "
                + ", ".join(missing_imports)
                + (f" (install: {' '.join(packages)})" if packages else "")
            )
        else:
            typer.echo("  Chinese script dependency: available")
    if blocked:
        typer.echo(f"  prerequisite blocker: {blocked}", err=True)


@language_app.command("set")
def language_set(
    profile: str = typer.Argument(
        ...,
        help="Language profile: en, zh-CN/zh-Hans, or zh-TW/zh-Hant.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Show the complete plan and prerequisites without changing anything.",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        help="Explicit faster-whisper model override.",
    ),
    engine: Optional[str] = typer.Option(
        None,
        "--engine",
        help="Explicit engine override (currently only faster-whisper is accepted).",
    ),
    recommended_model: bool = typer.Option(
        False,
        "--recommended-model",
        help="Select the profile's supported baseline instead of preserving a compatible model.",
    ),
    no_download: bool = typer.Option(
        False,
        "--no-download",
        help="Never fetch a missing speech model; refuse before writing config.",
    ),
    no_install: bool = typer.Option(
        False,
        "--no-install",
        help="Never install a missing optional Python dependency.",
    ),
    no_restart: bool = typer.Option(
        False,
        "--no-restart",
        help="Commit a valid config but leave a running daemon unchanged.",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Apply the displayed plan without an interactive confirmation.",
    ),
) -> None:
    """Switch dictation language through the shared transactional service."""
    from yazses.language import LanguageProfileError
    from yazses.language.service import (
        apply_language_change,
        prepare_language_change,
    )

    platform = get_platform()
    config_file = platform.paths.config_file
    mode: Literal["preserve", "recommended"] = (
        "recommended" if recommended_model else "preserve"
    )

    try:
        prepared = prepare_language_change(
            config_file,
            profile,
            model=model,
            engine=engine,
            mode=mode,
        )
    except LanguageProfileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1)
    except Exception as exc:
        typer.echo(f"Could not read/plan the language change: {exc}", err=True)
        raise typer.Exit(3)

    req = prepared.requirements
    _echo_language_set_plan(
        prepared.plan,
        prepared.candidate_stt,
        req.missing_imports,
        req.packages,
        req.blocked_reason,
        req.model_cached,
    )

    if dry_run:
        typer.echo("No files, packages, models, or daemon state changed (--dry-run).")
        return

    if req.blocked_reason:
        typer.echo("No config changes were made.", err=True)
        raise typer.Exit(2)
    if req.missing_imports and no_install:
        typer.echo(
            "Required Chinese script dependency is missing and --no-install was set. "
            "No config changes were made.",
            err=True,
        )
        raise typer.Exit(2)
    if not req.model_cached and no_download:
        typer.echo(
            f"Speech model {req.model!r} is not cached and --no-download was set. "
            "No config changes were made.",
            err=True,
        )
        raise typer.Exit(2)

    needs_work = bool(
        prepared.plan.mutations
        or req.missing_imports
        or not req.model_cached
    )

    def _restart_guard(current) -> None:
        if (
            not no_restart
            and platform.lifecycle.is_running()
            and (
                current.plan.restart_required
                or bool(current.requirements.missing_imports)
            )
        ):
            _refuse_while_finalizing(
                platform,
                "Changing dictation language and restarting",
                False,
            )

    if needs_work and not yes:
        # Guard before the prompt so the user is not asked to approve a change that
        # will then be refused. It is deliberately not run when -y skips the prompt:
        # there is nothing to protect there, and apply_language_change re-runs this
        # same guard through before_side_effect immediately before it acts, which is
        # the authoritative check in every path.
        _restart_guard(prepared)
        typer.confirm("Apply this language plan?", abort=True)

    result = apply_language_change(
        config_file,
        profile,
        model=model,
        engine=engine,
        mode=mode,
        allow_install=not no_install,
        allow_download=not no_download,
        echo=typer.echo,
        before_side_effect=_restart_guard,
    )

    if not result.ok:
        typer.echo(result.error, err=True)
        typer.echo("No config changes were made.", err=True)
        code = {
            "invalid": 1,
            "prerequisite": 2,
            "transaction": 3,
        }.get(result.category, 3)
        raise typer.Exit(code)

    if not result.restart_required:
        typer.echo("Already configured; all prerequisites are ready.")
        return

    if no_restart:
        typer.echo("Configuration updated. Apply it with: yazses restart")
        return

    if not platform.lifecycle.is_running():
        typer.echo(
            "Configuration updated. YazSes is not running; start it with: yazses start"
        )
        return

    _restart_daemon(platform)
    outcome, info = _wait_until_ready(platform)
    try:
        _report_start_outcome(platform, outcome, info)
    except typer.Exit:
        # Config is valid and committed; only live restart/verification failed.
        raise typer.Exit(4)


corpus_app = typer.Typer(
    name="corpus",
    help="Inspect or clear the local learning corpus.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(corpus_app, rich_help_panel=_LEARNING)

meeting_app = typer.Typer(
    name="meeting",
    help="Hands-free meeting recording with who-said-what speaker labels + notes.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(meeting_app, rich_help_panel=_DICTATION)


@app.command(
    rich_help_panel=_DICTATION,
)
def jump(
    target: str = typer.Argument(..., help="Target to jump to (e.g. 'line 10' or 'go to function main').")
) -> None:
    """Jump to a symbol or line in the active editor.

    Uses the Neovim editor bridge to resolve the target and move the cursor. VS Code
    cannot be used for jumping: its bridge supplies dictation context only.
    """
    from yazses.commands.lsp_context import LspContextProvider
    from yazses.jump.target import plan_motion, resolve_target

    bridge = LspContextProvider(editor="auto").bridge
    if not bridge.connect():
        typer.echo(
            "Editor bridge not reachable. YazSes finds Neovim through $NVIM only: run "
            "this from a terminal inside Neovim, which sets it, or set NVIM to the "
            "address you gave `nvim --listen`. It also needs pynvim (the lsp extra).\n"
            "VS Code cannot be used for jumping: its bridge supplies dictation context "
            "only and has no cursor motion, and no YazSes VS Code extension is published.",
            err=True,
        )
        raise typer.Exit(1)

    t = resolve_target(target)
    if t is None:
        typer.echo(f"Could not parse jump target from {target!r}.", err=True)
        raise typer.Exit(1)

    symbols = bridge.get_symbols()
    motion = plan_motion(t, symbols)
    if motion is None:
        typer.echo("Could not plan motion.", err=True)
        raise typer.Exit(1)

    if not bridge.apply_motion(motion.kind, motion.payload):
        typer.echo(f"Failed to apply motion {motion.kind} to {motion.payload}", err=True)
        raise typer.Exit(1)


def _meeting_dir(meeting_id: str):
    """Resolve a stored meeting's folder from its id (works without the daemon)."""
    from yazses.config import load_config
    from yazses.meeting import store

    cfg = load_config(get_platform().paths.config_file)
    return store.meetings_dir(cfg.meeting) / meeting_id


@contextmanager
def _locked_meeting(meeting_id: str, meeting_dir: Path) -> Iterator[None]:
    """Hold a meeting's lock around a command that writes it, or exit 1 saying why."""
    from yazses.meeting.lock import MeetingBusyError, MeetingLock, busy_message

    lock = MeetingLock(meeting_dir)
    try:
        lock.acquire()
    except MeetingBusyError as exc:
        typer.echo(busy_message(meeting_id, exc.pid), err=True)
        raise typer.Exit(1)
    except OSError as exc:
        typer.echo(f"Could not lock meeting {meeting_id}: {exc}", err=True)
        raise typer.Exit(1)
    try:
        yield
    finally:
        lock.release()


def _bad_transcript(meeting_id: str, meeting_dir: Path, exc: Exception) -> typer.Exit:
    """A stored ``transcript.json`` that cannot be read. Returns the Exit to raise."""
    typer.echo(
        f"Could not read {meeting_dir / 'transcript.json'}: {exc!r}\n"
        f"  If the recording was kept, rebuild it: yazses meeting recover {meeting_id} --force",
        err=True,
    )
    return typer.Exit(1)


def _parse_pairs(items):
    """Parse ``["a=b", "c=d"]`` into ``{"a": "b", "c": "d"}`` for --merge/--rename."""
    out = {}
    for item in items or []:
        if "=" not in item:
            raise typer.BadParameter(f"expected KEY=VALUE, got {item!r}")
        key, val = item.split("=", 1)
        out[key.strip()] = val.strip()
    return out


@app.command("fileopen")
def fileopen(
    query: str = typer.Argument(..., help="The spoken query to match a file against."),
    dir: Path = typer.Option(Path("."), "--dir", "-d", help="Directory to search in."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Launch immediately without confirmation."),
) -> None:
    """Open a file by voice: fuzzy matches your spoken query against files in a directory."""
    import os

    from yazses.config import load_config
    from yazses.fileopen.launcher import launch_file
    from yazses.fileopen.match import resolve_open

    # `[fileopen] threshold` is a documented, user-facing key; reading it here is what
    # makes it real. `yazses transcribe` reads its own `[recimport]` section the same
    # way — a CLI one-shot takes its settings from config even though, unlike a voice
    # feature, it is not gated on `enabled` (typing the command *is* the opt-in).
    cfg = load_config(get_platform().paths.config_file)

    try:
        files = [f for f in os.listdir(dir) if os.path.isfile(os.path.join(dir, f))]
    except OSError as e:
        typer.echo(f"Could not read directory {dir}: {e}", err=True)
        raise typer.Exit(1)

    match = resolve_open(query, files, threshold=cfg.fileopen.threshold)
    if not match:
        typer.echo(
            f"No file matched '{query}' in {dir} "
            f"(threshold {cfg.fileopen.threshold:g} — lower `[fileopen] threshold` to match loosely).",
            err=True,
        )
        raise typer.Exit(1)

    if not yes:
        typer.echo(f"Best match: {match}")
        typer.confirm("Open this file?", abort=True)

    try:
        launch_file(dir / match)
    except Exception as e:
        typer.echo(f"Failed to open {match}: {e}", err=True)
        raise typer.Exit(1)
    # Always name what was opened, `--yes` included. This picks a file by fuzzy score,
    # so the one case where the user cannot see the choice being made is exactly the
    # case where they most need to be told which file it landed on.
    typer.echo(f"Opened {match}")


@meeting_app.command("start")
def meeting_start(
    speakers: int = typer.Option(
        0, "--speakers", "-s",
        help="How many people are in the room. On this backend it is an exact count, "
             "not a maximum, so leave it at 0 unless you know the number. "
             "0 = use [meeting] max_speakers."),
) -> None:
    """Start recording a meeting (hands-free — no key to hold).

    Requires `[meeting] enabled = true` (`yazses features enable meeting`). Records
    continuously, streams a live transcript, and — at `yazses meeting stop` — writes a
    speaker-attributed transcript (and opt-in notes) to a per-meeting folder. On-device;
    audio is deleted after the post-pass unless `[meeting] retain_audio = true`.

    `--speakers N` applies to this meeting only and is never written to config: the
    next meeting has a different number of people in it, which is exactly why editing
    `[meeting] max_speakers` between meetings was never going to happen.
    """
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("meeting_start", speakers=speakers)
    if result.get("ok"):
        if result.get("warning"):
            typer.echo(f"⚠ {result['warning']}", err=True)
        if result.get("hint"):
            typer.echo(f"Note: {result['hint']}", err=True)
        typer.echo(f"Recording meeting {result['meeting_id']}.")
        typer.echo(f"  Folder: {result['dir']}")
        # Named at start, not only at stop. The transcript is being written to this file
        # as the meeting runs, and a path handed over afterwards is a path the user could
        # not have followed along with -- which is the entire point of writing it live.
        live_md = f"{result['dir']}/live-transcript.md"
        typer.echo(f"  Live transcript (written as you speak): {live_md}")
        typer.echo(f"  Follow it: tail -f {live_md}")
        typer.echo("  Watch it:  yazses meeting status")
        typer.echo("  Finish it: yazses meeting stop")
    else:
        typer.echo(f"Could not start meeting: {result.get('reason')}", err=True)
        raise typer.Exit(1)


@meeting_app.command("stop")
def meeting_stop() -> None:
    """Stop the recording and generate the speaker-labelled transcript (and notes)."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        result = client.call("meeting_stop")
    except IpcUntrustedError:
        raise
    except IpcUnreachableError:
        # A timeout and an absent daemon raise the same error, and stopping a
        # meeting routinely outlasts the 2 s IPC timeout: it waits for the
        # in-flight live decode to wind down before it answers. Reporting
        # "Daemon is not running" there tells someone they lost a meeting that
        # is, at that moment, finalizing successfully. Ask the lock — which is
        # held for the process lifetime and cannot be stale — before saying so.
        if platform.lifecycle.is_running():
            typer.echo(
                "The daemon did not answer in time — it is almost certainly still "
                "finalizing this meeting (stopping waits for the current decode)."
            )
            typer.echo("  Check progress: yazses meeting status")
            typer.echo("  Results land in: ~/.local/share/yazses/meetings/")
            raise typer.Exit(0)
        typer.echo("Daemon is not running.", err=True)
        raise typer.Exit(1)
    if result.get("ok"):
        typer.echo(f"Stopped meeting {result['meeting_id']}. Transcribing + finding speakers…")
        typer.echo(f"  Results will appear in: {result['dir']}")
        typer.echo("    transcript.md       — the batch transcript (speaker-labelled)")
        typer.echo("    live-transcript.md  — the live decode, written as you spoke")
        typer.echo("    summary.md          — what came out, and what to distrust")
        typer.echo("  Check progress: yazses meeting status")
        typer.echo(f"  Read the summary:  yazses meeting summary {result['meeting_id']}")
    else:
        typer.echo(f"Could not stop meeting: {result.get('reason')}", err=True)
        raise typer.Exit(1)


@meeting_app.command("status")
def meeting_status() -> None:
    """Show the running meeting (elapsed + live transcript) or recent meetings."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        result = client.call("meeting_status")
    except IpcCallError as exc:
        typer.echo(_ipc_failure_message(exc, _daemon_is_running()), err=True)
        raise typer.Exit(1)
    if result.get("active"):
        typer.echo(f"● Recording {result['id']} — {result['elapsed_s']:.0f}s, "
                   f"{result['line_count']} utterances")
        for line in result.get("live_lines", []):
            typer.echo(f"    {line}")
        # Only the last few utterances are shown above; the file holds all of them and
        # is being appended to right now. An older daemon does not send this key.
        if live_md := result.get("live_transcript_path"):
            typer.echo(f"  Full live transcript so far: {live_md}")
        if result.get("audio_write_failed"):
            typer.echo(
                "⚠ The recording is not being saved in full (disk full?). Free some "
                "space; `yazses logs` has the error.", err=True,
            )
    elif result.get("finalizing"):
        typer.echo("Finalizing the last meeting (transcribing + diarizing)…")
    else:
        # `.get(..., True)` and not `.get(...)`: an older daemon does not send this key,
        # and reporting "off" from a key that is absent would be a claim invented from a
        # missing fact. Unknown behaves exactly as before.
        if not result.get("enabled", True):
            # Nothing below is actionable while the feature is off. The diarization
            # advice would open "Speaker labels are on but…" -- on a machine where
            # nothing is on -- and prescribe the very command printed here, so it would
            # be a second, contradictory sentence about the same fix.
            typer.echo("Meeting Mode is off — nothing will be recorded.")
            typer.echo("Turn it on with:  yazses features enable meeting")
            recent = result.get("recent", [])
            if recent:
                typer.echo("\nMeetings recorded earlier:")
                for m in recent:
                    typer.echo(
                        f"  {_meeting_row(m)}"
                    )
            return
        diar = result.get("diarization")
        if diar:
            # One implementation of "why not, and what to do", shared with the
            # daemon's `meeting start` warning. This used to recompute the cause
            # correctly and then recommend `--download-models` whichever it was —
            # a ~45 MB download that fixes nothing when the missing piece is a
            # Python package.
            from yazses.recimport.factory import diarization_advice

            # The advice opens with "Speaker labels are on but…", so it is printed
            # as-is; prefixing it produced "Speaker labels: unavailable — Speaker
            # labels are on but…".
            if advice := diarization_advice(diar):
                typer.echo(advice)
        recent = result.get("recent", [])
        if not recent:
            typer.echo("No meetings yet. Start one with: yazses meeting start")
            return
        typer.echo("Recent meetings:")
        for m in recent:
            typer.echo(
                f"  {_meeting_row(m)}"
            )


def _format_uptime(seconds) -> str:
    """Seconds as something a person reads at a glance.

    `uptime: 48176.17s` is how this printed a daemon that had been up thirteen
    hours -- nobody converts that in their head, and two decimal places on half a
    day is precision that was never measured. The value matters most when it is
    large: a long uptime is how you notice a daemon that predates the upgrade.
    """
    if seconds is None:
        return "unknown"
    total = int(float(seconds))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        return f"{total // 60}m {total % 60}s"
    return f"{total // 3600}h {(total % 3600) // 60}m"


def _speaker_summary(m: dict) -> str:
    """How many speakers a meeting has, that it was never labelled, or that it never finished.

    "0 speaker(s)" reads as a failed transcription, and on an undiarized meeting
    it is answering a question nobody asked: speaker labelling was not attempted,
    which is a different statement from "nobody spoke". Measured on a real
    machine, an 8081-second meeting with a 1.7 MB transcript listed as
    `0 speaker(s)`.

    `is False` rather than a falsy test on purpose -- an older `meeting.json`
    without the key says nothing either way, and guessing would assert something
    the file does not contain.

    A meeting that never finalized has no `meeting.json` at all -- it is written
    once, at the end -- so every key here is absent and the fallback rendered it
    as `? speaker(s)`, which reads as "we counted and could not tell" rather than
    "this meeting never finished". The recovery line below says what happened;
    this must not contradict it.
    """
    # `recoverable` is no longer a synonym for "unfinished": a meeting that finished
    # and produced an unusable transcript is offered for recovery too, and calling it
    # unfinished is a false statement about a meeting that ran to the end. The status
    # is the fact; recoverability is a consequence, and only one of them belongs here.
    if m.get("busy") and m.get("status") != "done":
        return "in progress"
    if m.get("recoverable") and m.get("status") != "done":
        return "unfinished"
    if m.get("diarized") is False:
        return "not diarized"
    count = f"{m.get('num_speakers', '?')} speaker(s)"
    # A bare "86 speaker(s)" reads as a fact about the meeting rather than a symptom.
    # The count is the very thing under suspicion here (ADR-v2-133), so it does not get
    # to stand alone -- printing it unqualified is how a four-person meeting listed as a
    # crowd and nobody looked twice.
    return f"{count} — attribution unreliable" if m.get("attribution_suspect") else count


def _meeting_row(m: dict) -> str:
    """One line describing a stored meeting. The single renderer for all three lists.

    There were three copies of this f-string — `meeting status` has two branches and
    `meeting list` has one — and that is why `duration_s` was missing from all of them:
    adding a column meant remembering three places, so nobody did. The columns are
    ordered by what tells meetings apart fastest: when, how long, who, what came out.
    """
    from yazses.meeting import store

    parts = [str(m.get("id", ""))]
    if length := store.duration_summary(m):
        parts.append(length)
    parts.append(_speaker_summary(m) + (" +notes" if m.get("has_notes") else ""))
    # Loud, and in the columns rather than only in the advice below the row: a meeting
    # whose transcript is not a record of the meeting must not read like the others in a
    # list that is skimmed.
    if m.get("quality_suspect"):
        parts.append("⚠ BAD TRANSCRIPT")
    parts.append(str(m.get("dir", "")))
    return "  ".join(parts)


@meeting_app.command("list")
def meeting_list(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Print meetings as a JSON array (machine-readable; empty list is []).",
    ),
) -> None:
    """List stored meetings on this machine (no daemon required)."""
    import json

    from yazses.config import load_config
    from yazses.meeting import store

    cfg = load_config(get_platform().paths.config_file)
    meetings = store.list_meetings(cfg.meeting)
    if as_json:
        typer.echo(json.dumps(meetings, ensure_ascii=False, default=str))
        return
    if not meetings:
        typer.echo("No meetings found.")
        return
    for m in meetings:
        typer.echo(_meeting_row(m))
        # `list_meetings` has always set `recoverable` on a meeting that never finalized
        # but left a live.jsonl, and this listing -- the only place it would be seen --
        # dropped it. The daemon streams that file all through a meeting for exactly this
        # case, so an hour-long meeting cut short by a crash had its partial transcript
        # sitting on disk with nothing in the product acknowledging it existed.
        #
        # The recording itself is the better artefact and was missed for longer: it is
        # deleted only after the post-pass succeeds, so a crash always leaves it, and
        # `yazses meeting recover` turns it back into a real transcript.
        if m.get("recoverable"):
            lines = store.read_live_lines(m.get("dir", ""))
            for advice in store.recovery_advice(m, len(lines)):
                typer.echo(advice)
        # A meeting whose audio held nothing. Listed here because `meeting stop`
        # returns before the post-pass runs, so this listing is the first surface
        # that can know -- and by default the audio is gone by now, leaving the
        # transcript as the only thing left to distrust.
        warning = store.capture_warning(m)
        if warning:
            typer.echo(f"    {warning}")


@meeting_app.command("relabel")
def meeting_relabel(
    meeting_id: str = typer.Argument(..., help="Meeting id (see `yazses meeting list`)."),
    merge: list[str] = typer.Option(
        None, "--merge", help="Fold one speaker into another: speaker_2=speaker_1 (repeatable)."
    ),
    rename: list[str] = typer.Option(
        None, "--rename", help="Name a speaker: speaker_1=Alice (repeatable)."
    ),
    fmt: str = typer.Option("md", "--format", "-f", help="Transcript format to re-render."),
) -> None:
    """Fix speaker labels — merge two clusters and/or rename them — and re-render.

    Corrects an auto-count miscount without re-transcribing or re-diarizing (it only
    re-renders from the stored `transcript.json`). Runs locally, no daemon needed.
    The files it replaces are first copied to `attempts/` in the meeting folder.
    Refused while the meeting is still recording or being processed.
    """
    from yazses.meeting import store
    from yazses.recimport.render import VALID_FORMATS

    # Refused first: the re-render writes transcript.json before it reaches the format.
    fmt = (fmt or "md").lower()
    if fmt not in VALID_FORMATS:
        typer.echo(f"Unknown --format {fmt!r}; expected one of {', '.join(VALID_FORMATS)}.", err=True)
        raise typer.Exit(2)
    d = _meeting_dir(meeting_id)
    no_transcript = f"No transcript for meeting {meeting_id} in {d}."
    if not d.is_dir():
        typer.echo(no_transcript, err=True)
        raise typer.Exit(1)
    # Locked before the transcript is looked for: a meeting still recording has none yet,
    # and "still recording" is the answer that helps.
    with _locked_meeting(meeting_id, d):
        if not (d / "transcript.json").exists():
            typer.echo(no_transcript, err=True)
            raise typer.Exit(1)
        merges, renames = _parse_pairs(merge), _parse_pairs(rename)
        try:
            store.load_result_view(d)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise _bad_transcript(meeting_id, d, exc) from None
        try:
            written = store.relabel(d, merges=merges, renames=renames, fmt=fmt)
        except (OSError, ValueError, KeyError) as exc:
            typer.echo(f"Could not relabel {meeting_id}: {exc}", err=True)
            raise typer.Exit(1)
        utterances = store.load_result_view(d).utterances
    # As `yazses transcribe` does: a --rename naming nobody must not look like success.
    from yazses.recimport.naming import unmatched_renames

    if stray := unmatched_renames(utterances, renames):
        present = sorted({u.speaker for u in utterances if u.speaker})
        typer.echo(
            f"Note: --rename {', '.join(stray)} matched no speaker in this meeting"
            + (f"; it has {', '.join(present)}." if present else "; it is not diarized."),
            err=True,
        )
    typer.echo(f"Re-rendered {meeting_id}:")
    for name, path in written.items():
        typer.echo(f"  {name}: {path}")
    typer.echo(f"Previous versions are kept in {d / 'attempts'}")


@meeting_app.command("recover")
def meeting_recover(
    meeting_id: str = typer.Argument(..., help="Meeting id (see `yazses meeting list`)."),
    force: bool = typer.Option(
        False, "--force",
        help="Re-run even a meeting that finished cleanly (its outputs are archived, "
             "never overwritten).",
    ),
) -> None:
    """Re-run the post-pass on a meeting whose finalize never completed.

    The recording is deleted only after a successful post-pass, so a crash, a kill or an
    out-of-memory notes model leaves the whole meeting on disk. This transcribes it,
    diarizes it, and writes the same outputs. Heavy: expect it to take a while
    on CPU. The recording is never deleted here. Refused while the meeting is still
    recording or being processed.

    One difference from the live path, stated rather than discovered: enrolled
    voiceprints are not applied, so speakers come back as `speaker_N`. Naming them needs
    the daemon's cipher and embedder; use `yazses meeting relabel <id>` afterwards.
    """
    from yazses.config import load_config
    from yazses.meeting import store
    from yazses.meeting.recover import recover_meeting, recovery_refusal

    cfg = load_config(get_platform().paths.config_file)
    d = _meeting_dir(meeting_id)
    if not d.is_dir():
        typer.echo(recovery_refusal(d, {}, force=force), err=True)
        raise typer.Exit(1)
    # Held from the refusal check to the last write: the recording of a running meeting
    # looks exactly like one a crash left behind.
    with _locked_meeting(meeting_id, d):
        if (reason := recovery_refusal(d, store.read_meta(d), force=force)):
            typer.echo(reason, err=True)
            raise typer.Exit(1)
        typer.echo(f"Recovering {meeting_id} from {d / 'audio.wav'}… (this can take a while)")
        try:
            info = recover_meeting(d, cfg.meeting, stt=cfg.stt)
        except Exception as exc:  # noqa: BLE001 — model, memory or disk: all retryable
            typer.echo(
                f"Recovery failed: {exc}\n"
                f"  The recording was not deleted ({d / 'audio.wav'}), so you can run this "
                "again once the cause is fixed. `yazses doctor` checks the model.",
                err=True,
            )
            raise typer.Exit(1) from None
        if archived := info.get("archived_previous"):
            typer.echo(f"Previous outputs archived to {archived} (nothing was deleted).")
        for name, path in info["files"].items():
            typer.echo(f"Wrote {path}  ({name})")
        typer.echo("")
        for line in info.get("summary", []):
            typer.echo(line)
        if (warning := store.capture_warning(info)):
            typer.echo(f"\n{warning}", err=True)
        # A retry can collapse the same way the first pass did — the input has not changed.
        # Exiting 0 on that would report a repair that did not happen.
        if info.get("quality_suspect"):
            typer.echo(f"\n{info.get('quality_warning', '')}", err=True)
            raise typer.Exit(1)


@meeting_app.command("summary")
def meeting_summary(
    meeting_id: str = typer.Argument(
        "", help="Meeting id (see `yazses meeting list`). Omit for the most recent."
    ),
) -> None:
    """Show what a meeting produced, where each file is, and what not to trust.

    The answer to "I had a meeting — where are the notes?". Rendered from
    `meeting.json` + `quality.json` through the same function that writes `summary.md`
    at finalize, rather than by printing that file: a meeting recorded before summaries
    existed has no `summary.md` and is still described exactly like a new one, and the
    two surfaces cannot drift into describing one meeting differently.
    """
    from yazses.config import load_config
    from yazses.meeting import store
    from yazses.meeting.lock import MeetingBusyError, MeetingLock, busy_message

    cfg = load_config(get_platform().paths.config_file)
    meetings = store.list_meetings(cfg.meeting)
    if not meetings:
        typer.echo("No meetings found.")
        raise typer.Exit(1)
    if meeting_id:
        match = [m for m in meetings if m.get("id") == meeting_id]
        if not match:
            typer.echo(f"No meeting {meeting_id}. See `yazses meeting list`.", err=True)
            raise typer.Exit(1)
        meta = match[0]
    else:
        meta = meetings[0]

    mid = str(meta.get("id", ""))
    d = _meeting_dir(mid)
    # Rendering also writes (quality, live transcript, summary.md), so it takes the lock.
    # A finished meeting somebody else holds is still readable; only the writing is skipped.
    lock = MeetingLock(d)
    writable = True
    try:
        lock.acquire()
    except MeetingBusyError as exc:
        if store.read_meta(d).get("status") != "done":
            typer.echo(busy_message(mid, exc.pid), err=True)
            raise typer.Exit(1)
        writable = False
        typer.echo(
            f"Meeting {mid} is in use by another YazSes process: showing what is stored, "
            "writing nothing. Run this again once it is done.", err=True,
        )
    except OSError:
        pass  # a folder that cannot take a lock file is still worth describing
    try:
        # Read again: it may have changed between the listing and the lock.
        meta = {**meta, **store.read_meta(d), "id": mid}  # the recorded id may be stale
        # `ensure_quality`, not `read_quality`: a meeting recorded before the quality check
        # existed has no verdict, and the meeting that motivated the check is one of them.
        # It is computed from the stored transcript here and written back, so asking about
        # an old meeting repairs its record instead of reporting a blank.
        quality = store.ensure_quality(d, meta) if writable else store.read_quality(d)
        # Rendering an old meeting must not describe it as healthy just because its
        # `meeting.json` predates the field; the freshly computed verdict wins.
        meta = (
            {**meta, "quality_suspect": bool(quality.get("suspect"))} if quality else meta
        )
        if writable and store.write_live_transcript(d, mid):
            meta["live_transcript_path"] = str(d / "live-transcript.md")
        lines = store.summary_lines(
            meta, live_lines=len(store.read_live_lines(d)), quality=quality,
        )
        if writable:
            store.write_summary(d, lines)
    finally:
        lock.release()
    for line in lines:
        typer.echo(line)
    # Exit non-zero on a meeting whose transcript is not a record of the meeting, so a
    # script that checks meetings does not have to parse prose to notice.
    if meta.get("quality_suspect"):
        raise typer.Exit(2)


@meeting_app.command("notes")
def meeting_notes(
    meeting_id: str = typer.Argument(..., help="Meeting id to (re)generate notes for."),
    force: bool = typer.Option(
        False, "--force", help="Write notes even for a recording that holds no speech."
    ),
) -> None:
    """Generate meeting minutes (summary, decisions, action items) from the transcript.

    Needs `[meeting] notes = true` and a local `notes_model` GGUF (ADR-v2-128). Runs the
    model locally — expect this to take a while on CPU. Refused while the meeting is still
    recording or being processed.
    """
    from yazses.config import load_config
    from yazses.meeting import store
    from yazses.meeting.notes import (
        generate_minutes,
        notes_unavailable_reason,
        render_minutes_md,
    )

    cfg = load_config(get_platform().paths.config_file)
    d = _meeting_dir(meeting_id)
    no_transcript = f"No transcript for meeting {meeting_id} in {d}."
    if not d.is_dir():
        typer.echo(no_transcript, err=True)
        raise typer.Exit(1)
    # Held while the model runs, so the transcript cannot be replaced under the minutes.
    with _locked_meeting(meeting_id, d):
        if not (d / "transcript.json").exists():
            typer.echo(no_transcript, err=True)
            raise typer.Exit(1)
        # A transcript produced from a recording with no speech in it is Whisper
        # answering noise, and minutes are the one output nobody can tell apart from a
        # real write-up afterwards. `finalize` already skips the notes pass for these;
        # this is the same rule on the path that regenerates them by hand. Overridable,
        # because a speech detector can be wrong about a very quiet talker and the
        # transcript is right there to judge.
        # Same rule as the capture check below and for the same reason: minutes generated
        # from a collapsed decode are a confident write-up of a meeting that did not happen,
        # and no reader can tell them from a real one. `finalize` already skips the notes
        # pass for these; this is that rule on the by-hand path.
        quality_note = store.read_quality(d)
        if quality_note.get("suspect") and not force:
            from yazses.meeting.quality import warning_from_dict

            typer.echo(
                warning_from_dict(quality_note)
                or "⚠ this transcript did not pass its quality check.", err=True,
            )
            typer.echo(
                "\nRefusing to write minutes from it. Read the transcript first; pass "
                "--force if it really does hold the meeting.", err=True,
            )
            raise typer.Exit(1)

        capture_note = store.capture_warning(store.read_meta(d))
        if capture_note and not force:
            typer.echo(f"{capture_note}\n", err=True)
            typer.echo(
                "Refusing to write minutes from it — a summary of invented words reads "
                "exactly like a real one. Read the transcript first; pass --force if it "
                "does hold speech.",
                err=True,
            )
            raise typer.Exit(1)

        try:
            view = store.load_result_view(d)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise _bad_transcript(meeting_id, d, exc) from None
        # Checked BEFORE the announcement. This printed "Generating minutes locally… (this
        # can take a few minutes)" and then, immediately, that notes were off — promising
        # work that had already been ruled out. The precondition costs nothing to ask.
        if (reason := notes_unavailable_reason(cfg.meeting, utterances=view.utterances)):
            typer.echo(reason, err=True)
            raise typer.Exit(1)
        typer.echo("Generating minutes locally… (this can take a few minutes)")
        minutes = generate_minutes(
            view.utterances, cfg.meeting, speaker_names=view.speaker_names
        )
        if minutes is None:
            # Everything checkable up front passed, so this is the model itself: it loaded and
            # returned nothing usable for any window. Saying "notes are off" here would send
            # the user to a setting that is already correct.
            typer.echo(
                "The local model produced no usable minutes for this transcript. See "
                "`yazses logs` for the per-window failures.", err=True,
            )
            raise typer.Exit(1)
        try:
            previous = store.snapshot_outputs(d, ["notes.md"])
            out = store.write_notes(d, render_minutes_md(minutes))
        except OSError as exc:
            typer.echo(f"Could not write the notes: {exc}", err=True)
            raise typer.Exit(1)
        store.record_edit(d, {"has_notes": True})
        if previous:
            typer.echo(f"Previous notes kept in {previous}")
        typer.echo(f"Wrote {out}")


@meeting_app.command("enroll")
def meeting_enroll(
    meeting_id: str = typer.Argument(..., help="Meeting id (see `yazses meeting list`)."),
    speaker: str = typer.Option(..., "--speaker", help="Cluster id to enroll, e.g. speaker_1."),
    name: str = typer.Option(..., "--name", help="The person's name, e.g. Alice."),
) -> None:
    """Enroll a meeting speaker as a named voiceprint so they're auto-named next time.

    Takes that cluster's audio from the stored recording, embeds it, and saves an
    encrypted voiceprint locally (ADR-011/012 — biometric, on-device, never uploaded).
    Explicit and opt-in: it enrolls only the speaker you name. Requires the recording to
    still exist, i.e. the meeting was recorded with `[meeting] retain_audio = true`.
    """
    from yazses.config import load_config
    from yazses.learning.crypto import Cipher, load_or_create_key
    from yazses.meeting.participants import enroll_participant
    from yazses.voiceprint.factory import build_embedder, unavailable_message

    paths = get_paths()
    cfg = load_config(paths.config_file)
    d = _meeting_dir(meeting_id)
    if not (d / "transcript.json").exists():
        typer.echo(f"No transcript for meeting {meeting_id} in {d}.", err=True)
        raise typer.Exit(1)
    embedder = build_embedder(cfg.voiceprint)
    if embedder is None:
        # It named `yazses features enable voiceprint`, a capability that does not
        # exist: the command answered "Unknown feature".
        typer.echo(
            "Voiceprint embedder unavailable. " + unavailable_message(cfg.voiceprint, cfg),
            err=True,
        )
        raise typer.Exit(1)
    with _explaining_a_damaged_corpus():
        cipher = Cipher(load_or_create_key(paths.data_dir, cfg.meeting.participants_dir))
    # Replacing an enrollment is allowed -- better audio gives a better voiceprint -- but
    # it destroys biometric data the user deliberately enrolled, and a second person with
    # the same name is indistinguishable from a re-enrollment from in here. Say which
    # happened rather than letting it look like a fresh one.
    from yazses.meeting.participants import existing_participant

    replacing = existing_participant(name, cfg.meeting)
    try:
        path = enroll_participant(
            d, speaker, name, embedder=embedder, cipher=cipher, config=cfg.meeting,
            sample_rate=cfg.audio.sample_rate,
        )
    except (FileNotFoundError, ValueError) as exc:
        typer.echo(f"Could not enroll {name}: {exc}", err=True)
        raise typer.Exit(1)
    if replacing:
        typer.echo(f"Replaced the existing voiceprint for {name} ({replacing}).")
    typer.echo(f"Enrolled {name} (from {speaker}). Future meetings will auto-name them.")
    typer.echo(f"  Voiceprint: {path}  (encrypted, on-device — ADR-011/012)")


def _resolved_hotkey(platform, cfg=None) -> str:
    """The hotkey the daemon will actually bind: the configured ``[hotkey] key``
    when present, else the platform default. CLI messages should reflect what the
    user configured, not the bare platform default.

    ``cfg`` lets a command that has already loaded the config reuse it: ``load_config``
    logs every config problem on each call, so a command that loads once per helper
    printed the same "could not be read" warning once per helper."""
    try:
        if cfg is None:
            from yazses.config import load_config

            # Pass the path directly: load_config returns defaults when it doesn't
            # exist. (Passing None would fall back to the *default* user config path,
            # which may differ from this platform's config_file.)
            cfg = load_config(platform.paths.config_file)
        key = cfg.hotkey.key
        # "auto" (and the empty string) mean "use the platform default" — resolve
        # it so messages show the real key (e.g. right_alt), never the sentinel.
        if not key or key == "auto":
            return platform.default_hotkey
        return key
    except Exception:
        return platform.default_hotkey


def _configured_model(platform) -> str:
    """The STT checkpoint the daemon will load, or ``""`` if it cannot be read."""
    try:
        from yazses.config import load_config

        return load_config(platform.paths.config_file).stt.model or ""
    except Exception:
        return ""


def _daemon_needs_restart_for_model(model_id: str) -> bool:
    """Whether a running daemon is waiting on *model_id* and must be restarted.

    True only when a daemon is running AND *model_id* is the configured ``[stt]
    model``. A daemon that failed to load its model sits in an error state and
    never retries, so the fresh download is invisible to it until a restart.
    Never raises: a hint must not turn a successful download into a failure.
    """
    try:
        platform = get_platform()
        return bool(
            platform.lifecycle.is_running()
            and _configured_model(platform) == model_id
        )
    except Exception:
        return False


def _model_is_downloaded(model: str) -> bool:
    """Whether *model* needs the network before the first dictation.

    Goes through ``stt.download.is_cached``, which is also what `doctor` and
    `model list` answer with -- a second opinion here is a second answer, and the
    two screens would disagree in front of the user on the machine where it matters.
    ``is_cached`` already resolves a local directory path, so this is the whole
    predicate, not half of it.
    """
    if not model:
        return True  # nothing configured to check; say nothing rather than guess
    try:
        from yazses.stt.download import is_cached

        return is_cached(model)
    except Exception:
        return True  # never turn a cosmetic check into a scary claim


def _live_hotkey(platform) -> str:
    """The key the running daemon is *actually* listening on, or ``""``.

    The daemon binds its hotkey once, at start, and never re-reads the file. So
    `yazses hotkey set` without a `yazses restart` leaves the configured key and the
    live key disagreeing, and every surface that reads only the config then tells the
    user to hold a key that does nothing — the one failure a new user cannot diagnose,
    because the tools they are told to run all agree with each other and not with the
    machine.

    Best-effort by design, and it must stay that way: no daemon, an older daemon, a
    socket that will not answer — all mean "no second opinion", never an error. A
    diagnostic that fails because a diagnosis was unavailable is worse than one that
    quietly says less.
    """
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        if not client.is_reachable():
            return ""
        return str(
            client.call("status", consume_notifications=False).get("hotkey") or ""
        )
    except Exception:
        return ""


def _live_vad_threshold(platform) -> float | None:
    """The gate the running daemon is *actually* applying, or ``None``.

    Best-effort and silent, like `_live_hotkey`: a calibration command must still
    work with no daemon running, which is the ordinary case during first setup.
    """
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        if not client.is_reachable():
            return None
        value = client.call("status", consume_notifications=False).get("vad_threshold")
        return float(value) if value is not None else None
    except Exception:  # noqa: BLE001
        return None


def _hotkey_drift_note(platform, cfg=None) -> str:
    """The one-line warning when config and daemon disagree, else ``""``.

    ``cfg`` is an already-loaded config (see ``_resolved_hotkey``); omit it to load one.

    The rule lives in `system/doctor.py` and is shared rather than restated: `doctor`,
    `hotkey show` and `quickstart` are three surfaces answering the same question, and
    three copies of a comparison is how two of them end up saying different things.
    """
    from yazses.system.doctor import hotkey_drift_note

    try:
        if cfg is None:
            from yazses.config import load_config

            cfg = load_config(platform.paths.config_file)
        configured = (cfg.hotkey.key or "auto").strip()
    except Exception:
        return ""
    return hotkey_drift_note(
        configured,
        _live_hotkey(platform),
        default=getattr(platform, "default_hotkey", ""),
    ) or ""



def _pkg_version(name: str) -> str:
    """``importlib.metadata.version``, imported on first use rather than at module scope.

    ``importlib.metadata`` (with the ``zipfile`` and ``email`` machinery it pulls in) was
    the single largest import in ``yazses.cli`` -- about 30 ms of a ~70 ms cold start --
    and every invocation paid it: ``status``, ``stop``, ``--help`` and each shell
    completion keystroke, for a string only ``--version`` reads. Kept as a module-level
    name so tests can still replace it.
    """
    from importlib.metadata import version

    return version(name)


def _installed_version() -> str:
    """The package version, or a marker — never an exception.

    ``--version`` is the first thing anyone runs and the first thing a bug report
    quotes, so it must not be the command that crashes. It did: the PyInstaller
    bundle carries no ``.dist-info``, so ``version("yazses")`` raised
    ``PackageNotFoundError`` and `yazses --version` died with a traceback on every
    Windows .exe install. The spec now ships the metadata (``copy_metadata``);
    this keeps the command answering even if that regresses.

    Every other call site already guarded this (``__init__``, ``branding``,
    ``doctor``); the CLI was the one that did not.
    """
    from importlib.metadata import PackageNotFoundError

    try:
        return _pkg_version("yazses")
    except PackageNotFoundError:
        return "0.0.0+unknown"


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"yazses {_installed_version()}")
        raise typer.Exit()


def _show_intro_banner(*, animate: bool = True) -> None:
    """Print the logo banner, optionally preceded by the settling sound-wave.

    Only `quickstart` animates: it is the one screen a user meets before they
    know what the tool does, and the wave says "this listens" before the text
    does. Lookup commands (`about`, `status`, `features`) stay instant — nobody
    wants a 0.4 s animation in front of a version number they are grepping for.
    The ripple is skipped entirely off a TTY, under NO_COLOR, and in CI.
    """
    if animate and branding.should_animate():
        import sys as _sys
        import time

        def _write(chunk: str) -> None:
            _sys.stdout.write(chunk)
            _sys.stdout.flush()

        branding.play_ripple(write=_write, sleep=time.sleep, depth=branding.color_depth())
    typer.echo(branding.banner())
    typer.echo("")


@app.command(
    rich_help_panel=_MAINT,
    epilog=_examples(
        "yazses about    author, version, links, and where to report a bug or request a feature",
    ),
)
def about() -> None:
    """Show author, version, links, and where to report issues or request features."""
    typer.echo(branding.banner())
    typer.echo("")
    for line in branding.contact_lines():
        typer.echo(line)
    typer.echo("")
    typer.echo(
        "Found a bug or want a new feature? Open an issue at the Issues link above, "
        f"or email {branding.EMAIL}."
    )


@app.callback()
def _main(
    version: Optional[bool] = typer.Option(
        None, "--version", "-V",
        callback=_version_callback, is_eager=True, help="Show version and exit.",
    ),
) -> None:
    pass


def _force_kill_signal():
    """The strongest available termination signal, or ``None`` where none is.

    ``signal.SIGKILL`` is POSIX-only: Python's ``signal`` module does not define
    it on Windows, so naming it there raises ``AttributeError``. ``_restart_daemon``
    used to write ``_kill_yazses_daemons(signal.SIGKILL)``, and the argument is
    evaluated *before* the call — so the ``sys.platform != "linux"`` guard inside
    the function was unreachable on Windows and ``yazses restart`` crashed for the
    whole life of the guard. Reported as #330.

    Returning ``None`` rather than falling back to ``SIGTERM`` is deliberate: the
    caller has already sent ``SIGTERM``, and a second one is not a force-kill.
    """
    import signal

    return getattr(signal, "SIGKILL", None)


def _read_proc_table() -> list[tuple[int, int, int, list[str]]]:
    """Linux process table as ``(pid, ppid, real_uid, argv)`` rows, read from ``/proc``.

    A process that exits mid-scan, or whose files are unreadable, is skipped: the
    table is a snapshot and the caller re-checks nothing it cannot afford to miss.
    Kernel threads and zombies have an empty ``cmdline`` and so an empty ``argv``.
    """
    import os

    rows: list[tuple[int, int, int, list[str]]] = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return rows
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                raw = fh.read()
            with open(f"/proc/{name}/status", encoding="utf-8", errors="replace") as fh:
                status = fh.read()
        except OSError:
            continue
        ppid = uid = -1
        for line in status.splitlines():
            if line.startswith("PPid:"):
                ppid = int(line.split()[1])
            elif line.startswith("Uid:"):
                uid = int(line.split()[1])  # real uid, first of the four fields
        argv = [a.decode("utf-8", "replace") for a in raw.split(b"\0") if a]
        rows.append((int(name), ppid, uid, argv))
    return rows


def _is_daemon_argv(argv: list[str]) -> bool:
    """True when *argv* is shaped like a real YazSes daemon launch -- not merely
    mentioning one.

    ``command_for(Mode.DAEMON)`` yields no arguments past the entry point, so the
    accepted shapes are exactly these, with nothing after them:

    * ``…/yazses-daemon`` (the console script, a packaged unit's ``ExecStart``);
    * ``python -m yazses.main``;
    * ``python …/yazses-daemon`` (the console script run through its shebang).

    The old hunt was ``pgrep -f`` on the substring, so ``tail -f yazses.main.log`` or
    an editor with that file open matched, and was sent SIGTERM.
    """
    import os.path

    if not argv:
        return False
    if os.path.basename(argv[0]) == "yazses-daemon":
        return len(argv) == 1
    if not os.path.basename(argv[0]).startswith("python"):
        return False
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "-m":
            return argv[i + 1 :] == ["yazses.main"]
        if arg in ("-X", "-W"):  # interpreter options that take a separate value
            i += 2
            continue
        if arg == "-c" or not arg.startswith("-"):
            return os.path.basename(arg) == "yazses-daemon" and i == len(argv) - 1
        i += 1
    return False


def _kill_yazses_daemons(sig, process_table=None, *, uid=None, pid=None) -> int:
    """Linux: signal every yazses daemon process (systemd + detached `yazses.main`).

    Returns the count signalled. The detached `yazses start` path reparents to the
    systemd user manager and survives `systemctl stop`, so a clean restart must hunt
    them by command line, not just the PID file.

    A process is signalled only if all of these hold: it belongs to the current user,
    its argv is a real daemon launch (:func:`_is_daemon_argv`), and it is not this
    process or any ancestor of it. A match owned by someone else is not ours to stop,
    and a failed ``os.kill`` on any single process never aborts the restart.

    ``sig`` of ``None`` is a no-op, so a platform with no force-kill signal can call
    this without the caller having to branch (see :func:`_force_kill_signal`).
    ``process_table`` (a callable returning ``(pid, ppid, uid, argv)`` rows), ``uid``
    and ``pid`` default to the live system; tests inject them.
    """
    import logging
    import os
    import sys

    if sys.platform != "linux" or sig is None:
        return 0
    own_pid = os.getpid() if pid is None else pid
    own_uid = os.getuid() if uid is None else uid
    rows = (_read_proc_table if process_table is None else process_table)()
    parent_of = {p: pp for p, pp, _u, _a in rows}
    # This process and its WHOLE ancestor chain (shell, terminal, the tray that ran
    # `yazses restart` from Settings...), so a command line can never get its own
    # launcher killed. Seeded with getppid() in case the table missed it.
    safe = {own_pid}
    if pid is None:
        safe.add(os.getppid())
    cur = own_pid
    while cur in parent_of and parent_of[cur] > 0 and parent_of[cur] not in safe:
        cur = parent_of[cur]
        safe.add(cur)
    killed = 0
    for p, _pp, owner, argv in rows:
        if p in safe or owner != own_uid or not _is_daemon_argv(argv):
            continue
        try:
            os.kill(p, sig)
            killed += 1
        except ProcessLookupError:
            pass
        except OSError as exc:  # PermissionError: not ours after all; skip it
            logging.getLogger("yazses").debug("restart: cannot signal pid %s: %s", p, exc)
    return killed


def _systemd_managed() -> bool:
    import subprocess
    import sys

    if sys.platform != "linux":
        return False
    try:
        r = subprocess.run(
            ["systemctl", "--user", "list-unit-files", "yazses.service"],
            capture_output=True, text=True,
        )
        return "yazses.service" in r.stdout
    except Exception:
        return False


def _wait_for_daemon_exit(pid: int, grace_s: float = 10.0, poll_s: float = 0.1) -> bool:
    """Poll until *pid* is gone or *grace_s* elapses; True on exit.

    `restart` used to spawn the successor one fixed second after asking the
    predecessor to stop — and on Windows `stop_daemon` returned at the *ack* of
    the shutdown RPC, not at process exit, so both daemons held a live IPC
    server on the same pipe and `status` answered with the old hotkey (#330,
    reported with measured PIDs). The wait belongs here as well as in the
    platform lifecycle: this is the step that decides whether the new daemon is
    allowed to start, and it must hold for every platform's stop path, however
    that path chooses to stop.

    Never signals — the caller has already SIGTERMed and force-killed; this only
    stops asking "may I spawn yet" early. Bounded so a PID that outlives grace
    cannot wedge `restart` forever; the PID-file/recycled-PID guards downstream
    (is_running, the instance lock) remain the safety net.
    """
    import time

    from yazses.system.proc import process_alive

    deadline = time.monotonic() + grace_s
    while time.monotonic() < deadline:
        if not process_alive(pid):
            return True
        time.sleep(poll_s)
    return not process_alive(pid)


def _restart_daemon(platform) -> None:
    """Stop ALL daemons (no duplicates) and start exactly one."""
    import signal
    import time

    # Asked first: once the daemon is gone there is nobody to ask.
    meeting_active = _daemon_status_flag(platform, "meeting_active")
    if _systemd_managed():
        try:
            __import__("subprocess").run(["systemctl", "--user", "stop", "yazses"])
        except Exception:
            pass
    pid = platform.lifecycle.read_pid()
    refusal: OSError | None = None
    if pid:
        try:
            platform.lifecycle.stop_daemon(pid)
        except OSError as exc:
            refusal = exc  # said below, if the daemon really is still there
        except Exception:
            pass
    _kill_yazses_daemons(signal.SIGTERM)
    time.sleep(1)
    # The old process must be *gone*, not merely asked, before the new one exists.
    # #330: two live daemons on one pipe answered `status` in turn. Waited for before
    # the force kill too: a daemon that was asked to stop may still be typing the last
    # dictation, and a kill one second later cut it off.
    gone = _wait_for_daemon_exit(pid) if pid else True
    _kill_yazses_daemons(_force_kill_signal())  # force any survivor (no-op where unavailable)
    if not gone:
        _wait_for_daemon_exit(pid)
    lock_path = platform.paths.data_dir / "daemon.lock"
    # Unlinking a lock file a live daemon still holds lets a second instance create a
    # fresh file and lock *that* -- two daemons, every dictation typed twice. So the
    # file goes only when nobody holds it; otherwise stop here, spawning nothing.
    from yazses.system.single_instance import holder_pid

    try:
        holder = holder_pid(lock_path)
        if holder is not None and holder > 0:
            _wait_for_daemon_exit(holder, grace_s=1.0)  # a SIGKILLed holder is gone in ms
            holder = holder_pid(lock_path)
    except Exception:  # noqa: BLE001 — an unanswerable probe must not wedge restart
        holder = None
    if holder is not None:
        who = f"process {holder}" if holder > 0 else "another process"
        typer.echo(
            f"YazSes could not restart: a daemon ({who}) is still running and holds "
            f"the instance lock, and it could not be stopped. Not starting a second "
            f"one, which would type everything twice.",
            err=True,
        )
        if refusal is not None:
            typer.echo(f"  {refusal}", err=True)
        typer.echo(
            "  Stop it yourself (`yazses stop`, or end that process), then run "
            "`yazses start`. `yazses doctor` shows what is running.",
            err=True,
        )
        raise typer.Exit(1)
    if meeting_active:
        _warn_meeting_ended()
    try:
        lock_path.unlink(missing_ok=True)
    except Exception:
        pass
    platform.lifecycle.clear_pid()
    _spawn_daemon(platform)


def _spawn_daemon(platform) -> None:
    """Launch exactly one daemon. When a systemd user unit is installed we start
    it through systemd so it is supervised and self-heals (``Restart=on-failure``);
    otherwise we fall back to a detached process."""
    if _systemd_managed():
        if _systemd_unit_broken():
            # A unit whose ExecStart binary is gone (a packaged unit naming
            # /usr/bin/yazses-daemon on a pipx install) fails 203/EXEC, and after five
            # tries systemd stops retrying — so `systemctl start` would "succeed" and
            # nothing would ever run. Rewrite the user unit to this install instead.
            try:
                platform.lifecycle.install_autostart()  # writes the unit, enables --now
                return
            except Exception:  # noqa: BLE001 — fall through to a plain process
                platform.lifecycle.start_daemon_detached()
                return
        __import__("subprocess").run(["systemctl", "--user", "start", "yazses"])
    else:
        platform.lifecycle.start_daemon_detached()


def _systemd_unit_broken() -> bool:
    """True when the yazses user unit's ExecStart names a binary that does not exist."""
    from pathlib import Path

    from yazses.system import doctor

    try:
        exec_path = doctor._systemd_execstart()
    except Exception:  # noqa: BLE001 — an unanswerable question is not a reason to act
        return False
    return exec_path is not None and not Path(exec_path).exists()


def _wait_until_ready(platform, timeout: float = 20.0):
    """Poll the freshly-spawned daemon until it reports ready.

    The daemon writes its PID *before* loading the STT model / opening the mic,
    so a crash during startup (e.g. a PortAudio/ALSA abort) shows up as the PID
    appearing and then vanishing. Returns one of:

    - ``"ready"``   — daemon is up and listening for the hotkey.
    - ``"died"``    — the process exited during startup (crash / bad config).
    - ``"loading"`` — still alive but not ready before ``timeout`` (slow first-run
      model load); not an error, just informational.
    - ``"never-started"`` — no daemon process ever appeared (broken unit, missing
      binary, crash before the PID was written).

    Second element is the last IPC ``status`` dict seen (or ``None``).
    """
    import time

    deadline = time.monotonic() + timeout
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    saw_pid = False
    last_info = None
    while time.monotonic() < deadline:
        running = platform.lifecycle.is_running()
        if running:
            saw_pid = True
        elif saw_pid:
            # The PID file appeared and then the process died → crashed on startup.
            return "died", last_info
        try:
            info = client.call("status", consume_notifications=False)
            last_info = info
            state = str(info.get("state", "")).lower()
            if info.get("ready") or state in ("idle", "recording", "injecting"):
                return "ready", info
            if state == "error":
                return "died", info
        except (IpcCallError, ValueError):
            # Not up yet (IpcUnreachableError), a daemon answering mid-start with an
            # RPC error, or a socket/pipe that closed before replying (empty line ->
            # json ValueError): all transient inside a bounded wait. #330.
            pass
        time.sleep(0.25)
    if not saw_pid:
        # The PID is written before the model loads, so a slow first run always shows one.
        # No PID at all means nothing launched — a failed unit, not a slow download.
        return "never-started", last_info
    return "loading", last_info


def _ensure_autostart(platform) -> None:
    """Make a successful `yazses start` survive the next reboot.

    ``install_autostart()`` was written so that a pipx / uv-tool / pip install gets a
    login service like the packaged installs do — but nothing ever called it except
    ``yazses autostart enable``, a command you only find if you already know it exists.
    So the ordinary path was: install, `yazses start`, dictate happily, reboot, and the
    daemon is gone with nothing anywhere saying why. A daemon you must remember to
    launch is not a daemon.

    Best-effort by design: this runs only after the daemon actually came up, and any
    failure is reported in one line and otherwise ignored — not being set up for next
    login must never turn a working start into a failed command. Already-installed is
    silent; only the transition says anything, and it names the way back out.
    """
    lifecycle = getattr(platform, "lifecycle", None)
    if lifecycle is None or not hasattr(lifecycle, "install_autostart"):
        return
    try:
        installed = lifecycle.is_autostart_installed()
    except Exception:  # noqa: BLE001 — an unanswerable question is not a reason to act
        return
    if installed:
        # Windows only, for now: an earlier start pointed the entry at the console
        # binary, which opens an empty terminal window at every sign-in.
        repair = getattr(lifecycle, "repair_autostart", None)
        try:
            repaired = repair is not None and repair()
        except Exception:  # noqa: BLE001 — a working entry beats a failed start
            return
        if repaired:
            typer.echo(
                "  Fixed the login entry: YazSes now starts at login without a console window."
            )
        return
    paths = getattr(platform, "paths", None)
    if paths is not None:
        from yazses.system.autostart_choice import opted_out

        if opted_out(paths.data_dir):
            return  # `yazses autostart disable` was a choice, not a missing setup
    try:
        lifecycle.install_autostart()
    except Exception as exc:  # noqa: BLE001 — report, never fail the start
        typer.echo(
            f"  (note: could not set YazSes to start at login: {exc}\n"
            "   dictation is running now; `yazses autostart enable` retries it.)"
        )
        return
    typer.echo("  Also set to start automatically at login (`yazses autostart disable` to undo).")


def _report_start_outcome(platform, outcome: str, info) -> None:
    """Print an honest, actionable message for a start/restart outcome and set a
    non-zero exit code when the daemon failed to come up."""
    hotkey = _resolved_hotkey(platform)
    if outcome == "ready":
        typer.echo(f"YazSes started. Hold {hotkey} to dictate.")
        return
    if outcome == "loading":
        typer.echo(
            "YazSes is starting — the speech model is still loading "
            "(first run can take 10–30s). It'll be ready shortly; "
            "check with `yazses status`."
        )
        if info is None:
            # The process is alive but its IPC endpoint never answered inside the wait:
            # name it, so "still loading" is not the only thing a stuck start can say.
            try:
                platform.ipc_client_factory(platform.paths.ipc_socket).call(
                    "status", consume_notifications=False
                )
            except IpcUnreachableError as exc:
                typer.echo(f"  The daemon's IPC endpoint has not answered yet: {exc}")
            except Exception:  # noqa: BLE001 — a diagnostic line must never fail the start
                pass
        return
    # died / never-started
    if outcome == "never-started":
        typer.echo("YazSes did not start — no daemon process appeared.", err=True)
    else:
        typer.echo("YazSes failed to start — the daemon exited during startup.", err=True)
    last_error = (info or {}).get("last_error") if isinstance(info, dict) else None
    if last_error:
        typer.echo(f"  reason: {last_error}", err=True)
    explanation = _explain_start_failure(platform, last_error)
    if explanation:
        typer.echo("\n" + explanation + "\n", err=True)
    typer.echo(
        "  Run `yazses doctor` to check prerequisites and `yazses logs` for details.",
        err=True,
    )
    raise typer.Exit(1)


def _explain_start_failure(platform, last_error: str | None) -> str:
    """Cause, commands and packages for a daemon that would not start. Never raises.

    Asks the service manager first (a missing ExecStart or a crash loop leaves no daemon
    log at all), then falls back to the daemon's own log tail, then to its `last_error`.
    """
    try:
        from yazses.system import servicehealth

        text = servicehealth.explain_service_failure() if _systemd_managed() else ""
        if text:
            return text
        family = servicehealth.read_distro_family()
        chunks = [last_error or ""]
        log_file = platform.paths.log_dir / "daemon.log"
        if log_file.exists():
            chunks.append("\n".join(log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-40:]))
        finding = servicehealth.classify_log("\n".join(chunks), family)
        return servicehealth.render([finding]) if finding else ""
    except Exception:  # noqa: BLE001 — an explanation must never mask the failure it explains
        return ""


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples("yazses start    start dictating — hold the hotkey, speak, release"),
)
def start(
    no_autostart: bool = typer.Option(
        False,
        "--no-autostart",
        help="Don't also set YazSes to start at login.",
    ),
) -> None:
    """Start the YazSes daemon (restarts cleanly if one is already running).

    Loads the speech model once and listens for the hotkey. If a daemon is already
    running this **restarts** it (killing any stray duplicates) rather than spawning
    a second one — so you never end up double-typing.

    Once the daemon is up, YazSes also sets itself to start at login, so it is running
    when you next sit down instead of silently absent after a reboot. Pass
    `--no-autostart` to skip that, or undo it later with `yazses autostart disable`.
    """
    _leave_service_cgroup("start", *(["--no-autostart"] if no_autostart else []))
    platform = get_platform()
    _warn_unmet_prereqs()
    _offer_dormant_install(platform)
    _clear_stop_request(platform)
    if platform.lifecycle.is_running():
        # Starting a running daemon restarts it, so it asks what `restart` asks.
        _refuse_while_finalizing(
            platform, "Restarting", False, escape="run `yazses restart --force`"
        )
        typer.echo("YazSes is already running — restarting it cleanly...")
        _restart_daemon(platform)
    else:
        platform.lifecycle.clear_pid()
        _spawn_daemon(platform)
    outcome, info = _wait_until_ready(platform)
    # "loading" counts: the process is alive and merely still fetching the model, which
    # is exactly the first run this is meant to catch. "died" does not — a daemon that
    # cannot start is not one to wire into every login. _report_start_outcome raises
    # Exit(1) in that case, so this runs after it only for the outcomes that survive.
    _report_start_outcome(platform, outcome, info)
    if not no_autostart and outcome in ("ready", "loading"):
        _ensure_autostart(platform)


def _in_service_cgroup() -> bool:
    """True when this process is inside the daemon's own systemd unit (Linux only)."""
    from yazses.system import service_escape

    return service_escape.current_process_inside_unit()


def _leave_service_cgroup(*args: str) -> None:
    """Re-run `yazses <args>` in a scope of its own and exit with its code.

    A `restart` started from the tray or Settings is a descendant of the daemon, and
    stopping the unit kills it before it gets to the start. See system/service_escape.py.
    Does nothing when not inside the unit, or when `systemd-run` is unavailable.
    """
    if not _in_service_cgroup():
        return
    from yazses.system import service_escape

    code = service_escape.run_outside_service(command_for(Mode.CLI, *args))
    if code is not None:
        raise typer.Exit(code)


def _clear_stop_request(platform) -> None:
    """Forget an earlier `yazses stop`. Tidiness only: a tray already ignores a note
    older than itself, so a leftover could never close one started after it."""
    data_dir = getattr(getattr(platform, "paths", None), "data_dir", None)
    if data_dir is None:
        return
    from yazses.system.stop_request import clear_stop_request

    try:
        clear_stop_request(data_dir)
    except Exception:  # noqa: BLE001 — never let tidying fail a start
        pass


def _finalizing_meeting(platform) -> bool:
    """True when the daemon is mid post-pass for a meeting that has just stopped.

    Stopping the daemon here destroys work that cannot be redone. `_handle_meeting_stop`
    runs diarization and the notes inline after setting `meeting_finalizing`, the SIGTERM
    handler does not wait for it, and `yazses restart` sends SIGKILL one second later. The
    rolling `live.jsonl` survives, but the accurate batch diarization and the minutes do
    not -- and there is no `yazses meeting recover` to redo them.

    The daemon has published `meeting_finalizing` since Meeting Mode reached the tray. The
    tray reads it, to grey out "Start meeting"; nothing on the stop path did, so the one
    surface that can prevent the loss was the one not asking. Best-effort by design: an
    unreachable or older daemon answers False and the command proceeds, because refusing
    to stop a daemon you cannot query would be worse than the loss it guards against.
    """
    return _daemon_status_flag(platform, "meeting_finalizing")


def _daemon_status_flag(platform, key: str) -> bool:
    """True only when a reachable daemon's ``status`` says *key*. Never raises."""
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        if not client.is_reachable():
            return False
        return client.call("status", consume_notifications=False).get(key) is True
    except Exception:
        return False


def _warn_meeting_ended() -> None:
    """Said after a stop or restart cut off a recording meeting: how to get it back.

    A warning and not a refusal: shutting down closes the recording cleanly and nothing
    deletes it, so ``meeting recover`` can still write it up.
    """
    typer.echo(
        "Warning: a meeting was recording and has ended without notes. The recording is "
        "kept: find its id with `yazses meeting list`, then run "
        "`yazses meeting recover <id>`.",
        err=True,
    )


def _refuse_while_finalizing(
    platform, action: str, force: bool, *, escape: str = "re-run with --force"
) -> None:
    """Stop the caller when a meeting post-pass is running, unless --force."""
    if force or not _finalizing_meeting(platform):
        return
    typer.echo(
        f"A meeting is still being written up — diarization and the notes are running.\n"
        f"{action} now loses them: the live transcript survives, the speaker labels and "
        f"minutes do not.\n"
        f"Wait for `yazses meeting status` to report it done, or {escape}.",
        err=True,
    )
    raise typer.Exit(1)


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples("yazses restart    stop every daemon and start exactly one"),
)
def restart(
    force: bool = typer.Option(
        False, "--force", help="Restart even while a meeting is still being written up."
    ),
) -> None:
    """Restart the daemon — kills any stray/duplicate daemons and starts exactly one.

    Use this if dictation is being typed twice (a sign of duplicate daemons).
    """
    _leave_service_cgroup("restart", *(["--force"] if force else []))
    platform = get_platform()
    _refuse_while_finalizing(platform, "Restarting", force)
    _warn_unmet_prereqs()
    _offer_dormant_install(platform)
    _restart_daemon(platform)
    outcome, info = _wait_until_ready(platform)
    _report_start_outcome(platform, outcome, info)


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples(
        "yazses tray                show the top-bar icon (blocks; Ctrl-C to stop)",
        "yazses tray --background   launch it detached and return",
    ),
)
def tray(
    background: bool = typer.Option(
        False, "--background", "-b", help="Launch detached instead of blocking."
    ),
) -> None:
    """Show the system-tray / top-bar icon with a click-menu (mic + daemon controls).

    Pick or pin your microphone, re-calibrate, and start/stop the daemon from the menu.
    The daemon also launches this automatically when a desktop is present; run this to
    show it right now without a restart. Needs a system tray (on GNOME, the AppIndicator
    extension — standard on Ubuntu).
    """
    if background:
        import subprocess

        subprocess.Popen(
            command_for(Mode.TRAY),
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        typer.echo("Tray launched. Look for the microphone icon in your top bar.")
        return
    try:
        from yazses.tray.app import run as run_tray

        run_tray()
    except (ImportError, RuntimeError) as exc:  # no Qt, no tray library, ...
        typer.echo(f"Could not show the tray: {exc}", err=True)
        raise typer.Exit(1) from None


#: The keys `settings --page` accepts, spelled out so that `--help` does not import the
#: window's package; `tests/test_tray_settings_parity.py` holds it equal to `PAGE_KEYS`.
_SETTINGS_PAGES = (
    "overview, dictation, meetings, files, commands, features, accessibility, speech, "
    "audio, general, handsfree, updates"
)


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples(
        "yazses settings    open the settings window (needs a graphical session)",
        "yazses settings --page meetings    open it on the Meetings page",
    ),
)
def settings(
    page: Optional[str] = typer.Option(
        None, "--page", metavar="KEY",
        help="Open the window on this page: " + _SETTINGS_PAGES + "."),
    install_launcher: bool = typer.Option(
        False, "--install-launcher",
        help="Add 'YazSes Settings' to your desktop app grid, then exit."),
    uninstall_launcher: bool = typer.Option(
        False, "--uninstall-launcher",
        help="Remove the app-grid entry and its icons, then exit."),
) -> None:
    """Open the Settings window — every capability as a toggle, grouped by category.

    Reads and writes the same config keys as `yazses features enable/disable`, so
    the two never disagree. Needs a graphical session (no system tray required);
    on a headless or SSH machine use `yazses features` instead. Restart the daemon
    after applying changes: `yazses restart`.

    There is one window: if it is already open, it is brought to the front (on the
    `--page` asked for) and no second window opens.

    `--install-launcher` puts an entry in your application menu. A .deb or snap
    does this for you; a pipx or uv-tool install cannot write outside its own
    virtualenv, which left those users with a settings window and no way to reach
    it except by typing this command.
    """
    import os

    data_home = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))

    if uninstall_launcher:
        from yazses.system.launcher import uninstall_launcher as _remove

        removed = _remove(data_home)
        typer.echo(f"Removed {len(removed)} file(s)." if removed else "Nothing to remove.")
        return

    if install_launcher:
        from yazses.system.launcher import install_launcher as _install

        result = _install(data_home)
        typer.echo(result.describe())
        raise typer.Exit(0 if result.installed else 1)

    # Imported here: the window's package is not part of an ordinary start.
    from yazses.settingsui.pages import resolve_page

    if page is not None and resolve_page(page) is None:
        typer.echo(f"There is no page named {page!r}. Pages: {_SETTINGS_PAGES}", err=True)
        raise typer.Exit(2)

    from yazses.settingsui.app import run as run_settings

    run_settings(resolve_page(page))


def _warn_unmet_prereqs() -> None:
    """Print actionable warnings if system prerequisites are missing or a pending
    `input`-group re-login would leave the hotkey dead. Best-effort and silent
    when fully provisioned; never blocks startup."""
    import sys as _sys

    if _sys.platform != "linux":
        return
    try:
        from yazses.system.setup import preflight_hints

        for hint in preflight_hints():
            _echo_action_hint(hint)
    except Exception:
        pass  # a diagnostic must never prevent the daemon from starting


def _echo_action_hint(hint: str) -> None:
    """Print a preflight warning to stderr, red + bold, with any `sudo …`/`yazses …`
    command line highlighted so the one action the user must take is unmissable."""
    err = True
    typer.secho("⚠  ACTION NEEDED", fg=typer.colors.BRIGHT_RED, bold=True, err=err)
    for ln in hint.split("\n"):
        stripped = ln.strip()
        if stripped.startswith(("sudo ", "sg ", "yazses ")):
            # The actual command — brightest treatment (bold white on red).
            typer.secho(f"    {stripped}", fg=typer.colors.BRIGHT_WHITE,
                        bg=typer.colors.RED, bold=True, err=err)
        else:
            typer.secho(f"   {ln}" if not ln.startswith(" ") else ln,
                        fg=typer.colors.RED, err=err)


features_app = typer.Typer(
    name="features",
    help="See capabilities and turn them on/off (no config-editing needed).",
    context_settings=CONTEXT_SETTINGS,
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(features_app, rich_help_panel=_DAEMON)


@features_app.callback(
    invoke_without_command=True,
    epilog=_examples(
        "yazses features                  list every capability, grouped, + advice",
        "yazses features --on             show only what's currently enabled",
        "yazses features --tier rec       show only the recommended tier",
        "yazses features --category Multilingual   show one category",
        "yazses features info              describe ALL capabilities + usage examples",
        "yazses features info reflow       describe one + show a usage example",
        "yazses features enable read-back  turn one on",
        "yazses features disable cocktail  turn one off",
    ),
)
def features(
    ctx: typer.Context,
    on_only: bool = typer.Option(
        False, "--on", help="Show only capabilities that are currently ON."
    ),
    tier: Optional[str] = typer.Option(
        None, "--tier",
        help="Filter by advice tier: core, on, rec, opt, exp.",
    ),
    category: Optional[str] = typer.Option(
        None, "--category", "-c",
        help="Filter by category name (partial, case-insensitive), e.g. 'access'.",
    ),
) -> None:
    """Show every YazSes capability, grouped by what it does, with on/off + advice.

    Capabilities are clustered into functional groups (Core dictation, Accuracy &
    correction, Formatting & structure, …). Narrow the list with --on, --tier, or
    --category. Turn things on/off with `yazses features enable <name>` /
    `yazses features disable <name>` — then `yazses restart` to apply.
    """
    if ctx.invoked_subcommand is not None:
        return  # a subcommand (enable/disable) is running instead
    _echo_capabilities(get_platform(), on_only=on_only, tier=tier, category=category)


# Advice-tier synonyms accepted by `yazses features --tier`.
_TIER_ALIASES = {
    "core": "core", "on": "on", "default": "on", "default-on": "on",
    "rec": "rec", "recommended": "rec", "opt": "opt", "optional": "opt",
    "exp": "exp", "experimental": "exp",
}


#: Width of the catalogue's DOWNLOAD column. Mirrors
#: `depsize.SIZE_COLUMN_WIDTH`, which is what the labels are sized against;
#: `tests/test_cli_features_grouped.py` fails if the two drift apart. Not
#: imported at module scope because `yazses features` must not pay for an import
#: it may not need.
_SIZE_W = 9
#: Width of the NAME column. A cap rather than a measurement: the longest display
#: name is 41 characters, and sizing to it would widen every one of 147 rows by 9
#: columns to accommodate two. Prose, so it is safe to clip -- unlike TOGGLE NAME.
_NAME_W = 32


def _clip(text: str, width: int) -> str:
    """*text* trimmed to *width* columns, with an ellipsis when it did not fit."""
    return text if len(text) <= width else text[: width - 1] + "\u2026"



def _catalogue_size(feat) -> str:
    """What *feat* downloads on a fresh install, for the catalogue, or ``""``.

    Never raises: a size is a courtesy, and `yazses features` failing because one
    could not be computed would be a bad trade (same rule as
    `_feature_download_note`).
    """
    try:
        from yazses.system.depsize import catalogue_size_label

        return catalogue_size_label(feat.slug, bool(getattr(feat, "pip_packages", None)))
    except Exception:  # pragma: no cover - a size must never break the catalogue
        return ""


def _dormant_shown(cfg, shown) -> dict:
    """``slug -> DormantFeature`` for the enabled rows on screen that cannot run.

    Never raises into the catalogue (same rule as `_catalogue_size`): a probe that
    fails costs the ◐ marker, not the listing.
    """
    try:
        from yazses.system.dormant import dormant_by_slug, dormant_features

        return dict(dormant_by_slug(dormant_features(cfg, features=shown)))
    except Exception:  # pragma: no cover - a marker must never break the catalogue
        return {}


def _echo_capabilities(
    platform,
    *,
    header: str | None = None,
    on_only: bool = False,
    tier: str | None = None,
    category: str | None = None,
) -> None:
    """Print every capability (● on / ○ off), grouped by category, with advice.

    Shared by `yazses features` and the post-install/`yazses setup` summary so a
    new user always sees the full feature set. Needs no running daemon — reads the
    config file, defaulting when it doesn't exist yet. Optional filters narrow the
    view by state (on_only), advice tier, or category name.
    """
    from yazses.config import load_config
    from yazses.system.features import grouped_features

    cfg = load_config(platform.paths.config_file)

    tier_key = None
    if tier is not None:
        tier_key = _TIER_ALIASES.get(tier.strip().lower())
        if tier_key is None:
            typer.echo(
                f"Unknown tier {tier!r}. Use one of: core, on, rec, opt, exp.",
                err=True,
            )
            raise typer.Exit(1)
    cat_needle = category.strip().lower() if category else None

    def _keep(f) -> bool:
        if on_only and not f.on:
            return False
        if tier_key is not None and f.tier != tier_key:
            return False
        return True

    groups = grouped_features(cfg)
    if cat_needle:
        groups = [g for g in groups if cat_needle in g[0].lower()]

    typer.echo(
        header
        or "YazSes capabilities — toggle with `yazses features enable/disable <name>`:\n"
    )
    total = 0
    # Column widths, measured across every row the whole table will show rather than
    # per group, so the groups line up with each other too. `:<32` and `:<16` were
    # minimums, and any longer value pushed DOWNLOAD and ADVICE right for that row
    # alone -- 10 of 147 rows were ragged, and adding one 22-character slug made it
    # 11. The two columns are treated differently on purpose:
    #
    #   TOGGLE NAME is *copied* into `yazses features enable <name>`, so it grows to
    #   fit and is never truncated. A shortened slug is a command that does not run.
    #   NAME is prose and may be clipped; `yazses features info` carries the full text.
    all_shown = [f for _, _, feats in groups for f in feats if _keep(f)]
    slug_w = max([16, *(len(f.slug) for f in all_shown if f.toggleable)])
    dormant = _dormant_shown(cfg, all_shown)

    for cat, blurb, feats in groups:
        shown = [f for f in feats if _keep(f)]
        if not shown:
            continue
        on_n = sum(1 for f in shown if f.on and not f.inert)
        typer.echo(f"┌─ {cat}  ({on_n}/{len(shown)} on)")
        if blurb:
            typer.echo(f"│  {blurb}")
        typer.echo(
            f"│  {'':5}  {'NAME':<{_NAME_W}} {'TOGGLE NAME':<{slug_w}} "
            f"{'DOWNLOAD':<{_SIZE_W}} ADVICE"
        )
        for f in shown:
            if f.inert:
                mark = "◌ set"
            elif f.slug in dormant:
                mark = "◐ ON "
            else:
                mark = "● ON " if f.on else "○ off"
            slug = f.slug if f.toggleable else "—"
            size = _catalogue_size(f)
            typer.echo(
                f"│  {mark}  {_clip(f.name, _NAME_W):<{_NAME_W}} {slug:<{slug_w}} "
                f"{size:<{_SIZE_W}} {f.tier_label}"
            )
        typer.echo("└" + "─" * 40)
        total += len(shown)

    if total == 0:
        typer.echo("  No capabilities match that filter.")
        return
    if any(f.inert for f in all_shown):
        # Only when one is actually on screen: a third glyph in the legend is
        # noise on the overwhelming majority of machines, whose configs are clean.
        typer.echo(
            "\n  ◌ = your config turns it on but nothing in this build reads it,"
            " so it does nothing."
            "\n      Clear a stale key with `yazses features disable <name>`."
        )
    if dormant:
        # Same rule as ◌: only when one is on screen, and each with its own remedy,
        # because "some libraries are missing" with no command is a dead end.
        typer.echo(
            "\n  ◐ = switched on, but its libraries are not installed, so it does nothing:"
        )
        for d in dormant.values():
            typer.echo(f"      {d.slug}: {d.remedy}")
        if any(d.installable for d in dormant.values()):
            typer.echo("      Install every one that can be, in one go:  yazses features install")

    from yazses.system.features import inactive_reason

    for f in all_shown:
        # A row that reads "○ off" while the config file plainly says `enabled = true`
        # needs its reason next to it, or the file and the table look like they disagree.
        reason = inactive_reason(f.slug, cfg)
        if reason:
            typer.echo(f"\n  {reason}\n  Turn it on:  yazses features enable {f.slug}")
    typer.echo(
        f"\n  {total} shown.  ●/○ = on/off.  Apply changes with `yazses restart`."
        "\n  DOWNLOAD = what a fresh install fetches in total — packages when you"
        "\n      enable it, plus any model files the first time it runs;"
        " blank = nothing."
        "\n      A trailing + means the model files are not sized here, so the"
        "\n      figure is a floor, not the total."
        "\n  Tip: `yazses features enable dysfluency` (use the TOGGLE NAME column)."
        "\n  Filter:  --on · --tier rec · --category access"
        "\n  Describe ALL capabilities (use case + example): `yazses features info`."
        "\n  Just one: `yazses features info <name>`."
    )


def _echo_feature_card(feat, *, full: bool, cfg=None) -> None:
    """Print one capability. `full` adds the enable/disable/apply block (single view);
    the compact form (used by the catalog) is name + description + example only.
    *cfg*, when given, lets the full view say why a key the file sets is not active."""
    state = "◌ set" if feat.inert else ("● ON " if feat.on else "○ off")
    slug = feat.slug if feat.toggleable else "core"
    typer.echo(f"{state} {feat.name}  [{slug}]  ({feat.tier_label})")
    if feat.why:
        typer.echo(f"       {feat.why}")
    if feat.use_case:
        typer.echo(f"       Use when:  {feat.use_case}")
    if feat.example:
        label = "Example:" if full else "e.g.    "
        typer.echo(f"       {label}  {feat.example}")
    if full:
        if not feat.wired:
            typer.echo(
                "\n  Designed but not yet wired into this build — it cannot be "
                "enabled yet.\n  It stays listed so contributors can pick it up; "
                "see the matching design/adr/ entry."
            )
            if feat.on:
                # Printed directly under a line that said "● ON" until this pass.
                typer.echo(
                    "  Your config turns it on anyway — nothing reads that key, so"
                    " it is doing nothing."
                    f"\n  Clear it:  yazses features disable {feat.slug}"
                )
        elif feat.toggleable:
            # What it will cost, before it is spent (ADR-018). `speechbrain` alone
            # resolves to torch plus the NVIDIA CUDA stack, and until this line
            # existed the only way to find that out was to watch it download.
            note = _feature_download_note(feat)
            if note:
                typer.echo(f"\n  Cost:     {note}")
            if cfg is not None:
                from yazses.system.features import inactive_reason

                reason = inactive_reason(feat.slug, cfg)
                if reason:
                    typer.echo(f"\n  {reason}")
            typer.echo(f"\n  Enable:   yazses features enable {feat.slug}")
            typer.echo(f"  Disable:  yazses features disable {feat.slug}")
            typer.echo("  Apply:    yazses restart")
        else:
            typer.echo("\n  Always on — not toggleable.")


@features_app.command(
    "info",
    epilog=_examples(
        "yazses features info            describe EVERY capability + a usage example",
        "yazses features info reflow     describe one capability + how to toggle it",
        "yazses features info | less     page the full catalog",
    ),
)
def features_info(
    name: Optional[str] = typer.Argument(
        None,
        help="Feature name, e.g. reflow. Omit to describe EVERY capability.",
    ),
) -> None:
    """Describe a capability — what it does, a usage example, and how to toggle it.

    With no name, prints the whole catalog (every capability + example) — the one
    place that shows all features and how to use them. Pipe to a pager for long
    output, e.g. `yazses features info | less`.
    """
    from yazses.config import load_config
    from yazses.system.features import feature_status, find_feature

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)

    if name is None:
        feats = feature_status(cfg)
        on = sum(1 for f in feats if f.on)
        typer.echo(
            f"YazSes capabilities ({len(feats)} total, {on} on) — what each does "
            "and how to use it:\n"
        )
        for feat in feats:
            _echo_feature_card(feat, full=False)
            typer.echo("")
        typer.echo(
            "Turn one on:  yazses features enable <name>   then  yazses restart\n"
            "One feature:  yazses features info <name>"
        )
        return

    found = find_feature(cfg, name)
    if found is None:
        known = ", ".join(f.slug for f in feature_status(cfg))
        typer.echo(f"Unknown feature {name!r}. Names: {known}", err=True)
        raise typer.Exit(1)
    _echo_feature_card(found, full=True, cfg=cfg)


def _require_readable_config(config_file) -> None:
    """Refuse to edit a config.toml the loader cannot read.

    ``load_config`` answers such a file with defaults throughout, so a key written into it
    takes no effect, and the command would report a change that never happens.
    """
    from yazses import tomlio

    path = Path(config_file)
    if not path.exists():
        return
    try:
        tomlio.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError) as exc:
        typer.echo(
            f"Nothing was changed: {path} could not be read ({exc}), so YazSes is using the "
            "defaults for every setting. Fix that file, then run this again.",
            err=True,
        )
        raise typer.Exit(1) from None


def _apply_feature_writes(config_file, writes) -> None:
    from yazses.system.configedit import set_config_key

    _require_readable_config(config_file)
    for section, key, value, quote in writes:
        set_config_key(config_file, section, key, value, quote=quote)


@features_app.command(
    "enable",
    epilog=_examples(
        "yazses features enable read-back        turn a capability on",
        "yazses features enable cocktail --force  enable an experimental one",
        "yazses restart                          apply the change",
    ),
)
def features_enable(
    name: str = typer.Argument(..., help="Toggle name, e.g. read-back (see `yazses features`)."),
    force: bool = typer.Option(False, "--force", help="Allow enabling experimental features."),
    no_install: bool = typer.Option(
        False, "--no-install", help="Don't auto-install the feature's optional deps."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y",
        help="Don't ask before downloading an add-on (Windows installer build only).",
    ),
) -> None:
    """Turn a capability ON (writes your config), then `yazses restart` to apply.

    Use the TOGGLE NAME column from `yazses features`. Experimental features
    (e.g. cocktail, gaze) refuse to enable without --force. Any optional Python
    dependencies the feature needs are installed automatically (skip with
    --no-install). In the Windows installer build they come as a verified add-on
    download, shown with its size and confirmed first (skip the question with --yes).
    """
    from yazses.config import load_config
    from yazses.system.features import (
        EXPERIMENTAL,
        PRESET_SLUG,
        enable_caveat,
        find_feature,
        toggleable_slugs,
    )

    if name.strip().lower() == PRESET_SLUG:
        # The preset is gated on more than tier and deps: the safety floor, and the tier and
        # deps of every feature it composes (ADR-v2-148). One implementation, so the two
        # spellings of "turn it on" refuse the same files with the same words.
        handsfree_enable(force=force, no_install=no_install)
        return
    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    feat = find_feature(cfg, name)
    if feat is None:
        typer.echo(
            f"Unknown feature {name!r}. Toggle names: {', '.join(toggleable_slugs())}",
            err=True,
        )
        raise typer.Exit(1)
    if not feat.toggleable:
        # Was folded into the "Unknown feature" branch above, which is false: the
        # capability exists, `yazses features` lists it and `features info` describes
        # it. Only `enable`/`disable` claimed it did not exist -- and answered with a
        # dump of every other name, which is no help to someone who typed a real one.
        typer.echo(
            f"{feat.name} is always on and cannot be toggled — it is what YazSes does. "
            f"See `yazses features info {feat.slug}`.",
            err=True,
        )
        raise typer.Exit(1)
    if not feat.wired:
        typer.echo(
            f"{feat.name} is designed but not yet wired into this build — "
            "enabling it would change nothing (no runtime code reads its "
            "config yet).",
            err=True,
        )
        typer.echo(
            "It stays listed so contributors can pick it up; see the matching "
            "design/adr/ entry.",
            err=True,
        )
        raise typer.Exit(1)
    if feat.tier == EXPERIMENTAL and not force:
        typer.echo(f"{feat.name} is experimental — {feat.why}", err=True)
        typer.echo("Enable anyway with: yazses features enable "
                   f"{feat.slug} --force", err=True)
        raise typer.Exit(1)
    # #497: a toggle that writes [stt] keys must not half-apply a language profile
    # (Han script on English speech, an English-only engine under Mandarin). Asked
    # before the pack path and the dependency install, so a refusal costs nothing.
    from yazses.language.status import feature_toggle_refusal

    refusal = feature_toggle_refusal(cfg, feat.on_writes)
    if refusal:
        typer.echo(f"{feat.name} not enabled: {refusal}", err=True)
        raise typer.Exit(1)
    if _enable_via_pack(feat, platform.paths.config_file, cfg, yes=yes, no_install=no_install):
        return
    blocked = _feature_deps_blocked(feat)
    if blocked is not None:
        # Refuse *before* writing config. Enabling a capability whose libraries
        # can never arrive would leave a config key that nothing can honour —
        # the same lie `features enable` already refuses for unwired features.
        typer.echo(f"Can't enable {feat.name}: {blocked}", err=True)
        raise typer.Exit(1)
    _apply_feature_writes(platform.paths.config_file, feat.on_writes)
    typer.echo(f"Enabled {feat.name}.  {feat.why}")
    caveat = enable_caveat(feat.slug, cfg)
    if caveat:
        typer.echo(f"\n{caveat}\n")
    if _install_feature_deps(feat, skip=no_install) is False:
        raise typer.Exit(1)
    typer.echo("Apply it:  yazses restart")


def _feature_download_note(feat) -> str:
    """What enabling *feat* will fetch on this machine, or ``""`` (ADR-018).

    Never raises into the catalogue: a size is a courtesy, and `yazses features`
    failing because a size could not be computed would be a bad trade.
    """
    if not getattr(feat, "pip_packages", None):
        return ""
    try:
        from yazses.system.depsize import download_note

        return download_note(feat.slug, _missing_feature_deps(feat))
    except Exception:  # pragma: no cover - a size must never break the catalogue
        return ""


def _missing_feature_deps(feat) -> list[str]:
    """The feature's optional pip deps that are not importable right now."""
    if not feat.pip_packages:
        return []
    from yazses.system.deps import missing_modules

    if not feat.check_modules:
        return list(feat.pip_packages)
    return missing_modules(feat.check_modules)


def _feature_deps_blocked(feat) -> str | None:
    """Why this environment can never supply *feat*'s libraries, or ``None``.

    Only a genuinely impossible install counts. A snap whose payload already
    bundles the libraries reports nothing here, so every capability that fits
    inside the snap still enables normally.
    """
    if not _missing_feature_deps(feat):
        return None
    from yazses.system.deps import install_blocked_reason

    return install_blocked_reason(feat.pip_packages)


def _install_feature_deps(feat, *, skip: bool) -> bool:
    """Install a feature's optional pip deps when any are missing.

    Returns False only when an install was attempted and failed. The config key
    stands in that case (docs/architecture.md, "When an install fails, the config
    key stands"), so the caller must say plainly that the capability is on but
    dormant and exit non-zero — it used to print "Apply it: yazses restart" and
    exit 0 over the installer's own error, which a script, the hands-free
    preset and a skimming reader all took as success.
    """
    if not feat.pip_packages:
        return True
    from yazses.system import deps

    if not _missing_feature_deps(feat):
        return True
    # Say what this costs before spending it (ADR-018). Printed even when the
    # install proceeds: a download that turns out to be gigabytes is one the user
    # should have been able to cancel, and knowing mid-download still beats
    # knowing afterwards.
    note = _feature_download_note(feat)
    if note:
        from yazses.system.depsize import is_a_large_download

        loud = is_a_large_download(feat.slug, _missing_feature_deps(feat))
        prefix = "\n⚠  Large download — " if loud else "\n"
        typer.echo(f"{prefix}this {note}.")
        if loud:
            typer.echo(
                "   Ctrl-C now to stop. `--no-install` prints the packages instead "
                "of fetching them."
            )
    if skip:
        typer.echo(
            "Skipping dependency install (--no-install). This feature needs:\n  "
            + " ".join(feat.pip_packages)
        )
        typer.echo(
            f"It stays dormant until they are installed:  {_dormant_remedy(feat)}"
        )
        return True
    # `install_feature`, not `install_packages`: it also proves the modules import
    # afterwards, so an installer that exits 0 without providing them is reported
    # here instead of at the next daemon start. Looked up on the module so a test's
    # stand-in for either function is what runs.
    if deps.install_feature(
        feat.pip_packages, check_modules=feat.check_modules, echo=typer.echo
    ):
        return True
    typer.echo(
        f"\n{feat.name} is switched on, but its libraries did not install, so it "
        "stays dormant (the daemon and `yazses doctor` will say so).\n"
        f"Retry once the cause is fixed:  {_dormant_remedy(feat)}",
        err=True,
    )
    return False


def _dormant_remedy(feat) -> str:
    """The one command that installs *feat*'s libraries (``--force`` when needed)."""
    from yazses.system.dormant import enable_command

    return enable_command(feat)


def _pack_progress(message: str, fraction: float | None) -> None:
    typer.echo(f"  {message}")


def _echo_pack_failure(result) -> None:
    typer.echo(f"{result.title}: {result.message}", err=True)
    for step in result.steps:
        typer.echo(f"  - {step}", err=True)


def _enable_via_pack(feat, config_file, cfg, *, yes: bool, no_install: bool) -> bool:
    """Enable *feat* through an ADR-028 add-on pack, when this is a pack install.

    Returns ``False`` to hand back to the ordinary path (a source install, a format or
    channel without packs, or a feature with no pack in this build, all of which keep
    their existing answers). Returns ``True`` once it has enabled the feature, and
    raises ``typer.Exit(1)`` when it refused or the install failed. Config is written
    **only after** the pack installed and passed its import probe (ADR-028 §5); a
    refusal, a "no" at the prompt, ``--no-install``, a cancel or a failure writes nothing.
    """
    if not feat.pip_packages or not _missing_feature_deps(feat):
        return False
    from yazses.packs.context import load_context
    from yazses.packs.manage import feature_pack_status, install
    from yazses.packs.state import OK

    ctx = load_context()
    if not ctx.frozen or not ctx.runtime.supported():
        return False
    if ctx.capability.code == "elevated":
        typer.echo(f"Can't enable {feat.name}: {ctx.capability.reason}.", err=True)
        raise typer.Exit(1)
    if not ctx.capability.ok or ctx.index is None:
        return False
    entry = ctx.index.for_feature(feat.slug)
    if entry is None:
        return False
    if ctx.base_problems:
        typer.echo(
            f"Can't enable {feat.name}: this copy of YazSes carries an add-on list for "
            f"a different build ({'; '.join(ctx.base_problems)}). Reinstall YazSes from "
            "the releases page.",
            err=True,
        )
        raise typer.Exit(1)
    status = feature_pack_status(ctx, feat.slug, config_on=False)
    if status.state != OK:
        typer.echo(status.message)
        if no_install:
            typer.echo(
                f"{feat.name} was not enabled (--no-install): it stays off until its "
                f"add-on is installed. Run  yazses features enable {feat.slug}  to "
                "download it.",
                err=True,
            )
            raise typer.Exit(1)
        if not yes and not typer.confirm(
            f"Download and install the {entry.name} add-on now?", default=False
        ):
            typer.echo("Nothing was changed.", err=True)
            raise typer.Exit(1)
        result = install(ctx, entry, progress=_pack_progress)
        if not result.ok:
            _echo_pack_failure(result)
            raise typer.Exit(1)
        typer.echo(result.message)
    from yazses.system.features import enable_caveat

    _apply_feature_writes(config_file, feat.on_writes)
    typer.echo(f"Enabled {feat.name}.  {feat.why}")
    caveat = enable_caveat(feat.slug, cfg)
    if caveat:
        typer.echo(f"\n{caveat}\n")
    typer.echo("Apply it:  yazses restart")
    return True


packs_app = typer.Typer(
    name="packs",
    help="Add-ons: a feature's libraries, downloaded and verified (Windows installer build).",
    context_settings=CONTEXT_SETTINGS,
    invoke_without_command=True,
    no_args_is_help=False,
)
app.add_typer(packs_app, rich_help_panel=_SETUP)


def _packs_context():
    from yazses.packs.context import load_context

    return load_context()


@packs_app.callback(
    invoke_without_command=True,
    epilog=_examples(
        "yazses packs                     list this build's add-ons and their state",
        "yazses packs install parakeet    download, verify and install one",
        "yazses packs verify              check every installed file's SHA-256",
    ),
)
def packs_list(ctx: typer.Context) -> None:
    """List this build's add-ons: name, features, size, and whether each is installed.

    Add-ons exist only in the Windows installer build (ADR-028). Elsewhere, `yazses
    features enable <name>` installs a feature's libraries from PyPI instead.
    """
    if ctx.invoked_subcommand is not None:
        return
    from yazses.packs.manage import rows
    from yazses.packs.policy import human_bytes

    pctx = _packs_context()
    if not pctx.capability.ok:
        typer.echo(f"No add-ons here: {pctx.capability.reason}.")
        return
    if pctx.index is None:
        typer.echo(f"No add-ons: {pctx.index_error}.")
        return
    listing = rows(pctx)
    if not listing:
        typer.echo("This build publishes no add-ons.")
        return
    for row in listing:
        detail = f"  ({row.detail})" if row.detail else ""
        typer.echo(
            f"{row.name:<14} {row.state:<8} {human_bytes(row.size):>8} download, "
            f"{human_bytes(row.unpacked):>8} on disk   features: "
            f"{', '.join(row.features)}{detail}"
        )
    typer.echo(f"\nFolder: {pctx.layout.root}")


@packs_app.command("path", epilog=_examples("yazses packs path    print the add-on folder"))
def packs_path() -> None:
    """Print the folder add-ons are installed in."""
    typer.echo(str(_packs_context().layout.root))


@packs_app.command(
    "install",
    epilog=_examples(
        "yazses packs install parakeet    download and install one add-on",
        "yazses packs install --from YazSes-2.44.0-windows-x64-pack-diarization.yazpack"
        "    install a file carried here (no network)",
    ),
)
def packs_install(
    name: str | None = typer.Argument(
        None, help="Add-on name, from `yazses packs`. Optional with --from."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask before downloading."),
    from_file: Path | None = typer.Option(
        None, "--from",
        help="Install this .yazpack file instead of downloading (offline). Its name and "
             "SHA-256 must match this build's built-in add-on list.",
    ),
) -> None:
    """Download, verify and install one add-on for this build. Writes no config.

    With --from, nothing is downloaded: the file is checked against the SHA-256 built
    into this copy of YazSes, then unpacked, tested and installed the same way.
    """
    from yazses.packs.manage import install
    from yazses.packs.policy import human_bytes

    if from_file is None and name is None:
        typer.echo("Name one add-on, or pass --from <file>.", err=True)
        raise typer.Exit(2)
    pctx = _packs_context()
    if not pctx.capability.ok:
        typer.echo(f"Can't install add-ons: {pctx.capability.reason}.", err=True)
        raise typer.Exit(1)
    if from_file is not None:
        from yazses.packs.manage import install_from_file

        result = install_from_file(pctx, from_file, name=name, progress=_pack_progress)
        if not result.ok:
            _echo_pack_failure(result)
            raise typer.Exit(1)
        typer.echo(result.message)
        typer.echo("Apply it:  yazses restart")
        return
    assert name is not None
    entry = pctx.index.entry(name) if pctx.index is not None else None
    if entry is None:
        known = ", ".join(p.name for p in pctx.index.packs) if pctx.index else "none"
        typer.echo(f"No add-on called {name!r} in this build. Add-ons: {known}.", err=True)
        raise typer.Exit(1)
    typer.echo(
        f"The {name} add-on: {human_bytes(entry.size)} download, "
        f"{human_bytes(entry.unpacked_bytes)} on disk."
    )
    if not yes and not typer.confirm("Download and install it now?", default=False):
        typer.echo("Nothing was changed.", err=True)
        raise typer.Exit(1)
    result = install(pctx, entry, progress=_pack_progress)
    if not result.ok:
        _echo_pack_failure(result)
        raise typer.Exit(1)
    typer.echo(result.message)
    typer.echo("Apply it:  yazses restart")


@packs_app.command(
    "verify", epilog=_examples("yazses packs verify    check every installed add-on file")
)
def packs_verify(
    name: str | None = typer.Argument(None, help="One add-on; all when omitted."),
) -> None:
    """Check every installed file's size and SHA-256. A damaged add-on is set aside.

    An add-on that shares a library with YazSes (``onnxruntime.dll`` for diarization)
    also reports which file and version it binds to, or why it is refused.
    """
    from yazses.packs.manage import check_bindings, verify

    pctx = _packs_context()
    problems = verify(pctx, name)
    bindings = check_bindings(pctx, name)
    for b in bindings:
        typer.echo(f"{b.pack}: {b.describe()}", err=not b.ok)
    refused = [b for b in bindings if not b.ok]
    if not problems and not refused:
        typer.echo("Every installed add-on matches its record.")
        return
    for pack, problem in problems:
        build = pctx.build_dir
        if build is not None and (build / pack).is_dir():  # the move failed
            where = "It could not be set aside: quit YazSes (the tray too) and verify again."
        else:
            where = (f"It was set aside in {pctx.layout.quarantine}. "
                     f"Reinstall it: yazses packs install {pack}")
        typer.echo(f"{pack}: damaged ({problem}). {where}", err=True)
    for b in refused:
        typer.echo(
            f"{b.pack}: will not load until YazSes is repaired or updated; the add-on "
            "itself is intact and was not set aside.",
            err=True,
        )
    raise typer.Exit(1)


@packs_app.command(
    "remove", epilog=_examples("yazses packs remove parakeet    delete one add-on")
)
def packs_remove(
    name: str | None = typer.Argument(None, help="Add-on name, from `yazses packs`."),
    all_: bool = typer.Option(False, "--all", help="Remove every add-on of every build."),
) -> None:
    """Delete an installed add-on. Features that need it then read *waiting for add-on*."""
    from yazses.packs.manage import install_running, leftovers, remove

    if (name is None) == (not all_):
        typer.echo("Name one add-on, or pass --all.", err=True)
        raise typer.Exit(2)
    pctx = _packs_context()
    target = None if all_ else name
    removed = remove(pctx, target)
    left = leftovers(pctx, target)
    running = all_ and install_running(pctx)
    if removed or not (left or running):
        typer.echo(f"Removed: {', '.join(removed)}." if removed else "Nothing to remove.")
    if running:
        typer.echo(
            "An add-on install is running: its files were left, and it may still "
            "finish installing. Run this again when it is done.",
            err=True,
        )
    if left:
        typer.echo(
            f"Could not delete every file in {', '.join(str(p) for p in left)}. Quit "
            "YazSes (the tray too) and run this again.",
            err=True,
        )
    if left or running:
        raise typer.Exit(1)


@packs_app.command(
    "clean", epilog=_examples("yazses packs clean    delete leftovers and old builds' add-ons")
)
def packs_clean() -> None:
    """Delete set-aside, half-finished and old builds' add-ons (keeps what rollback needs)."""
    from yazses.packs.manage import clean, kept_for_install

    pctx = _packs_context()
    removed = clean(pctx)
    kept = kept_for_install(pctx)
    if removed or not kept:
        typer.echo(f"Removed: {', '.join(removed)}." if removed else "Nothing to clean.")
    if kept:
        typer.echo(
            f"An add-on install is running, so {' and '.join(p.name for p in kept)} "
            "were left alone. Run this again when it finishes.",
            err=True,
        )


@packs_app.command(
    "probe",
    epilog=_examples("yazses packs probe parakeet --staged DIR    test-import a pack tree"),
)
def packs_probe(
    name: str = typer.Argument(..., help="Add-on name."),
    staged: Path = typer.Option(..., "--staged", help="The unpacked add-on folder to test."),
) -> None:
    """Mount one unpacked add-on and import its entry modules (used by install and CI).

    Exits 0 on success, otherwise with a code naming the failure: 4 a missing
    standard-library module, 5 missing package metadata, 6 a pruned submodule of a
    base package, 7 a native library that failed to load, 8 another import error.
    """
    from yazses.packs.probe import run_probe
    from yazses.platform.factory import get_pack_runtime

    result = run_probe(name, staged, runtime=get_pack_runtime())
    typer.echo(result.line())
    if not result.ok:
        raise typer.Exit(result.exit_code)


@features_app.command(
    "install",
    epilog=_examples(
        "yazses features install              install what every switched-on feature lacks",
        "yazses features install read-back    only the ones named",
        "yazses features install --yes        no question (scripts)",
    ),
)
def features_install(
    names: Optional[list[str]] = typer.Argument(
        None, help="Toggle names to install for. Omit for every dormant feature."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Install without asking first."),
) -> None:
    """Install the libraries that switched-on features are missing.

    A feature turned on by editing config.toml, with `--no-install`, or before an
    update rebuilt the environment is ON but dormant: its libraries are not there,
    so it does nothing. This installs exactly what those features need — after
    showing what it will download and asking — into whatever YazSes was installed
    with (uv tool, pipx, a venv), recorded so the next update keeps it. A failed or
    interrupted install is undone. Writes no config.
    """
    from yazses.config import load_config
    from yazses.system import ondemand
    from yazses.system.dormant import dormant_features

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    items = dormant_features(cfg)
    if names:
        wanted = {n.strip() for n in names}
        unknown = sorted(wanted - {d.slug for d in items})
        if unknown:
            dormant_list = ", ".join(d.slug for d in items) or "none"
            typer.echo(
                f"Not switched on and missing libraries: {', '.join(unknown)}. "
                f"Dormant features right now: {dormant_list}.\n"
                "To turn one on and install it:  yazses features enable <name>",
                err=True,
            )
            raise typer.Exit(1)
        items = [d for d in items if d.slug in wanted]
    if not items:
        typer.echo("Every switched-on feature has its libraries. Nothing to install.")
        return
    for item in items:
        if not item.installable:
            typer.echo(f"Can't install for {item.name}: {item.remedy}", err=True)
    can = ondemand.installable(items)
    if not can:
        raise typer.Exit(1)
    typer.echo(ondemand.prompt_text(can))
    if not yes and not typer.confirm("\nInstall them now?", default=False):
        typer.echo("Nothing installed. They stay dormant until you do.")
        raise typer.Exit(1)
    failed = ondemand.install_all(can, echo=typer.echo)
    done = [d.slug for d in can if d.slug not in failed]
    if done:
        typer.echo(f"\nInstalled for: {', '.join(done)}.  Apply it:  yazses restart")
    if failed or len(can) < len(items):
        if failed:
            typer.echo(f"Still dormant: {', '.join(failed)}.", err=True)
        raise typer.Exit(1)


@features_app.command(
    "repair",
    epilog=_examples(
        "yazses features repair              list every dormant feature, ask once, install",
        "yazses features repair --dry-run    only list them and what each needs",
        "yazses features repair --yes        no question (scripts)",
    ),
)
def features_repair(
    yes: bool = typer.Option(False, "--yes", "-y", help="Install without asking first."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="List the dormant features and their packages; install nothing."
    ),
) -> None:
    """Repair every switched-on feature whose libraries are missing (shown as ON, not installed).

    Lists each dormant feature and the packages it needs — including any this
    install can never take (a snap, a frozen .app/.exe), with the reason — then
    asks once and installs them the same way `yazses features install` does: into
    whatever YazSes was installed with (`uv tool`, `pipx inject`, a venv), recorded
    so the next update keeps it, a failed install undone. Ends with one line per
    feature. Exits 0 when nothing was dormant or everything was repaired, 1 when any
    install failed, could not run here, or you said no. `--dry-run` only lists, and
    exits 0. Writes no config.
    """
    from yazses.config import load_config
    from yazses.system import ondemand
    from yazses.system.dormant import dormant_features

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    plan = ondemand.repair_plan(dormant_features(cfg))
    if plan.empty:
        typer.echo("Every switched-on feature has its libraries. Nothing to repair.")
        return
    typer.echo(ondemand.repair_text(plan))
    for item in plan.blocked:
        typer.echo(f"Can't install for {item.name}: {item.remedy}", err=True)
    if dry_run:
        typer.echo("\nDry run: nothing was installed.")
        if plan.install:
            typer.echo("Install them:  yazses features repair")
        return
    if not plan.install:
        raise typer.Exit(1)
    if not yes and not typer.confirm("\nInstall them now?", default=False):
        typer.echo("Nothing installed. They stay dormant until you do.")
        raise typer.Exit(1)
    failed = ondemand.install_all(plan.install, echo=typer.echo)
    typer.echo("\nRepair summary:")
    for line in ondemand.repair_summary(plan, failed):
        typer.echo(line)
    if len(failed) < len(plan.install):
        typer.echo("Apply it:  yazses restart")
    code = ondemand.repair_exit_code(plan, failed)
    if code:
        raise typer.Exit(code)


def _offer_dormant_install(platform) -> None:
    """At the moment of need — starting the daemon — offer the install, once.

    Only in an interactive terminal: an autostart entry, a service unit or a script
    has no one to answer, and a prompt there would hang it. The default is No, and
    a No changes nothing; the daemon will still announce the dormant features.
    Never raises: a probe that fails must not stop the daemon from starting.
    """
    import sys

    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return
        from yazses.config import load_config
        from yazses.system import ondemand
        from yazses.system.dormant import dormant_features

        can = ondemand.installable(dormant_features(load_config(platform.paths.config_file)))
        text = ondemand.prompt_text(can)
        if not text:
            return
        typer.echo(text)
        if not typer.confirm("Install their libraries now?", default=False):
            typer.echo("Skipped. Any time later:  yazses features install\n")
            return
        failed = ondemand.install_all(can, echo=typer.echo)
        if failed:
            typer.echo(f"Still dormant: {', '.join(failed)}. Starting anyway.\n", err=True)
    except (KeyboardInterrupt, typer.Abort):
        typer.echo("\nSkipped.")
    except Exception:  # noqa: BLE001 - never block the daemon on an optional offer
        return


@features_app.command(
    "disable",
    epilog=_examples(
        "yazses features disable cocktail    turn a capability off",
        "yazses restart                      apply the change",
    ),
)
def features_disable(
    name: str = typer.Argument(..., help="Toggle name, e.g. cocktail (see `yazses features`)."),
) -> None:
    """Turn a capability OFF (writes your config), then `yazses restart` to apply."""
    from yazses.config import load_config
    from yazses.system.features import PRESET_SLUG, find_feature, toggleable_slugs

    if name.strip().lower() == PRESET_SLUG:
        # Same as `yazses handsfree disable`: it also pauses every hands-free input at once,
        # so the pointer and switch stop now rather than at the restart.
        handsfree_disable()
        return
    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    feat = find_feature(cfg, name)
    if feat is None:
        typer.echo(
            f"Unknown feature {name!r}. Toggle names: {', '.join(toggleable_slugs())}",
            err=True,
        )
        raise typer.Exit(1)
    if not feat.toggleable:
        # Was folded into the "Unknown feature" branch above, which is false: the
        # capability exists, `yazses features` lists it and `features info` describes
        # it. Only `enable`/`disable` claimed it did not exist -- and answered with a
        # dump of every other name, which is no help to someone who typed a real one.
        typer.echo(
            f"{feat.name} is always on and cannot be toggled — it is what YazSes does. "
            f"See `yazses features info {feat.slug}`.",
            err=True,
        )
        raise typer.Exit(1)
    _apply_feature_writes(platform.paths.config_file, feat.off_writes)
    typer.echo(f"Disabled {feat.name}.")
    if not feat.wired:
        typer.echo(
            f"Note: {feat.name} was never wired into this build — this only "
            "cleans up the config key an older version may have written."
        )
    typer.echo("Apply it:  yazses restart")


@features_app.command(
    "reset",
    epilog=_examples(
        "yazses features reset --dry-run   show what would change, write nothing",
        "yazses features reset             restore defaults (asks first)",
        "yazses restart                    apply the change",
    ),
)
def features_reset(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the confirmation prompt."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="List what would change and write nothing."
    ),
    no_install: bool = typer.Option(
        False, "--no-install", help="Don't auto-install optional deps for what it turns on."
    ),
) -> None:
    """Restore every capability to the state a fresh install ships with.

    The same "Restore defaults" the settings window offers, for machines with no
    graphical session — an SSH box, a server, or a distribution too old for
    PySide6. Only capabilities that are off their default are written, so your
    config file (and its comments) is not churned to change three lines.

    Your hotkey, microphone, vocabulary and any hand-edited settings are left
    alone: this resets the feature switches, not the whole file.
    """
    from yazses.config import load_config
    from yazses.system.features import default_drift

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    drift = default_drift(cfg)

    if not drift:
        typer.echo("Every capability is already at its default. Nothing to do.")
        return

    turning_on = [f for f, desired in drift if desired]
    turning_off = [f for f, desired in drift if not desired]
    typer.echo(f"{len(drift)} capabilit{'y' if len(drift) == 1 else 'ies'} differ(s) "
               "from the defaults:\n")
    for feat in turning_on:
        typer.echo(f"  ○ → ● ON   {feat.name}  [{feat.slug}]")
    for feat in turning_off:
        typer.echo(f"  ● → ○ off  {feat.name}  [{feat.slug}]")

    if dry_run:
        typer.echo("\nDry run — nothing was written. Drop --dry-run to apply.")
        return
    if not yes and not typer.confirm("\nRestore these to their defaults?"):
        typer.echo("Cancelled — nothing was written.")
        raise typer.Exit(1)

    written = 0
    failed: list[str] = []
    for feat, desired in drift:
        # A default-on capability whose libraries this environment can never
        # supply (a read-only snap, say) is skipped rather than written: the same
        # refusal `features enable` makes, for the same reason — a config key
        # nothing can honour is a lie, not a default.
        if desired and (blocked := _feature_deps_blocked(feat)) is not None:
            typer.echo(f"  Skipped {feat.name}: {blocked}", err=True)
            continue
        _apply_feature_writes(
            platform.paths.config_file, feat.on_writes if desired else feat.off_writes
        )
        written += 1
        if desired and _install_feature_deps(feat, skip=no_install) is False:
            failed.append(feat.slug)
    typer.echo(f"\nRestored {written} capabilit{'y' if written == 1 else 'ies'} "
               "to their defaults.")
    if failed:
        typer.echo(
            f"Libraries did not install for: {', '.join(failed)} — on but dormant.",
            err=True,
        )
        typer.echo("Apply the rest:  yazses restart")
        raise typer.Exit(1)
    typer.echo("Apply it:  yazses restart")


vocab_app = typer.Typer(
    name="vocab",
    help="Manage your personal dictionary (words STT mis-hears).",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(vocab_app, rich_help_panel=_SETUP)


@contextmanager
def _refusing_a_non_utf8_vocabulary(path):
    """One sentence, not a traceback: a file that cannot be read exactly is not rewritten."""
    try:
        yield
    except UnicodeDecodeError:
        typer.echo(f"{path} is not UTF-8 text. Re-save it as UTF-8 and try again.", err=True)
        raise typer.Exit(1) from None


@vocab_app.command(
    "add",
    epilog=_examples(
        "yazses vocab add YazSes             add one word/name",
        "yazses vocab add Kubernetes kubectl  add several at once",
        "yazses vocab list                   check what is in the dictionary",
    ),
)
def vocab_add(
    words: list[str] = typer.Argument(..., help="One or more words/names to add."),
) -> None:
    """Add words to the dictionary so YazSes spells them right — no restart needed.

    Good for names, jargon, and acronyms that Whisper keeps mis-hearing. The
    words are primed into the STT prompt; they bias recognition, not force it.
    """
    from yazses.system.vocabulary import add_vocab, load_vocab, vocab_path

    platform = get_platform()
    path = vocab_path(platform.paths.config_file.parent)
    before = {w.lower() for w in load_vocab(path)}
    with _refusing_a_non_utf8_vocabulary(path):
        full = add_vocab(path, words)
    # `add_vocab` drops blanks and case-insensitive duplicates, so what the user typed
    # is not what was added. Echoing the argument back reported `yazses vocab add ""`
    # as "Added . Dictionary now has 0 word(s)." -- a success message for nothing, next
    # to a count that contradicts it.
    added = [w for w in full if w.lower() not in before]
    if not added:
        typer.echo(
            "Nothing was added: every word given was blank or already in the "
            "dictionary. Run `yazses vocab list` to see what is."
        )
        raise typer.Exit(1)
    typer.echo(f"Added {', '.join(added)}. Dictionary now has {len(full)} word(s).")
    typer.echo("In effect from your next dictation — no restart needed.")


@vocab_app.command(
    "list",
    epilog=_examples("yazses vocab list    show every word in your personal dictionary"),
)
def vocab_list() -> None:
    """Show the words in your personal dictionary."""
    from yazses.system.vocabulary import load_vocab, vocab_path

    platform = get_platform()
    words = load_vocab(vocab_path(platform.paths.config_file.parent))
    if not words:
        typer.echo("Dictionary is empty. Add words with: yazses vocab add <word> ...")
        return
    for w in words:
        typer.echo(f"  {w}")


@vocab_app.command(
    "remove",
    epilog=_examples("yazses vocab remove kubectl    drop a word; no restart needed"),
)
def vocab_remove(word: str = typer.Argument(..., help="The word to remove.")) -> None:
    """Remove a word from your personal dictionary — no restart needed."""
    from yazses.system.vocabulary import load_vocab, remove_vocab, vocab_path

    platform = get_platform()
    path = vocab_path(platform.paths.config_file.parent)
    before = len(load_vocab(path))
    with _refusing_a_non_utf8_vocabulary(path):
        remaining = remove_vocab(path, word)
    if len(remaining) == before:
        typer.echo(
            f"{word!r} is not in your dictionary, so nothing was removed. "
            "Run `yazses vocab list` to see what is."
        )
        raise typer.Exit(1)
    typer.echo(f"Removed {word!r}. Dictionary now has {len(remaining)} word(s).")
    typer.echo("In effect from your next dictation — no restart needed.")


def _output_refusal(target: Path, paths: Any, *inputs: Path) -> Optional[str]:
    """Why an ``-o`` destination must not be written (YazSes's own files, or an input)."""
    from yazses.system.output_guard import refusal

    return refusal(target, config_file=paths.config_file, data_dir=paths.data_dir, inputs=inputs)


@vocab_app.command(
    "export",
    epilog=_examples(
        "yazses vocab export                       print the dictionary to stdout",
        "yazses vocab export -o vocab.txt          save it to a file",
        "yazses vocab export | ssh box 'yazses vocab import -'   copy it to another machine",
    ),
)
def vocab_export(
    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Write here instead of stdout."),
) -> None:
    """Print your personal dictionary, one entry per line.

    Defaults to stdout so it pipes and redirects like any other tool.
    """
    from yazses.system.vocabulary import export_vocab, vocab_path

    platform = get_platform()
    text = export_vocab(vocab_path(platform.paths.config_file.parent))
    if output is None:
        # No trailing blank line: typer.echo would add a second newline to text
        # that already ends in one, and the round-trip has to be byte-exact.
        from yazses.system import streams

        if not streams.write_out(text):
            raise typer.Exit(1)  # no console (windowed build): fail loudly, not silently
        return
    if why := _output_refusal(output, platform.paths):
        typer.echo(f"{why} Choose another path with -o.", err=True)
        raise typer.Exit(1)
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    except OSError as exc:
        typer.echo(f"Could not write {output}: {exc.strerror or exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Wrote {len(text.splitlines())} word(s) to {output}.")


@vocab_app.command(
    "import",
    epilog=_examples(
        "yazses vocab import team-jargon.txt       merge into your dictionary",
        "yazses vocab import -                     read from stdin",
        "yazses vocab import backup.txt --replace  discard yours and use theirs",
    ),
)
def vocab_import(
    source: str = typer.Argument(..., help="File to import, or '-' for stdin."),
    merge: bool = typer.Option(
        True, "--merge/--replace",
        help="Merge into the existing dictionary (default), or replace it entirely."),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the confirmation for --replace."),
) -> None:
    """Add entries from a file (or stdin) to your personal dictionary.

    Merging is the default and de-duplicates, because repeated imports would
    otherwise grow the file and dilute the STT prompt — every entry is primed into
    the decoder, and prompt length is not free.
    """
    from yazses.system.vocabulary import import_vocab, vocab_path

    not_utf8 = "is not UTF-8 text, so it cannot be imported. Re-save it as UTF-8 and try again."
    if source == "-":
        try:
            text = sys.stdin.read()
        except UnicodeDecodeError:
            typer.echo(f"stdin {not_utf8}", err=True)
            raise typer.Exit(1)
    else:
        path = Path(source)
        if path.is_dir():
            typer.echo(
                f"{source} is a directory, not a file. Name a file inside it, or use '-' for stdin.",
                err=True,
            )
            raise typer.Exit(1)
        if not path.is_file():
            typer.echo(f"No such file: {source}", err=True)
            raise typer.Exit(1)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            typer.echo(f"{source} {not_utf8}", err=True)
            raise typer.Exit(1)
        except OSError as exc:
            typer.echo(f"Could not read {source}: {exc.strerror or exc}", err=True)
            raise typer.Exit(1)

    platform = get_platform()
    target = vocab_path(platform.paths.config_file.parent)

    if not merge:
        # Destructive, and one keystroke away from --merge. Confirm unless the
        # user has said they mean it.
        from yazses.system.vocabulary import load_vocab

        current = len(load_vocab(target))
        if current and not yes:
            typer.confirm(
                f"--replace discards your {current} existing word(s). Continue?",
                abort=True,
            )

    with _refusing_a_non_utf8_vocabulary(target):
        full, added = import_vocab(target, text, replace=not merge)
    if merge:
        typer.echo(
            f"Imported {added} new word(s); dictionary now has {len(full)}."
            + (" (the rest were already there)" if added < len(full) else "")
        )
    else:
        typer.echo(f"Replaced the dictionary with {len(full)} word(s).")
    typer.echo("In effect from your next dictation — no restart needed.")


acronyms_app = typer.Typer(
    name="acronyms",
    help="Manage a persistent acronym glossary and expand acronyms in text — offline.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(acronyms_app, rich_help_panel=_DICTATION)


def _acronyms_path():
    from yazses.acronyms.store import glossary_path

    return glossary_path(get_platform().paths.config_file.parent)


@acronyms_app.command(
    "add",
    epilog=_examples('yazses acronyms add API "Application Programming Interface"'),
)
def acronyms_add(
    acronym: str = typer.Argument(..., help="The acronym, e.g. API."),
    full: list[str] = typer.Argument(..., help="Its full form, e.g. Application Programming Interface."),
) -> None:
    """Register an acronym → full-form expansion in your glossary."""
    from yazses.acronyms.store import add_entry

    try:
        glossary = add_entry(_acronyms_path(), acronym, " ".join(full))
    except ValueError as exc:
        typer.echo(f"Nothing was saved: {exc}.", err=True)
        raise typer.Exit(1) from None
    typer.echo(f"Saved {acronym.upper()}. Glossary now has {len(glossary)} entr(y/ies).")


@acronyms_app.command("list", epilog=_examples("yazses acronyms list    show every stored acronym"))
def acronyms_list() -> None:
    """Show your stored acronym glossary."""
    from yazses.acronyms.store import load_glossary

    glossary = load_glossary(_acronyms_path())
    if not glossary:
        typer.echo("Glossary is empty. Add one with: yazses acronyms add <ACR> <full form>")
        return
    for acr, full in glossary.items():
        typer.echo(f"  {acr}\t{full}")


@acronyms_app.command("remove", epilog=_examples("yazses acronyms remove API    drop an entry"))
def acronyms_remove(acronym: str = typer.Argument(..., help="The acronym to remove.")) -> None:
    """Remove an acronym from your glossary."""
    from yazses.acronyms.store import _key, load_glossary, remove_entry

    path = _acronyms_path()
    if _key(acronym) not in load_glossary(path):
        typer.echo(
            f"{acronym!r} is not in your glossary, so nothing was removed. "
            "Run `yazses acronyms list` to see what is.",
            err=True,
        )
        raise typer.Exit(1)
    glossary = remove_entry(path, acronym)
    typer.echo(f"Removed {acronym.upper()}. Glossary now has {len(glossary)} entr(y/ies).")


@acronyms_app.command(
    "expand",
    epilog=_examples(
        'yazses acronyms add API "Application Programming Interface"   (needed first)',
        'yazses acronyms expand "The API and the API"',
        "  -> The Application Programming Interface (API) and the API",
        "cat notes.txt | yazses acronyms expand           read stdin",
    ),
)
def acronyms_expand(
    text: Optional[str] = typer.Argument(None, help="Text to expand (omit to read stdin)."),
) -> None:
    """Expand known acronyms on first use ('Full Name (ACR)'), contract after — offline.

    Use it when: you have a stored glossary and want a draft where every acronym is
    spelled out the first time it appears, per house style, without hand-editing.

    Uses your saved glossary (`yazses acronyms add`). Reads the TEXT argument, or
    standard input when omitted.
    """
    import sys as _sys

    from yazses.acronyms.glossary import expand_document
    from yazses.acronyms.store import load_glossary

    glossary = load_glossary(_acronyms_path())
    src = text if text is not None else _sys.stdin.read()
    if not glossary:
        # Without this the command echoes its input back unchanged and says nothing,
        # which reads as "there was nothing to expand" rather than "the glossary this
        # works from is empty". On stderr so a pipe still receives only the text.
        typer.echo(
            "Glossary is empty, so nothing was expanded. Add an entry with: "
            "yazses acronyms add <ACR> <full form>",
            err=True,
        )
    typer.echo(expand_document(src, glossary))


wordgoal_app = typer.Typer(
    name="wordgoal",
    help="Track words written against a writing goal, across invocations — offline.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(wordgoal_app, rich_help_panel=_DICTATION)


def _wordgoal_path():
    from yazses.wordgoal.store import wordgoal_path

    return wordgoal_path(get_platform().paths.config_file.parent)


@wordgoal_app.command(
    "add",
    epilog=_examples(
        'yazses wordgoal add "the words I just wrote"   add a chunk to the running count',
        "cat draft.txt | yazses wordgoal add             count a whole file",
    ),
)
def wordgoal_add(
    text: Optional[str] = typer.Argument(None, help="Text to count (omit to read stdin)."),
) -> None:
    """Add a chunk of text to your running word count and show progress."""
    import sys as _sys

    from yazses.wordgoal.store import load_state, save_state
    from yazses.wordgoal.tracker import count_words, render_progress

    src = text if text is not None else _sys.stdin.read()
    st = load_state(_wordgoal_path())
    st = save_state(_wordgoal_path(), count=st["count"] + count_words(src), goal=st["goal"])
    typer.echo(render_progress(st["count"], st["goal"]))


@wordgoal_app.command("status", epilog=_examples("yazses wordgoal status    show progress toward your goal"))
def wordgoal_status() -> None:
    """Show your current word count and goal progress."""
    from yazses.wordgoal.store import load_state
    from yazses.wordgoal.tracker import render_progress

    st = load_state(_wordgoal_path())
    typer.echo(render_progress(st["count"], st["goal"]))


@wordgoal_app.command("goal", epilog=_examples("yazses wordgoal goal 500    set a 500-word target"))
def wordgoal_goal(
    words: int = typer.Argument(..., help="Target word count (0 clears the goal)."),
) -> None:
    """Set (or clear, with 0) your writing goal."""
    from yazses.wordgoal.store import load_state, save_state
    from yazses.wordgoal.tracker import render_progress

    st = load_state(_wordgoal_path())
    st = save_state(_wordgoal_path(), count=st["count"], goal=words)
    typer.echo(render_progress(st["count"], st["goal"]))


@wordgoal_app.command("reset", epilog=_examples("yazses wordgoal reset    zero the count (keeps the goal)"))
def wordgoal_reset() -> None:
    """Reset the word count to zero (keeps the goal)."""
    from yazses.wordgoal.store import load_state, save_state

    st = load_state(_wordgoal_path())
    save_state(_wordgoal_path(), count=0, goal=st["goal"])
    typer.echo("Word count reset to 0.")


staged_app = typer.Typer(
    name="staged",
    help="Speak, review, then commit — dictation lands in a buffer instead of typing.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(staged_app, rich_help_panel=_DICTATION)


#: How long `yazses staged commit` waits (seconds). The daemon answers once the text is
#: typed, and keystroke typing of a long buffer takes far longer than the default 2 s.
_STAGED_COMMIT_WAIT_S = 60.0


def _staged_call(action: str) -> dict | None:
    """Talk to the daemon's staged buffer, or explain why we cannot."""
    platform = get_platform()
    if not platform.lifecycle.is_running():
        typer.echo("YazSes is not running — there is no staged buffer. Start it with `yazses start`.")
        return None
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        wait_s = _STAGED_COMMIT_WAIT_S if action == "commit" else None
        return client.call("staged", wait_s=wait_s, action=action)
    except IpcTimeoutError:
        raise  # slow, not starting: it may already have typed or dropped the buffer
    except IpcUntrustedError:
        raise  # not starting either: the root group says why
    except IpcUnreachableError:
        typer.echo("YazSes is starting up — try again in a moment.")
        return None


@staged_app.command("status", epilog=_examples("yazses staged status    what is waiting to be typed"))
def staged_status() -> None:
    """Show what is pending review, and whether staged mode is on."""
    info = _staged_call("status")
    if info is None:
        raise typer.Exit(1)
    pending = info.get("pending") or {}
    if not pending.get("enabled"):
        typer.echo("Staged mode is OFF — dictation types straight into the focused app.")
        typer.echo("Turn it on with `yazses features enable staged`.")
    typer.echo(pending.get("summary") or "Nothing pending.")
    # All of it: what will be typed has to be readable before it is committed. An
    # older daemon sends only the preview.
    text = str(info.get("text") or pending.get("preview") or "")
    if text:
        typer.echo("")
        for line in text.split("\n"):
            typer.echo(f"  {line}")


@staged_app.command("commit", epilog=_examples("yazses staged commit    type everything pending"))
def staged_commit() -> None:
    """Type everything pending into the focused app and clear the buffer."""
    info = _staged_call("commit")
    if info is None:
        raise typer.Exit(1)
    if not info.get("committed"):
        # "Nothing staged" is not a failure to report as one, but it is not a
        # success either — the user asked for text to appear and none did.
        typer.echo(f"Nothing typed — {info.get('detail', 'nothing staged')}.")
        raise typer.Exit(1)
    from yazses.postprocess.cjk import count_words

    words = count_words(str(info.get("text", "")))
    typer.echo(f"Committed {words} word{'s' if words != 1 else ''}.")


@staged_app.command("discard", epilog=_examples("yazses staged discard    drop everything pending"))
def staged_discard() -> None:
    """Drop everything pending without typing it."""
    info = _staged_call("discard")
    if info is None:
        raise typer.Exit(1)
    dropped = int(info.get("discarded_words") or 0)
    typer.echo(f"Discarded {dropped} word{'s' if dropped != 1 else ''}.")


@staged_app.command("undo", epilog=_examples("yazses staged undo    remove the last burst you staged"))
def staged_undo() -> None:
    """Remove the most recent staged burst (the same as saying "scratch that")."""
    info = _staged_call("undo")
    if info is None:
        raise typer.Exit(1)
    if not info.get("ok"):
        typer.echo("Nothing staged to remove.")
        raise typer.Exit(1)
    typer.echo((info.get("pending") or {}).get("summary") or "Removed.")


#: How long `yazses send-to` waits for the daemon to finish the hand-off (seconds).
_SEND_TO_WAIT_S = 12.0


def _send_to_call(client: str) -> dict | None:
    """Ask the daemon to hand its staged buffer or last burst to *client* (ADR-031)."""
    platform = get_platform()
    if not platform.lifecycle.is_running():
        typer.echo(
            "YazSes is not running, so there is no staged buffer or last burst to send. "
            "Start it with `yazses start`, or give the text after the app name."
        )
        return None
    client_ipc = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        # The hand-off itself can outlast the client's default 2 s (the desktop app's
        # link scheme is resolved through xdg-open or a portal, which can take several
        # seconds), so wait longer than that for this one call.
        return client_ipc.call("send_to", wait_s=_SEND_TO_WAIT_S, target=client)
    except IpcTimeoutError:
        # Slow is not absent: the daemon may already have opened the app and
        # emptied the staged buffer, so "starting up, try again" would invite a
        # second hand-off of text that is already gone.
        typer.echo(
            f"YazSes is running but did not answer within {_SEND_TO_WAIT_S:g} s. The app "
            "may still have opened — check before running this again."
        )
        return None
    except IpcUntrustedError:
        raise
    except IpcUnreachableError:
        typer.echo("YazSes is starting up — try again in a moment.")
        return None
    except IpcCallError:
        # A daemon started before this version has no `send_to` method.
        typer.echo("The running daemon is older than this command — run `yazses restart`.")
        return None


@app.command(
    "send-to",
    rich_help_panel=_DICTATION,
    epilog=_examples(
        "yazses send-to claude    open Claude with the staged buffer (or last burst) filled in",
        "yazses send-to claude-code    the same, as a new Claude Code session",
        'yazses send-to codex "explain the failing test"    open Codex with this prompt filled in',
    ),
)
def send_to(
    client: str = typer.Argument(..., help="Which app: claude, claude-code or codex."),
    text: Optional[str] = typer.Argument(
        None,
        help="The prompt. Leave it out to send the staged buffer, or the last dictation "
        "burst when staged mode is off.",
    ),
) -> None:
    """Open a desktop AI app with your text filled in — never sent; you press Enter.

    Hands the text to the Claude desktop app (`claude`, `claude-code`) or the Codex app
    (`codex`) through its own link scheme, so a new conversation opens with the prompt
    box already filled. YazSes does not send it, and there is no web fallback: if the app
    is not installed, nothing opens. Text over the app's limit (about 14,000 characters)
    is refused, never cut. Saying "send to Claude", "send to Claude Code" or "send to
    Codex" does the same while dictating.

    Off by default: `yazses features enable sendto` turns it on (it sets `enabled = true`
    under [sendto] in config.toml). Not yet tried against the real desktop apps.
    """
    from yazses.config import load_config
    from yazses.sendto.handoff import DISABLED_MESSAGE, hand_off
    from yazses.sendto.targets import resolve_target, target_names

    if resolve_target(client) is None:
        typer.echo(
            f"Unknown app {client!r} — choose one of: {', '.join(target_names())}.", err=True
        )
        raise typer.Exit(2)
    cfg = load_config(get_platform().paths.config_file)
    if not cfg.sendto.enabled:
        typer.echo(DISABLED_MESSAGE, err=True)
        raise typer.Exit(1)
    info: dict | None
    if text is not None:
        # Explicit text is handed off here, in this process: it never travels to the
        # daemon, and it is never echoed back — only its length is.
        info = hand_off(client, text).as_dict()
    else:
        info = _send_to_call(client)
    if info is None:
        raise typer.Exit(1)
    typer.echo(str(info.get("message") or ("Handed off." if info.get("ok") else "Not handed off.")))
    if not info.get("ok"):
        raise typer.Exit(1)


cliphistory_app = typer.Typer(
    name="cliphistory",
    help="A persistent clipboard history you can recall by voice-style reference — offline.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(cliphistory_app, rich_help_panel=_DICTATION)


def _cliphistory_path():
    from yazses.cliphistory.store import cliphistory_path

    return cliphistory_path(get_platform().paths.config_file.parent)


@cliphistory_app.command(
    "add",
    epilog=_examples(
        'yazses cliphistory add "https://example.com"   remember a copied string',
        "cat snippet.txt | yazses cliphistory add          remember piped text",
    ),
)
def cliphistory_add(
    text: Optional[str] = typer.Argument(None, help="Text to remember (omit to read stdin)."),
) -> None:
    """Add an entry to your clipboard history (newest first, de-duplicated, capped)."""
    import sys as _sys

    from yazses.cliphistory.store import add_item

    src = text if text is not None else _sys.stdin.read()
    src = src.strip("\n")
    if not src:
        typer.echo("Nothing to add (empty input).", err=True)
        raise typer.Exit(1)
    items = add_item(_cliphistory_path(), src)
    typer.echo(f"Saved. History now has {len(items)} entr(y/ies).")


@cliphistory_app.command("list", epilog=_examples("yazses cliphistory list    show history, newest first"))
def cliphistory_list() -> None:
    """Show your clipboard history, newest first."""
    from yazses.cliphistory.store import load_items

    items = load_items(_cliphistory_path())
    if not items:
        typer.echo("Clipboard history is empty. Add one with: yazses cliphistory add <text>")
        return
    # The ends are labelled because the numbering alone sets a trap. This list is
    # newest-first, so #1 is the most recent -- but `recall "the first thing I copied"`
    # deliberately means the OLDEST, which is the right reading of that sentence and is
    # tested as such. A bare "1. …" invites "the first one" and returns the other end.
    # Naming the ends costs two words and removes the ambiguity at the only place the
    # user meets it.
    last = len(items)
    for i, it in enumerate(items, start=1):
        if i == 1 and last > 1:
            typer.echo(f"  {i}. {it}   ← most recent")
        elif i == last and last > 1:
            typer.echo(f"  {i}. {it}   ← oldest")
        else:
            typer.echo(f"  {i}. {it}")


@cliphistory_app.command(
    "recall",
    epilog=_examples(
        'yazses cliphistory recall "the last url"     print the newest URL entry',
        'yazses cliphistory recall "the second one"    print entry #2 (list order)',
        'yazses cliphistory recall "the first thing I copied"   the OLDEST entry',
    ),
)
def cliphistory_recall(
    query: str = typer.Argument(..., help="Spoken-style reference, e.g. 'the last url', 'number 3'."),
) -> None:
    """Print the history entry a spoken reference points to — offline.

    Understands url/link, email, ordinals, and 'number N'; defaults to the most
    recent entry. Exits non-zero if nothing matches.

    Which end is which, because the two natural readings point opposite ways:
    'last', 'latest', 'most recent' mean the NEWEST entry (#1 in `list`), while
    'first' and 'oldest' mean the OLDEST -- 'the first thing I copied' is the right
    reading of that sentence. Numbered ordinals ('second', 'third', 'number 3')
    follow the `list` numbering, which is newest-first, unless 'oldest' follows:
    'second oldest' counts from the oldest end.
    """
    from yazses.cliphistory.history import resolve_reference
    from yazses.cliphistory.store import load_items

    hit = resolve_reference(query, load_items(_cliphistory_path()))
    if hit is None:
        typer.echo("No matching clipboard entry.", err=True)
        raise typer.Exit(1)
    typer.echo(hit)


outline_app = typer.Typer(
    name="outline",
    help="Build a nested outline incrementally and render it to Markdown/OPML — offline.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(outline_app, rich_help_panel=_DICTATION)


def _outline_path():
    from yazses.outline.store import outline_path

    return outline_path(get_platform().paths.config_file.parent)


def _outline_apply_and_render(op: str, text: str = "") -> None:
    from yazses.outline.store import load_outline, save_outline
    from yazses.outline.tree import apply_outline_op, render

    state = apply_outline_op(load_outline(_outline_path()), op, text)
    # No op removes items, so an empty result means nothing was loaded: saving it
    # would replace an unreadable outline with an empty one.
    if state["items"]:
        save_outline(_outline_path(), state)
    rendered = render(state, "markdown")
    typer.echo(rendered if rendered else "(empty outline)")


@outline_app.command(
    "add",
    epilog=_examples(
        'yazses outline add "Chapter 1"    add an item at the current level',
        'yazses outline add "Intro" && yazses outline indent   nest the last item',
    ),
)
def outline_add(
    text: str = typer.Argument(..., help="The outline item text."),
) -> None:
    """Add an item after the cursor (same level) and show the outline."""
    _outline_apply_and_render("add", text)


@outline_app.command("indent", epilog=_examples("yazses outline indent    nest the last item one level deeper"))
def outline_indent() -> None:
    """Indent the current item one level deeper (max one deeper than the item above)."""
    _outline_apply_and_render("indent")


@outline_app.command("promote", epilog=_examples("yazses outline promote    move the last item one level shallower"))
def outline_promote() -> None:
    """Promote the current item one level shallower (floor 0)."""
    _outline_apply_and_render("promote")


@outline_app.command(
    "render",
    epilog=_examples(
        "yazses outline render               Markdown bullets",
        "yazses outline render --format opml  OPML for an outliner",
    ),
)
def outline_render(
    fmt: str = typer.Option("markdown", "--format", "-f", help="markdown | opml."),
) -> None:
    """Render the current outline to Markdown or OPML."""
    from yazses.outline.store import load_outline
    from yazses.outline.tree import render

    fmt = fmt.strip().lower()
    if fmt not in ("markdown", "md", "opml"):
        typer.echo(f"Unknown --format {fmt!r}; expected markdown or opml.", err=True)
        raise typer.Exit(2)
    out = render(load_outline(_outline_path()), fmt)
    typer.echo(out if out else "(empty outline)")


@outline_app.command("clear", epilog=_examples("yazses outline clear    start a fresh outline"))
def outline_clear() -> None:
    """Discard the current outline and start fresh."""
    from yazses.outline.store import save_outline
    from yazses.outline.tree import new_outline

    save_outline(_outline_path(), new_outline())
    typer.echo("Outline cleared.")


srs_app = typer.Typer(
    name="srs",
    help="Capture facts as spaced-repetition flashcards and schedule reviews (SM-2) — offline.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(srs_app, rich_help_panel=_DICTATION)


def _srs_path():
    from yazses.srscap.store import srscap_path

    return srscap_path(get_platform().paths.config_file.parent)


@srs_app.command(
    "capture",
    epilog=_examples(
        'yazses srs capture "remember that the capital of France is Paris"',
        "cat fact.txt | yazses srs capture    capture a fact from piped text",
    ),
)
def srs_capture(
    text: Optional[str] = typer.Argument(None, help="An utterance containing a fact (omit for stdin)."),
) -> None:
    """Capture a 'remember that X is Y' fact as a cloze flashcard — offline.

    Use it when: something worth remembering comes up mid-dictation and you want it as a
    review card without breaking flow. Exits non-zero if no fact is detected.
    """
    import sys as _sys

    from yazses.srscap.cards import detect_fact, to_cloze
    from yazses.srscap.store import add_card

    src = text if text is not None else _sys.stdin.read()
    fact = detect_fact(src)
    if fact is None:
        typer.echo(
            "No fact detected. Phrase it like 'remember that <X> is <Y>'.", err=True,
        )
        raise typer.Exit(1)
    card = to_cloze(fact)
    deck = add_card(_srs_path(), card)
    typer.echo(f"Captured card #{len(deck)}: {card.cloze}")


@srs_app.command("list", epilog=_examples("yazses srs list    show the deck + each card's interval"))
def srs_list() -> None:
    """Show your flashcard deck and each card's next-review interval (days)."""
    from yazses.srscap.store import load_cards

    cards = load_cards(_srs_path())
    if not cards:
        typer.echo("Deck is empty. Capture one with: yazses srs capture \"remember that ...\"")
        return
    for i, c in enumerate(cards, start=1):
        typer.echo(f"  {i}. {c.get('front')}  →  {c.get('back')}   "
                   f"[reps {c.get('reps', 0)}, interval {c.get('interval', 0)}d]")


@srs_app.command(
    "review",
    epilog=_examples(
        "yazses srs review 1 --grade 5    graded it easy → longer interval",
        "yazses srs review 1 --grade 2    lapsed (grade < 3) → back to 1 day",
    ),
)
def srs_review(
    card: int = typer.Argument(..., help="Card number (see `yazses srs list`)."),
    grade: int = typer.Option(..., "--grade", "-g", min=0, max=5, help="Recall quality 0–5 (<3 lapses)."),
) -> None:
    """Grade a card's recall (SM-2) and update its schedule."""
    from yazses.srscap.store import review_card

    try:
        updated = review_card(_srs_path(), card - 1, grade)
    except IndexError as exc:
        typer.echo(f"Could not review: {exc}", err=True)
        raise typer.Exit(1)
    typer.echo(f"Card #{card} scheduled: review again in {updated['interval']} day(s) "
               f"(reps {updated['reps']}, ease {updated['ease']}).")



@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses verify               speak for 3s and prove the whole pipeline works",
        "yazses verify --seconds 5   record for longer",
        "yazses verify --type        also type the result into the focused window",
    ),
)
def verify(
    seconds: float = typer.Option(3.0, "--seconds", "-s", help="How long to record."),
    do_type: bool = typer.Option(
        False, "--type",
        help="Also type the transcript — into a small window YazSes opens, and check it "
        "arrived (into the focused window when no such window can open).",
    ),
) -> None:
    """Record, transcribe, and prove dictation works end to end on this machine.

    `yazses doctor` checks prerequisites — a mic exists, xdotool is installed. All of those
    can pass while dictation still produces nothing. This runs the real chain and names the
    link that breaks.
    """
    from yazses.config import load_config
    from yazses.system import miclevel
    from yazses.system.verify import verify as run_verify

    _require_positive(seconds, "--seconds")
    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    threshold = cfg.accessibility.vad_threshold

    typer.echo(f"Speak normally for {seconds:.0f} seconds — starting now…")

    def _record():
        return miclevel.record(seconds, cfg.audio.sample_rate, device=cfg.audio.device or None)

    def _level(audio) -> float:
        return float(miclevel.analyze(audio, cfg.audio.sample_rate).mean_abs)

    def _transcribe(audio) -> str:
        # Through the factory, not straight to `FasterWhisperEngine`. This command's
        # whole claim is that it runs *the chain the daemon runs*, and the daemon builds
        # its engine here (`core/daemon.py`: `build_engine(cfg.stt)`). Constructing the
        # concrete class instead silently dropped two settings: `[stt] engine`, so a
        # Parakeet user was certified on faster-whisper, and `[stt] language`, which
        # only reaches the decoder through the constructor and defaults to `"en"` — so
        # a Persian install was verified in English and told "the model returned
        # nothing… try a larger one", which is the wrong knob.
        from yazses.stt.factory import build_engine

        return build_engine(cfg.stt).transcribe(audio)

    def _holds_no_speech(audio) -> bool | None:
        """Whether the recording holds no speech at all. Never raises; None = unknown.

        The detector ships inside faster-whisper (a bundled 1.2 MB ONNX asset), so this
        downloads nothing and sends nothing. An import or runtime failure must not break
        a diagnostic command — it means the question cannot be answered, which `verify`
        already handles by leaving its behaviour exactly as it was.
        """
        try:
            from yazses.recimport.audio_io import holds_no_speech

            return holds_no_speech(audio, cfg.audio.sample_rate)
        except Exception:  # noqa: BLE001 — a diagnostic must not fail while diagnosing
            return None

    # The same bridge the daemon applies. Without it `--type` proved a backend the
    # daemon does not use -- and this command's whole claim is that it runs the
    # daemon's chain.
    from yazses.inject.auto import apply_injection_config

    apply_injection_config(cfg.injection)
    injector_obj = platform.injector_factory() if do_type else None
    deliver = _delivery_check(injector_obj) if injector_obj is not None else None
    if injector_obj is not None and deliver is None:
        from yazses.system.typing_probe import probe_available

        typer.echo(
            f"  note: no probe window can open here ({probe_available()}), so the text "
            "goes to the focused window and its arrival is NOT checked."
        )
    result = run_verify(
        record=_record, level_of=_level, threshold=threshold,
        transcribe=_transcribe,
        inject=injector_obj.inject if injector_obj is not None and deliver is None else None,
        holds_no_speech=_holds_no_speech, deliver=deliver,
    )

    for step in result.steps:
        typer.echo(f"  [{'OK' if step.ok else 'FAIL'}] {step.name}: {step.detail}")
    typer.echo("")
    if result.ok:
        # The verdict used to be unconditional, and it is the line people read. verify
        # proves the chain RAN; only the user can say the words are the ones they spoke.
        # Recording silence in a quiet room still clears the gate on room noise and gets
        # a confident invented word back, so an unqualified tick certified a mic that
        # was never hearing anyone.
        heard = next((s for s in result.steps if s.name == "Transcription"), None)
        proven = any(s.name == "Delivery" for s in result.steps)
        typer.echo("✓ The whole chain ran: captured, heard, cleaned"
                   + (", typed and received." if proven else ", typed." if do_type else "."))
        if heard is not None:
            typer.echo(f"  It {heard.detail} — if that is not what you said, the mic is "
                       "the problem, not the pipeline:")
            typer.echo("      yazses mic-level --set   ·   yazses audio status")
        _maybe_point_at_project(platform.paths.data_dir, succeeded=True)
        return
    failure = result.failure
    name = failure.name if failure is not None else "Something"
    typer.echo(f"✗ {name} is what's broken — fix that first.", err=True)
    raise typer.Exit(1)


def _delivery_check(injector: object):
    """A ``deliver(text) -> Delivery`` that PROVES typed text arrives, or ``None``.

    ``None`` means no probe window can open on this machine (no desktop extra, no display),
    and the caller must say so rather than imply the arrival was checked. When the backend
    is ydotool, a ``not_delivered`` verdict triggers one restart of its user service and a
    second try (``typing_canary.prove_with_heal``).
    """
    from yazses.inject.auto import describe_injector, restart_ydotoold_service
    from yazses.system import typing_canary, typing_probe

    if typing_probe.probe_available() is not None:
        return None
    heal = restart_ydotoold_service if "ydotool" in describe_injector(injector).lower() else None
    type_text = injector.inject  # type: ignore[attr-defined]

    def deliver(text: str) -> typing_canary.Delivery:
        return typing_canary.prove_with_heal(
            lambda: typing_canary.prove_delivery(
                text, open_probe=typing_probe.open_probe, type_text=type_text
            ),
            heal,
        )

    return deliver


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses report                 write a diagnostic file you can attach to an issue",
        "yazses report --print         show it instead of writing it",
        "yazses report -o /tmp/r.json  choose where it goes",
    ),
)
def report(
    out: Optional[str] = typer.Option(None, "--output", "-o", help="Where to write it."),
    show: bool = typer.Option(False, "--print", help="Print it instead of writing a file."),
    log_lines: int = typer.Option(200, "--log-lines", help="How much log tail to include."),
) -> None:
    """Collect a diagnostic report locally — nothing is uploaded.

    Includes versions, the daemon's state, your settings with paths, identifiers and
    anything you typed yourself removed, and the tail of the metadata-only log. Your
    dictated text and the learning corpus are never included. Read it, then attach it to
    an issue yourself if you want to.
    """
    from yazses.system import report as report_mod

    platform = get_platform()
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        status = client.call("status", consume_notifications=False)
    except Exception:  # noqa: BLE001 — a dead daemon is exactly when this is needed
        status = None

    data = report_mod.collect(
        config_file=platform.paths.config_file,
        log_file=platform.paths.log_dir / "daemon.log",
        data_dir=platform.paths.data_dir,
        status=status,
        log_lines=log_lines,
    )
    if show:
        import json

        typer.echo(json.dumps(data, indent=2, sort_keys=True, default=str))
        return

    target = Path(out) if out else platform.paths.data_dir / "yazses-report.json"
    if why := _output_refusal(target, platform.paths):
        typer.echo(f"{why} Choose another path with -o.", err=True)
        raise typer.Exit(1)
    try:
        bundle = report_mod.write(data, target)
    except OSError as exc:
        typer.echo(
            f"Could not write {target}: {exc.strerror or exc}\n"
            "  Choose another file with -o, or use --print.",
            err=True,
        )
        raise typer.Exit(1) from None
    typer.echo(f"Wrote {bundle.path}")
    typer.echo(f"  {bundle.summary}")
    typer.echo("\nNothing was sent anywhere. Read it, then attach it to an issue if you like:")
    typer.echo("  https://github.com/MSKazemi/yazses/issues/new")


autostart_app = typer.Typer(
    name="autostart",
    help="Start YazSes automatically at login, so it survives a reboot.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(autostart_app, rich_help_panel=_SETUP)


@autostart_app.command(
    "enable",
    epilog=_examples("yazses autostart enable    start YazSes automatically at login"),
)
def autostart_enable() -> None:
    """Install and enable the login service, so YazSes is running when you sit down.

    Works for every install method — pipx, uv tool, pip, apt. The service is written to
    point at this exact install, and rewritten if an upgrade moves it.
    """
    platform = get_platform()
    try:
        platform.lifecycle.install_autostart()
    except Exception as exc:  # noqa: BLE001 — report, don't traceback at the user
        typer.echo(f"Could not enable autostart: {exc}", err=True)
        raise typer.Exit(1) from exc
    from yazses.system.autostart_choice import clear_opt_out

    clear_opt_out(platform.paths.data_dir)
    typer.echo("YazSes will now start automatically at login.")
    typer.echo("Verify any time with:  yazses doctor")


@autostart_app.command(
    "disable",
    epilog=_examples("yazses autostart disable   stop launching YazSes at login"),
)
def autostart_disable() -> None:
    """Stop starting YazSes at login.

    Where systemd runs the daemon (Linux), this also stops it; elsewhere it keeps
    running until you stop it.

    The choice is remembered, so a later `yazses start` does not turn it back on.
    """
    platform = get_platform()
    if _systemd_managed():
        # `systemctl --user disable --now` also stops the running daemon.
        _refuse_while_finalizing(
            platform, "Disabling autostart", False, escape="run `yazses stop --force` first"
        )
    try:
        platform.lifecycle.uninstall_autostart()
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Could not disable autostart: {exc}", err=True)
        raise typer.Exit(1) from exc
    from yazses.system.autostart_choice import record_opt_out

    try:
        record_opt_out(platform.paths.data_dir)
    except OSError as exc:
        # Off for now, but not remembered: say so, or the next start looks like a bug.
        typer.echo("YazSes will no longer start at login.")
        typer.echo(
            f"  (note: could not remember this choice: {exc}\n"
            "   the next `yazses start` will turn it back on; use `yazses start --no-autostart`.)"
        )
        return
    typer.echo("YazSes will no longer start at login.")


@autostart_app.command(
    "status",
    epilog=_examples("yazses autostart status    will YazSes come back after a reboot?"),
)
def autostart_status() -> None:
    """Say whether YazSes will be running after the next reboot."""
    platform = get_platform()
    try:
        installed = platform.lifecycle.is_autostart_installed()
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"Could not determine autostart state: {exc}", err=True)
        raise typer.Exit(1) from exc
    if installed:
        typer.echo("Enabled — YazSes starts automatically at login.")
        return
    from yazses.system.autostart_choice import opted_out

    if opted_out(platform.paths.data_dir):
        typer.echo("Off — you turned it off with `yazses autostart disable`.")
    else:
        typer.echo("Not enabled — YazSes will NOT come back after a reboot.")
    typer.echo("Enable it with:  yazses autostart enable")
    raise typer.Exit(1)  # unchanged either way: scripts ask "will it come back?"


audio_app = typer.Typer(
    name="audio",
    help="See and pin the input microphone (fixes a mic that silently switches).",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(audio_app, rich_help_panel=_SETUP)


@audio_app.command(
    "devices",
    epilog=_examples("yazses audio devices    list microphones (● = OS default, ★ = pinned)"),
)
def audio_devices() -> None:
    """List capture-capable audio input devices."""
    from yazses.audio.devices import list_input_devices
    from yazses.config import load_config

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    pinned = (cfg.audio.device or "").strip().lower()
    try:
        devices = list_input_devices()
    except Exception as exc:  # pragma: no cover - hardware/backend dependent
        typer.echo(f"Could not list audio devices: {exc}")
        raise typer.Exit(1) from exc
    if not devices:
        typer.echo("No input devices found. Is a microphone connected?")
        return
    typer.echo("Input devices:")
    for dev in devices:
        default_mark = "●" if dev.is_default else " "
        pin_mark = "★" if pinned and pinned in dev.name.lower() else " "
        typer.echo(f"  {default_mark}{pin_mark} [{dev.index}] {dev.name}")
    typer.echo("\n  ● = OS default   ★ = pinned in config")
    if pinned:
        typer.echo(f"  Pinned to: {cfg.audio.device!r}")
    else:
        typer.echo("  Not pinned — follows the OS default. Pin with `yazses audio use <name>`.")


@audio_app.command(
    "use",
    epilog=_examples(
        "yazses audio use 'AT Translated'    pin the built-in laptop mic (name substring)",
        "yazses audio use --clear            unpin; follow the OS default again",
        "yazses restart                      apply the change",
    ),
)
def audio_use(
    name: str = typer.Argument("", help="Microphone name (case-insensitive substring)."),
    clear: bool = typer.Option(False, "--clear", help="Unpin; follow the OS default."),
) -> None:
    """Pin the input microphone by name so a monitor/headset can't steal capture.

    The name is a case-insensitive substring, resolved fresh on every recording, so it
    survives a hotplug that renumbers devices. Run `yazses audio devices` to see names.
    """
    from yazses.audio.devices import is_routing_alias, list_input_devices, match_input_devices
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    _require_readable_config(platform.paths.config_file)
    if clear:
        set_config_key(platform.paths.config_file, "audio", "device", "")
        typer.echo("Unpinned — capture will follow the OS default input device.")
        typer.echo("Apply it:  yazses restart")
        return
    if not name.strip():
        typer.echo("Give a microphone name (or --clear). See `yazses audio devices`.")
        raise typer.Exit(2)
    try:
        matches = match_input_devices(name, list_input_devices())
    except Exception:  # pragma: no cover - hardware/backend dependent
        matches = []

    # More than one device answers to this name, and the pin would resolve to whichever
    # PortAudio enumerates first. That order is not stable across a hotplug or a reboot --
    # it is the exact thing pinning exists to defeat -- so the pin would look like a
    # guarantee and not be one. Refuse while the user is still at the prompt: their intent
    # is genuinely underdetermined, and this machine's own capture list makes it easy to
    # hit (three entries share the prefix `sof-hda-dsp: -`).
    if len(matches) > 1:
        typer.echo(f"{name!r} matches {len(matches)} input devices:")
        for dev in matches:
            typer.echo(f"    {dev.name}")
        typer.echo("")
        typer.echo("Pinning it would select whichever the sound system happens to list")
        typer.echo("first, which can change on a reboot. Name one of them exactly:")
        typer.echo(f'    yazses audio use "{matches[0].name}"')
        raise typer.Exit(2)

    if not matches:
        typer.echo(
            f"No input device matches {name!r}. Run `yazses audio devices` to see names."
        )
        typer.echo("Pinning it anyway — it will apply if that device appears later.")

    set_config_key(platform.paths.config_file, "audio", "device", name)
    # Echo the device, not the string that was typed. A substring pin is meant to be
    # loose, and the only confirmation that it caught the intended microphone is naming
    # the one it resolved to.
    if matches:
        typer.echo(f"Pinned input microphone to {name!r} → {matches[0].name}")
    else:
        typer.echo(f"Pinned input microphone to {name!r}.")

    # Pinning a route pins nothing. `default`/`pipewire`/`sysdefault` forward to whatever
    # the sound server currently points at, so the device behind the name can change with
    # the name unchanged -- the failure this command exists to prevent. `audio status`
    # already refuses to *advise* an alias; accepting one here without a word left the two
    # halves of the same guarantee disagreeing.
    if matches and is_routing_alias(matches[0].name):
        typer.echo(
            f"⚠ {matches[0].name!r} is a route, not a microphone — the device behind it can\n"
            "  change without this name changing, so this pin cannot hold capture in place.\n"
            "  Pin a hardware name from `yazses audio devices` to be sure."
        )
    typer.echo("Apply it:  yazses restart")


@audio_app.command(
    "status",
    epilog=_examples("yazses audio status    show pinned vs default mic + live capture health"),
)
def audio_status() -> None:
    """Show the pinned mic, the OS default, and (if running) live capture health."""
    from yazses.audio.devices import (
        current_default_input_name,
        default_source_behind_alias,
        is_routing_alias,
    )
    from yazses.config import load_config

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    pinned = (cfg.audio.device or "").strip()
    typer.echo(f"Pinned mic:    {pinned or '(none — follows OS default)'}")
    try:
        default_name = current_default_input_name()
        typer.echo(f"OS default:    {default_name or '(unknown)'}")
        # `default`/`pipewire` name a route, not a microphone. The device-change
        # watcher spots a switch by comparing this name over time, so against an
        # alias it compares "default" with "default" for ever and never fires --
        # the mic behind it can change with nothing on screen changing. Worth
        # saying here, because this is the page someone opens when dictation
        # stopped working and they are trying to find out what it is listening to.
        if not pinned and is_routing_alias(default_name):
            # Naming the alias is not enough on the screen someone opens when
            # dictation stopped: they need to know *which* microphone it currently
            # points at. Best-effort via wpctl, absent without complaint.
            behind = default_source_behind_alias()
            behind_name = None
            if behind:
                behind_name, vol = behind
                level = "" if vol is None else f"  (volume {vol * 100:.0f}%)"
                typer.echo(f"               → {behind_name}{level}")
            typer.echo(
                "               ⚠ that is a routing alias, not a microphone — the "
                "device behind it\n"
                "                 can change without this name changing."
            )
            # The advice used to be a fixed "yazses audio use <name>", printed directly
            # under the resolved device name -- which reads as "type that name", and on a
            # PipeWire desktop that name is not in the capture list at all. `audio use`
            # warns and pins it anyway (for hotplug), so the pin never resolves and
            # capture quietly follows the alias again. Derived from the name now.
            from yazses.audio.devices import alias_pin_advice, list_input_devices

            try:
                advice = alias_pin_advice(behind_name, list_input_devices())
            except Exception:  # pragma: no cover - hardware/backend dependent
                advice = "Pin one of the names from `yazses audio devices`."
            typer.echo(f"                 {advice}")
    except Exception:  # pragma: no cover - hardware/backend dependent
        typer.echo("OS default:    (unavailable)")
    if not platform.lifecycle.is_running():
        typer.echo("Daemon:        not running")
        return
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        info = client.call("status", consume_notifications=False)
    except IpcUntrustedError:
        raise
    except IpcUnreachableError:
        typer.echo("Daemon:        starting up")
        return
    typer.echo(f"Live capture:  {info.get('input_device') or '(default)'}")
    typer.echo(f"Last-good mic: {info.get('last_good_device') or '(none yet)'}")
    streak = info.get("silent_streak") or 0
    if streak:
        from yazses.audio.device_monitor import silent_streak_advice

        # The count is already the line's subject, so only the remedies are borrowed
        # -- the headline would repeat it.
        _headline, remedies = silent_streak_advice(streak)
        typer.echo(f"⚠ silent clips in a row: {streak}")
        for line in remedies:
            typer.echo(f"               {line}")


hotkey_app = typer.Typer(
    name="hotkey",
    help="Change the key you hold to talk.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(hotkey_app, rich_help_panel=_SETUP)


@hotkey_app.command(
    "show",
    epilog=_examples("yazses hotkey show    print the hold-to-talk key, the command key, and the choices"),
)
def hotkey_show() -> None:
    """Show the current hold-to-talk key (and command key, if set)."""
    from yazses.config import load_config

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    typer.echo(f"Hold-to-talk key:  {_resolved_hotkey(platform, cfg)}  (dictation)")
    cmd = (cfg.hotkey.command_key or "").strip()
    if cmd:
        typer.echo(f"Command key:       {cmd}  (force command mode)")
    else:
        typer.echo("Command key:       (none) — commands auto-detected on the dictation key")
    # This command's whole job is to answer "which key do I hold?", and until now it
    # answered from the file while the daemon answered from memory. On a machine mid-drift
    # it printed the two keys with their labels swapped -- naming the key that actually
    # dictates as the command key -- which is worse than saying nothing.
    drift = _hotkey_drift_note(platform, cfg)
    if drift:
        typer.secho(f"\n⚠ {drift}", fg=typer.colors.YELLOW)
    typer.echo(f"Choices: {', '.join(SETTABLE_HOTKEYS)}")


@hotkey_app.command(
    "set",
    epilog=_examples(
        "yazses hotkey set right_ctrl    hold Right-Ctrl to dictate",
        "yazses restart                  apply the new key",
    ),
)
def hotkey_set(
    key: str = typer.Argument(..., help="The key to hold to talk (e.g. right_ctrl)."),
) -> None:
    """Set the key you hold to dictate, then `yazses restart` to apply.

    Pick a dedicated modifier (right_alt/right_ctrl/right_shift) so it doesn't
    collide with normal typing the way `space` can.
    """
    # SETTABLE, not SUPPORTED: `auto` is a real choice — it is the shipped default
    # and means "the usual key for this OS". Offering only bindable keys made
    # picking one a door that closed behind you, with no way back to the default
    # short of editing TOML.
    if key not in SETTABLE_HOTKEYS:
        typer.echo(
            f"Unknown key {key!r}. Choose one of: {', '.join(SETTABLE_HOTKEYS)}", err=True
        )
        raise typer.Exit(1)
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    _require_readable_config(platform.paths.config_file)
    from yazses.config import load_config

    # The daemon switches the command key off when both name one key, so accepting this
    # would silently lose command mode. `hotkey command` refuses the same clash.
    command = (load_config(platform.paths.config_file).hotkey.command_key or "").strip()
    dictation = platform.default_hotkey if key == "auto" else key
    if command and canonical(command) == canonical(dictation):
        typer.echo(
            f"{dictation!r} is your command key, so it cannot also be the dictation key. "
            "Remove it first with `yazses hotkey command off`, or pick another key.",
            err=True,
        )
        raise typer.Exit(1)
    set_config_key(platform.paths.config_file, "hotkey", "key", key)
    typer.echo(f"Hold-to-talk key set to {key!r}. Apply it:  yazses restart")


@hotkey_app.command(
    "command",
    epilog=_examples(
        "yazses hotkey command right_ctrl    dictate on right_alt, commands on right_ctrl",
        "yazses hotkey command off           remove the command key",
        "yazses restart                      apply the change",
    ),
)
def hotkey_command(
    key: str = typer.Argument(
        ...,
        help="A second key to hold for command mode, or 'off' to disable.",
    ),
) -> None:
    """Set a dedicated *command* key, then `yazses restart` to apply.

    Hold this key (instead of the dictation key) to issue commands only: whatever
    you say is parsed as a command and never typed as text — an unrecognised
    phrase is ignored. Use a different key from your dictation key. `off` removes it.

    Example:  yazses hotkey command right_ctrl   (dictate on right_alt, command on right_ctrl)
    """
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    _require_readable_config(platform.paths.config_file)
    if key.lower() in {"off", "none", "clear", "disable"}:
        set_config_key(platform.paths.config_file, "hotkey", "command_key", "")
        typer.echo("Command key removed (commands auto-detected on the dictation key).")
        typer.echo("Apply it:  yazses restart")
        return
    # SUPPORTED, not SETTABLE: `auto` means "the platform's default dictation
    # key", which is meaningless for a *command* key and would silently alias
    # onto the dictation key on most machines.
    if key not in SUPPORTED_HOTKEYS:
        typer.echo(
            f"Unknown key {key!r}. Choose one of: {', '.join(SUPPORTED_HOTKEYS)}, or 'off'.",
            err=True,
        )
        raise typer.Exit(1)
    # `_resolved_hotkey` rather than the raw config value: the default is the
    # sentinel "auto", which never equals a real key name, so the clash below was
    # invisible on exactly the config every new install starts with.
    #
    # Compared through `canonical()` because right_option and right_alt are one
    # physical key under two names — a string comparison waves that clash through
    # and command mode then swallows every dictation burst.
    dictation = _resolved_hotkey(platform)
    if canonical(key) == canonical(dictation):
        typer.echo(
            f"Command key must differ from your dictation key ({dictation!r}). "
            f"Change one with `yazses hotkey set <key>`.",
            err=True,
        )
        raise typer.Exit(1)
    set_config_key(platform.paths.config_file, "hotkey", "command_key", key)
    typer.echo(
        f"Command key set to {key!r}. Hold {dictation} to dictate, {key} for commands."
    )
    typer.echo("Apply it:  yazses restart")


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples("yazses stop    stop the running daemon (dictation off until you start again)"),
)
def stop(
    force: bool = typer.Option(
        False, "--force", help="Stop even while a meeting is still being written up."
    ),
) -> None:
    """Stop YazSes: the daemon, and the tray icon with it.

    Dictation stays off until you `yazses start` again. To pick up a config or
    version change instead, use `yazses restart` (stop + start in one step).
    """
    platform = get_platform()
    _refuse_while_finalizing(platform, "Stopping", force)
    pid = platform.lifecycle.read_pid()
    if pid is None or not platform.lifecycle.is_running():
        typer.echo("YazSes is not running — nothing to stop.")
        raise typer.Exit(1)
    # Before the daemon goes: a running tray restarts a daemon that disappears, and
    # this note is how it tells a stop from a crash (system/stop_request.py).
    from yazses.system.stop_request import request_stop

    try:
        request_stop(platform.paths.data_dir)
        noted = True
    except Exception:  # noqa: BLE001 — a missing note must never stop the stop
        noted = False
    meeting_active = _daemon_status_flag(platform, "meeting_active")
    try:
        platform.lifecycle.stop_daemon(pid)
    except ProcessLookupError:
        pass  # it exited on its own before the signal
    except OSError as exc:
        _clear_stop_request(platform)  # still running: a later crash is not this stop
        typer.echo(f"YazSes was not stopped: {exc}", err=True)
        raise typer.Exit(1) from None
    # The signal only asks: on Linux and macOS the daemon may still be typing the last
    # dictation. Say "stopped" once the process is gone, and not before.
    if _wait_for_daemon_exit(pid):
        typer.echo("YazSes stopped. Start it again with `yazses start`.")
    else:
        typer.echo(
            f"YazSes is still stopping (process {pid} has not exited); it may still be "
            "finishing the last dictation. Run `yazses start` once it has exited."
        )
    if meeting_active:
        _warn_meeting_ended()
    if not noted:
        typer.echo("  (note: a running tray icon may restart it; quit the tray to stop fully.)")


@app.command(
    rich_help_panel=_DAEMON,
    epilog=_examples(
        "yazses status         show state, model, hotkey, and uptime",
        "yazses status --json  dump status as JSON for scripts and status bars",
    ),
)
def status(
    json_output: bool = typer.Option(
        False, "--json", help="Output status as JSON for scripts and status bars."
    ),
) -> None:
    """Show daemon status. Queries the daemon over IPC when reachable."""
    import json as _json

    from yazses.handsfree.observability import render_status_lines as render_handsfree_lines
    from yazses.stt.latency import render_status_lines

    platform = get_platform()
    if not platform.lifecycle.is_running():
        if json_output:
            typer.echo(_json.dumps({"running": False, "state": "stopped", "pid": None, "ready": False}))
            return
        typer.echo("YazSes is not running. Start it with `yazses start`.")
        typer.echo("New here? Run `yazses quickstart` for the 3-step setup.")
        return

    pid = platform.lifecycle.read_pid()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        info = client.call("status", consume_notifications=False)
    except IpcUntrustedError:
        raise
    except IpcUnreachableError:
        if json_output:
            typer.echo(_json.dumps({"running": True, "state": "starting", "pid": pid, "ready": False}))
            return
        typer.echo(
            f"YazSes is running (PID {pid}) but still starting up — it's loading the "
            "speech model (first run can take 10–30s). Re-run `yazses status` shortly."
        )
        return

    if json_output:
        data = dict(info)
        data["running"] = True
        data["pid"] = pid
        if "ready" not in data:
            state = str(data.get("state", "")).lower()
            data["ready"] = state in ("idle", "recording", "injecting")
        typer.echo(_json.dumps(data))
        return

    typer.echo(f"YazSes is running (PID {pid}).")
    typer.echo(f"  state:    {info.get('state')}")
    typer.echo(f"  hotkey:   {info.get('hotkey')}")
    # The model and engine actually decoding, and a fallback if one happened (#644).
    from yazses.stt.factory import render_engine_status_lines

    for line in render_engine_status_lines(info):
        typer.echo(line)
    # The latency governor's extra models (ADR-029 step 2). Absent at the default keep-alive
    # of 0 (the daemon sends null) and on a daemon too old to send the key.
    from yazses.system.residency import describe_pool_residency

    pool_line = describe_pool_residency(info.get("latency_residency"))
    if pool_line is not None:
        typer.echo(f"  memory:   {pool_line}")
    typer.echo(f"  backend:  {info.get('injection_backend')}")
    # Whether dictation is leaving this machine. The daemon has published
    # `remote_connected` all along and nothing read it -- not `status`, not the tray -- so
    # after the first burst of a remote session no surface said so. `state` cannot stand
    # in: it is REMOTE_ACTIVE only until the next hold, which ends at IDLE.
    #
    # ADR-011 promises nothing leaves the machine and ADR-019 enumerates the two
    # exceptions; this is one of them, running. It is worth a line even though the user
    # started it themselves, because a session survives a reboot of their attention.
    if info.get("remote_connected"):
        typer.echo("  remote:   ON — dictation is being sent to the host you connected to")
    if info.get("input_device"):
        typer.echo(f"  mic:      {info.get('input_device')}")
    typer.echo(f"  uptime:   {_format_uptime(info.get('uptime_s'))}")
    # Decode latency, per model, over a bounded recent window (#296). Absent on a
    # daemon that has not decoded anything yet, and on an older daemon — a status
    # command that errors against a running daemon is worse than a missing line.
    for line in render_status_lines(info.get("decode_latency")):
        typer.echo(line)
    # How often dictation actually produced text. Absent until there is enough to
    # mean something, and absent on an older daemon that does not send the field.
    for outcome_line in describe_outcomes(info.get("outcomes")):
        typer.echo(outcome_line)
    # Hands-free health (#416) — camera perception, head tracking, the face switch, the
    # pointer backend and the one active/paused/faulted state. Absent on an install with
    # no camera capability enabled, and absent on a daemon too old to send the field:
    # a `status` that errors against a running daemon is worse than a missing line.
    # Names, states, ages and counts only; no sample value can reach here.
    for handsfree_line in render_handsfree_lines(info.get("handsfree")):
        typer.echo(handsfree_line)
    # Acoustic Context Profiles: the room as the last burst found it and the gate in force.
    # Absent while the feature is off, before the first burst, and on an older daemon.
    room = info.get("acoustic")
    if isinstance(room, dict) and room.get("scene"):
        line = f"  room:     {room['scene']}"
        if room.get("floor") is not None:
            line += f" (floor {room['floor']}, gate {room['gate']}"
            if room.get("gate") != room.get("base_gate"):
                line += f", raised from {room['base_gate']}"
            line += ")"
        typer.echo(line)
    # Vocal Morse (ADR-v2-105): absent while `[morsevox]` is off and on an older daemon.
    morse = info.get("morse")
    if isinstance(morse, dict):
        from yazses.morsevox.mode import describe_status

        typer.echo(f"  morse:    {describe_status(morse)}")
    if info.get("silent_streak"):
        typer.echo(
            f"  ⚠ mic:    {info['silent_streak']} silent clips in a row — "
            "run `yazses audio status`"
        )
    if info.get("last_error"):
        typer.echo(f"  last err: {info['last_error']}")


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples("yazses quickstart    the 3 steps to get dictating, tailored to your machine"),
)
def quickstart() -> None:
    """Get dictating in 3 steps — a friendly guide tailored to your machine.

    Looks at what's already set up (prerequisites, whether the daemon is running,
    the speech model, your hotkey) and prints exactly what to do next. Safe to run
    anytime — it changes nothing.
    """
    import shutil
    import sys as _sys

    platform = get_platform()
    hotkey = _resolved_hotkey(platform)
    running = platform.lifecycle.is_running()

    _show_intro_banner()
    typer.echo("Everything runs on your machine. No cloud, no account, nothing leaves your computer.\n")

    step = 1

    def _say_step(title: str, *body: str) -> None:
        nonlocal step
        typer.secho(f"  {step}. {title}", bold=True)
        for line in body:
            typer.echo(f"     {line}")
        typer.echo("")
        step += 1

    # Step 1 — prerequisites (Linux needs system packages + input-group).
    if _sys.platform == "linux":
        # Three outcomes, not two. `build_plan` is defensive here because this is the
        # first screen a new user meets and it must not traceback -- but "we could not
        # find out" is not the same fact as "everything is fine", and collapsing the
        # two printed a ✓ that had checked nothing. `None` keeps them apart, and the
        # unknown case borrows the wording the non-Linux branch already uses.
        needs_setup: bool | None = None
        confined = False
        try:
            from yazses.system import setup as _setup

            _plan = _setup.build_plan()
            confined = _plan.confined
            if confined:
                # A fourth outcome. Inside a strict snap the plan is empty by
                # design -- nothing there is ours to do -- so `is_noop` is True
                # while the machine may be entirely unusable. Its prerequisites
                # are the two interfaces, which the plan cannot express.
                needs_setup = _setup.snap_mic_pending() or _setup.snap_rawinput_pending()
            else:
                needs_setup = _setup.needs_provisioning(_plan)
        except Exception:
            needs_setup = None
        if needs_setup is None:
            _say_step("Check prerequisites", "Run:  yazses doctor")
        elif needs_setup and confined:
            _say_step(
                "Grant the snap its permissions",
                "Run:  yazses setup",
                "(prints the `snap connect` commands — a confined snap cannot grant itself access)",
            )
        elif needs_setup:
            _say_step(
                "Install the prerequisites",
                "Run:  yazses setup",
                "(installs audio + typing tools, adds you to the `input` group)",
                "Then log out and back in if it asks you to.",
            )
        else:
            _say_step("Prerequisites — already set up ✓", "Verify anytime with:  yazses doctor")
    else:
        _say_step("Check prerequisites", "Run:  yazses doctor")

    # Step 2 — start the daemon.
    #
    # The model state is checked here because this screen's own docstring promises it
    # ("prerequisites, whether the daemon is running, the speech model, your hotkey")
    # and, until this was added, three of those four were read and the model was not.
    # It printed "first run can take 10-30s" unconditionally -- which is the *load*
    # time for a checkpoint already on disk, and says nothing at all about the case
    # that goes wrong: a checkpoint that is not there yet.
    #
    # That case is #310, the first bug reported by a real user: a firewall blocked the
    # automatic fetch, so `yazses start` sat there with nothing to read. Naming the
    # download as its own step moves the failure to a command whose entire job is to
    # download, where it can be reported.
    if running:
        _say_step("Start YazSes — already running ✓", "Check it with:  yazses status")
    else:
        model = _configured_model(platform)
        if _model_is_downloaded(model):
            body = ["Run:  yazses start"]
            if model:
                body.append(f"The speech model ({model}) is already downloaded ✓")
            body.append("It loads the model, then waits for your hotkey.")
            _say_step("Start YazSes", *body)
        else:
            _say_step(
                "Get the speech model, then start YazSes",
                f"⚠ {model} is not downloaded yet — this is the one step that needs the network.",
                f"Run:  yazses model download {model}",
                "Then: yazses start",
                "(`yazses start` fetches it on its own too, but if the network blocks it",
                " that happens mid-start with nothing to read. Downloading it here reports why.)",
            )

    # Step 3 — actually dictate.
    #
    # The key printed here is the one that *works right now*, not the one in the file.
    # This is the first screen a new user reads, and its instruction is a single
    # imperative: hold this key. If the daemon is bound to a different key -- which is
    # what `yazses hotkey set` without a restart leaves behind -- then following the
    # instruction does nothing at all, and there is no error anywhere to explain why.
    live = _live_hotkey(platform)
    drift = _hotkey_drift_note(platform)
    press = live or hotkey
    body = [
        f"Hold  {press}  , speak, then release. Your words type into the focused window.",
    ]
    if drift:
        body.append(f"⚠ {drift}")
    body.append("Change the key with:  yazses hotkey set <key>")
    _say_step("Dictate", *body)

    typer.secho("Handy next steps", bold=True)
    typer.echo("  yazses test              type a test phrase (no speaking) to confirm typing works")
    typer.echo("  yazses mic-level --set   tune the mic to your voice if words get dropped")
    typer.echo("  yazses features          see everything YazSes can do, and turn things on/off")
    typer.echo("  yazses doctor            diagnose anything that isn't working")
    if not shutil.which("yazses"):  # pragma: no cover - defensive
        typer.echo("\n  (If `yazses` isn't found, restart your shell to refresh PATH.)")

    # Asked once, here, and nowhere else. A tool nobody has heard of is found by
    # word of mouth or not at all, and this is the only moment the user is looking
    # at the project rather than at their own work. It never repeats and never
    # blocks — `quickstart` is read-only and explicitly invoked.
    typer.secho("\nIf YazSes turns out to be useful", bold=True)
    typer.echo("  A star is how other people find it — there is no company or ad budget behind this:")
    typer.echo("    https://github.com/MSKazemi/yazses")
    typer.echo("  Not working, or missing something you need? Open an issue — a human reads them.")


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses doctor           run this first if dictation isn't working",
        "yazses doctor --mic     also sample the mic and compare it to the VAD gate",
        "yazses doctor --strict  exit 1 if any line is FAIL, for scripts",
        "yazses doctor --json    check names and statuses as JSON",
    ),
)
def doctor(
    mic: bool = typer.Option(
        False, "--mic",
        help="Also record a short ambient clip and compare its level to the VAD threshold.",
    ),
    strict: bool = typer.Option(
        False, "--strict",
        help="Exit with code 1 if any line is FAIL. WARN and SKIP lines do not count.",
    ),
    json_output: bool = typer.Option(
        False, "--json",
        help="Print one JSON object with each check's name and status, without the explanations.",
    ),
) -> None:
    """Check system prerequisites and report what's OK / missing.

    Reports the installed version and daemon status, then verifies the platform,
    keyboard-capture and microphone permissions, the session type (X11/Wayland)
    and its injection tools, the STT model and model cache, the active config and
    hotkey, and any configured extras (EMG port, prosody). With --mic it also
    samples the microphone. Each line is OK / WARN / FAIL / SKIP.

    The exit code is 0 even when a line is FAIL; add --strict to get 1 instead.
    --json prints names and statuses only, because the explanations can contain
    file paths, device names and addresses.
    """
    from yazses.system.doctor import has_failure, json_report, run_doctor

    if json_output:
        import contextlib
        import json

        # Anything a probed library prints goes to stderr, so stdout stays one object.
        with contextlib.redirect_stdout(sys.stderr):
            checks = run_doctor(check_mic=mic, emit=False)
        typer.echo(json.dumps(json_report(checks, get_platform().name)))
    else:
        checks = run_doctor(check_mic=mic)
    if strict and has_failure(checks):
        raise typer.Exit(1)


def _echo_steps(steps: list[str]) -> None:
    """Print manual update instructions as an indented block (blank lines kept)."""
    if not steps:
        return
    typer.echo("")
    for step in steps:
        typer.echo(f"  {step}" if step else "")


@app.command(
    rich_help_panel=_MAINT,
    epilog=_examples(
        "yazses update           check for a newer version and offer to install it",
        "yazses update --check   only report what's available (don't install)",
        "yazses update --yes     install the update without asking",
    ),
)
def update(
    check: bool = typer.Option(
        False, "--check", help="Only report whether an update is available; don't install."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Install the update without prompting."
    ),
) -> None:
    """Check for a newer YazSes and update it (snap / uv / pipx / pip / Windows).

    Detects how YazSes was installed and checks the matching source — the tracked
    snap channel for snap, the GitHub release for the Windows installer, Chocolatey,
    winget and Scoop (that is where the .exe lives), PyPI for the pip-family ones —
    then upgrades only when the available version is strictly newer (never a
    downgrade). On Windows the update is one step: the installer is downloaded from
    the GitHub release, checked against the release's SHA256SUMS.txt, and installed
    silently in place after YazSes closes, which then starts again by itself
    (Chocolatey, winget and Scoop run their own upgrade the same way). Where that is
    not possible, or the network is blocked, it prints the steps to update by hand
    instead of just failing. After a pip/uv/pipx/snap upgrade, restart the daemon to
    load the new code: `yazses restart`.
    """
    from yazses.system.updater import (
        check_update,
        manual_update_steps,
        pinned_install_hint,
        run_upgrade_checked,
    )

    current = _installed_version()
    status = check_update(current)
    typer.echo(f"Installed:  yazses {current}  (via {status.method})")

    if getattr(status, "managed_by", ""):
        # A packaged (Microsoft Store) build: not a failed check and not an update to
        # run. Nothing was asked of the network, and nothing here replaces the package.
        typer.echo(f"Updates for this build are managed by {status.managed_by}.")
        typer.echo("YazSes does not check for or install them itself.")
        _echo_steps(status.steps)
        return

    if status.latest is None:
        # The check needs the network; dictation does not. A blocked check is not
        # a broken YazSes, so say what still works and hand over the manual steps
        # rather than leaving the user with an error and no way forward.
        typer.echo(f"Could not check for updates — {status.note}.", err=True)
        _echo_steps(status.steps)
        raise typer.Exit(1)

    typer.echo(f"Available:  yazses {status.latest}")

    if not status.available:
        typer.echo("You're on the latest version. ✓")
        return

    typer.echo(f"\nUpdate available: {current} → {status.latest}")
    launcher = _update_launcher()
    from yazses.system.installer_update import one_click_supported

    if one_click_supported(status, launcher):
        # The Windows channels (ADR-027): the upgrade replaces the files this very
        # process is running from, so it is handed to a detached job and YazSes exits.
        _one_click_update(status, launcher, check=check, yes=yes)
        return
    if not status.command:
        # No command for this method — the Windows installer and the macOS .app
        # are the live cases (the upgrade is a downloaded .exe or .dmg, with
        # nothing safe to shell out to).
        # Exact steps for a channel we recognise is a success; for a method we
        # have no recipe for, the generic advice is still printed but the exit
        # code stays non-zero, because we genuinely could not do what was asked.
        from yazses.system.updater import GITHUB_METHODS

        known = status.method in GITHUB_METHODS
        if known:
            typer.echo(f"There's no one-command upgrade for a {status.method} install. Do this:")
        else:
            typer.echo(
                f"No automatic upgrade is available for a {status.method!r} install.", err=True
            )
        _echo_steps(status.steps)
        if not known:
            raise typer.Exit(1)
        return
    # A uv tool upgrade removes libraries its receipt does not list, which is how
    # an enabled engine vanished on update -- and how a removed opencv-python takes
    # the cv2 files it shares with opencv-contrib-python. Resolve the command that
    # keeps both *before* printing it, so what is shown is what runs (it is
    # idempotent, so `run_upgrade_checked` applying it again changes nothing).
    from yazses.system.updater import CV2_CONTRIB, resolve_upgrade_command

    plain = status.command
    status = resolve_upgrade_command(status)
    if status.command != plain:
        if CV2_CONTRIB in (status.command or []):
            typer.echo("Reinstalling OpenCV (cv2) in the same step, so it keeps working.")
        if "--with" in (status.command or []):
            typer.echo("Keeping your enabled features' libraries through the upgrade.")
    from yazses.system.remedy import render_command

    # Quoted: `--with mediapipe>=0.10` pasted unquoted is a shell redirection.
    typer.echo(f"Command: {render_command(status.command or [])}")

    if check:
        typer.echo("\n(--check) Not installing. Re-run without --check to update.")
        return

    if not yes and not typer.confirm("Install it now?", default=True):
        typer.echo("Skipped.")
        return

    # Verified, not assumed: `uv tool upgrade` exits 0 and changes nothing when the
    # install carries an exact version pin, and this used to print "Updated to X"
    # over the top of the package manager's own "Nothing to upgrade".
    outcome = run_upgrade_checked(status)
    if outcome.code == 0 and outcome.cv2_repair:
        # Exit 0 and a new version, and still not done: cv2 stopped loading.
        from yazses.tray.about import cv2_repair_message

        typer.echo("\n" + cv2_repair_message(outcome), err=True)
        raise typer.Exit(1)
    if outcome.ok:
        typer.echo(f"\nUpdated to {outcome.after}. Restart the daemon to load it:")
        # `yazses restart`, not `systemctl --user`: this branch is the uv/pipx/pip path,
        # which runs on Windows and macOS too, where systemctl does not exist.
        typer.echo("  yazses restart")
        return
    if outcome.code != 0:
        typer.echo(f"\nUpgrade command exited with code {outcome.code}.", err=True)
        # A failed upgrade leaves the user exactly where the offline path does:
        # still running an old version, still needing a way forward. On the
        # Windows installer channel there is no command that could have worked in
        # the first place, so the steps are the only actionable thing we have.
        _echo_steps(status.steps or manual_update_steps(status.method))
        raise typer.Exit(outcome.code or 1)
    if outcome.after is None:
        typer.echo(
            "\nThe upgrade command finished, but the installed version could not be "
            "read — check with `yazses --version`.",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo(
        f"\nThe upgrade command finished without an error, but yazses is still "
        f"{outcome.after}.\n{pinned_install_hint(outcome.method, outcome.command)}",
        err=True,
    )
    raise typer.Exit(1)


def _update_launcher():
    """This platform's one-click update launcher, or None. Never raises.

    A seam of its own so `yazses update` tests can choose the path explicitly instead
    of inheriting whichever OS happens to run the suite.
    """
    try:
        from yazses.platform import get_platform

        return get_platform().update_launcher
    except Exception:
        return None


def _one_click_update(status, launcher, *, check: bool, yes: bool) -> None:
    """`yazses update` for the Windows channels: confirm, download, verify, hand off."""
    from yazses.system.installer_update import (
        ALL_USERS_NOTE,
        RELEASE_DOWNLOAD_PREFIX,
        one_click_offer,
        package_manager_argv,
    )

    offer = one_click_offer(status, launcher)
    if offer is None or not offer.ok:
        # Applies to this install but cannot deliver now: an all-users install, or a
        # package manager whose feed does not carry the new version yet. Saying so,
        # with the manual steps, is the job done -- the old exit status for a known
        # channel without a command.
        typer.echo(offer.reason if offer is not None else "One-click update is unavailable.")
        _echo_steps(status.steps)
        return

    if status.method == "windows-installer":
        typer.echo(
            "One-click update: download the installer from "
            f"{RELEASE_DOWNLOAD_PREFIX}…, check its SHA-256 against the release's "
            "SHA256SUMS.txt, then install it silently in place and restart YazSes."
        )
        typer.echo(
            "Note: the installer is not code-signed yet — the checksum proves the file "
            "is the one this release published, not who built it."
        )
        if offer.all_users:
            typer.echo(ALL_USERS_NOTE)
    else:
        argv, elevate, _capture = package_manager_argv(status.method)
        from yazses.system.remedy import render_command

        typer.echo(f"Command: {render_command(argv)}  (run after YazSes closes, then it restarts)")
        if elevate:
            typer.echo("Chocolatey needs administrator rights; Windows will ask.")

    if check:
        typer.echo("\n(--check) Not installing. Re-run without --check to update.")
        return

    if not yes and not typer.confirm(
        "Install it now? YazSes will close and start again by itself.", default=True
    ):
        typer.echo("Skipped.")
        return

    from yazses.tray.updates import hand_off_outside_tray

    def _progress(message: str, fraction) -> None:
        typer.echo(f"  {message}")

    # A running tray is waited for, not refused: it closes itself when it sees the
    # hand-off, and stops the daemon on its way out (ADR-027). The tray autostarts at
    # sign-in, so refusing here made `yazses update` refuse almost every time.
    result = hand_off_outside_tray(
        status,
        launcher,
        tray_pid=_running_tray_pid,
        request_daemon_shutdown=_request_daemon_shutdown,
        progress=_progress,
    )
    if not result.ok:
        typer.echo(f"\n{result.message}", err=True)
        _echo_steps(result.steps)
        raise typer.Exit(1)
    typer.echo(f"\n{result.message}")


def _running_tray_pid() -> int | None:
    """PID holding the tray's single-instance lock, or None. Never raises."""
    try:
        from yazses.platform import get_paths
        from yazses.system.single_instance import holder_pid

        return holder_pid(get_paths().data_dir / "tray.lock")
    except Exception:
        return None


def _request_daemon_shutdown() -> None:
    """Ask the daemon to shut down so the installer can replace its files. Never raises.

    The graceful RPC only, never the lifecycle's kill fallback: a daemon still saving a
    meeting must be allowed to finish. The update job waits for it and installs nothing
    if it has not exited in time.
    """
    try:
        from yazses.platform import get_platform

        platform = get_platform()
        platform.ipc_client_factory(platform.paths.ipc_socket).call("shutdown")
    except Exception as exc:
        typer.echo(f"  (could not reach the daemon to stop it: {exc})")


def _microphone_failed(what: str, exc: Exception) -> typer.Exit:
    """Say why a command that records could not, and where to look. Returns the Exit."""
    typer.echo(
        f"{what}: {exc}\n"
        "  Check the microphone with `yazses audio devices` and `yazses doctor`.",
        err=True,
    )
    return typer.Exit(1)


def _require_positive(value: float, option: str) -> None:
    """Refuse a zero, negative or NaN duration before anything acts on it."""
    if not value > 0:
        raise typer.BadParameter(f"{value:g} is not a positive number.", param_hint=f"'{option}'")


def _calibrate_mic(*, seconds: float = 4.0, set_threshold: bool = False) -> bool:
    """Measure the room, then measure the voice, and put the gate between them.

    Shared by `yazses mic-level` and `yazses setup`'s "connect to voice" step. Returns
    False when the two recordings cannot produce a usable gate.

    This used to record ONCE and assume the clip was speech. It cannot know that --
    recording an empty room measured 0.0036-0.0050 and confidently recommended a
    threshold below its own room noise, and no acoustic property of a single clip
    separates the two populations. So it asks for the room explicitly, and the
    ambient/speech gap becomes a measurement rather than an assumption.
    """
    from yazses.config import load_config
    from yazses.system.miclevel import (
        analyze,
        calibrate,
        live_threshold_note,
        record,
        update_threshold_in_config,
    )

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    sr = cfg.audio.sample_rate
    # The room needs less time than the voice: it is stationary, while a speech average
    # is only representative once it has covered a few words and the gaps between them.
    ambient_seconds = max(1.0, seconds / 2)

    typer.secho(f"1/2  Stay quiet — measuring the room for {ambient_seconds:.0f}s...",
                fg=typer.colors.BRIGHT_CYAN, bold=True)
    try:
        ambient = analyze(record(ambient_seconds, sr, device=cfg.audio.device or None), sr)
    except Exception as exc:  # noqa: BLE001 — no microphone, no PortAudio, ...
        _microphone_failed("  could not record from the microphone", exc)
        return False
    typer.echo(f"  room level:            {ambient.mean_abs:.4f}")

    typer.secho(f"\n2/2  Now speak normally for {seconds:.0f}s...",
                fg=typer.colors.BRIGHT_CYAN, bold=True)
    try:
        speech = analyze(record(seconds, sr, device=cfg.audio.device or None), sr)
    except Exception as exc:  # noqa: BLE001
        _microphone_failed("  could not record from the microphone", exc)
        return False

    typer.echo(f"  speech level:          {speech.mean_abs:.4f}")
    typer.echo(f"  peak level:            {speech.peak:.4f}")
    typer.echo(f"  vad_threshold in config: {cfg.accessibility.vad_threshold}")
    drift = live_threshold_note(cfg.accessibility.vad_threshold, _live_vad_threshold(platform))
    if drift:
        typer.secho(f"  ⚠ {drift}", fg=typer.colors.YELLOW)

    result = calibrate(ambient, speech)
    if not result.ok:
        # Refusing costs a re-run. Writing costs a gate on the wrong side of the room,
        # where room tone clears it, reaches the decoder, and returns an invented word.
        typer.secho(f"  cannot calibrate: {result.reason}.",
                    fg=typer.colors.YELLOW)
        if result.too_short:
            typer.echo(
                "Nothing was written. Re-run with a longer speaking time, e.g.  "
                "yazses mic-level -s 4"
            )
        elif speech.is_silent:
            typer.echo(
                "Nothing was captured in the second recording — check the microphone:  "
                "yazses audio status"
            )
        else:
            typer.echo(
                "Re-run and speak at your normal dictation volume during step 2. If the "
                "two stay this close while you speak, the microphone is not hearing you:  "
                "yazses audio status"
            )
        return False

    rec = result.recommended_threshold
    typer.echo(f"  recommended:           {rec}")
    typer.echo(
        f"That sits {rec / ambient.mean_abs:.1f}x above your room and "
        f"{speech.mean_abs / rec:.1f}x below your voice."
        if ambient.mean_abs > 0
        else f"Your room measured silent, so the gate is the floor ({rec})."
    )

    if set_threshold:
        msg = update_threshold_in_config(platform.paths.config_file, rec)
        typer.echo(f"Applied: {msg}")
        typer.echo("Restart to pick it up:  yazses restart")
    else:
        typer.echo("Re-run with --set to apply, or put in config.toml:")
        typer.echo(f"  [accessibility]\n  vad_threshold = {rec}")
    return True


def _print_next_steps(steps) -> None:
    """Render the ordered install checklist from setup.next_steps() — the steps
    only the user can do (connect the mic, re-login, calibrate, start)."""
    typer.secho("\nFinish installing — a few steps only you can do:",
                fg=typer.colors.BRIGHT_CYAN, bold=True)
    for i, step in enumerate(steps, start=1):
        typer.secho(f"  {i}. {step.title}", fg=typer.colors.BRIGHT_WHITE, bold=True)
        if step.command:
            # Commands that need sudo (or undo a silent failure) stand out in red.
            urgent = step.command.startswith("sudo")
            typer.secho(f"       {step.command}",
                        fg=typer.colors.BRIGHT_WHITE,
                        bg=typer.colors.RED if urgent else typer.colors.BLUE, bold=True)
        else:
            typer.secho("       (log out of your desktop session, then log back in)",
                        fg=typer.colors.BRIGHT_RED, bold=True)
        typer.secho(f"       -> {step.why}", fg=typer.colors.BRIGHT_BLACK)


@app.command(
    name="mic-level",
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses mic-level             measure and recommend a threshold",
        "yazses mic-level --set       measure and write it to config.toml",
        "yazses mic-level -s 6        speak for 6 seconds instead of 4",
    ),
)
def mic_level(
    seconds: float = typer.Option(4.0, "--seconds", "-s", help="Seconds to record while you SPEAK (the room is measured for half this)."),
    set_threshold: bool = typer.Option(False, "--set", help="Write the recommended vad_threshold to config."),
) -> None:
    """Measure your room and your voice, and put the VAD threshold between them.

    Two recordings: stay quiet for the first, then speak normally for the second.
    The daemon discards a clip when its average level is below vad_threshold, so if
    dictation shows "Silent audio -- discarding", run this to find a level that fits
    your voice.

    Measuring the room is what makes the answer trustworthy: with only one recording
    the command cannot tell speech from room tone, and recording a quiet room used to
    yield a confident threshold BELOW that room's own noise. When the two recordings
    are too close together, it now says so instead of recommending a number.

    The threshold follows your ROOM (about twice its level, provisional), so speaking
    louder in step 2 cannot raise it. A recording too short to trust is refused.
    """
    _require_positive(seconds, "--seconds")
    if not _calibrate_mic(seconds=seconds, set_threshold=set_threshold):
        raise typer.Exit(code=1)


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses logs                  last 40 log lines",
        "yazses logs -n 100           last 100 lines",
        "yazses logs --path           just print the log file path",
    ),
)
def logs(
    lines: int = typer.Option(40, "--lines", "-n", help="Number of recent lines to show."),
    path_only: bool = typer.Option(False, "--path", help="Print the log file path and exit."),
) -> None:
    """Show the daemon's diagnostic log (metadata only unless log_level is DEBUG)."""
    platform = get_platform()
    log_file = platform.paths.log_dir / "daemon.log"
    if path_only:
        typer.echo(str(log_file))
        return
    if not log_file.exists():
        typer.echo(f"No log yet at {log_file} -- start the daemon first.")
        raise typer.Exit(code=1)
    content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
    kept, note = tail_records(content, lines)
    if note:
        typer.echo(note)
    for line in kept:
        typer.echo(line)
    typer.echo(f"\n({log_file} -- follow live with: tail -f {log_file})")


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses inject "hello world"              type it into the focused window',
        'yazses inject -d 5 "hello world"         wait 5 s so you can focus another app first',
        'yazses inject -d 5 --diagnose "hello"    also report what that window is (Windows)',
    ),
)
def inject(
    text: str = typer.Argument(..., help="Text to inject into the focused app."),
    delay: float = typer.Option(
        0.0, "--delay", "-d", min=0.0, max=60.0,
        help="Seconds to wait before injecting, so you can focus the app to test.",
    ),
    diagnose: bool = typer.Option(
        False, "--diagnose",
        help="Report the focused window before injecting (Windows only).",
    ),
) -> None:
    """Type text into the focused window without recording (tests the injector).

    Without --delay the text lands in *this* terminal, which is the one window
    nobody is trying to test. Injection fidelity is a property of the receiving
    application -- the same keystrokes arrive correctly in a browser and as rows
    of "?" in an editor that does not handle them -- so testing it means typing
    into that application, and that needs a moment to focus it first.
    """
    import time as _time

    from yazses.config import load_config
    from yazses.inject.auto import apply_injection_config, describe_injector

    platform = get_platform()
    # Configured backend, not `auto`: a command that exists to test the injector must
    # test the one that will run. And the name printed is the concrete backend, not
    # the selector wrapping it -- "LinuxInjector" is true on every Linux box and tells
    # nobody anything, least of all whether it matches `yazses status`.
    apply_injection_config(load_config(platform.paths.config_file).injection)
    try:
        injector = platform.injector_factory()
    except Exception as exc:  # noqa: BLE001 — any backend failure, same next step
        raise _injection_failed(exc) from None
    typer.echo(f"Backend: {describe_injector(injector)}")

    if delay > 0:
        typer.echo(f"Focus the window you want to test -- injecting in {delay:g}s...")
        _time.sleep(delay)

    if diagnose:
        for line in _focus_report_lines():
            typer.echo(line)

    try:
        injector.inject(text)
    except Exception as exc:  # noqa: BLE001
        raise _injection_failed(exc) from None
    typer.echo(f"Injected: {text!r}")


def _injection_failed(exc: Exception) -> typer.Exit:
    """Say why nothing was typed, and where to look. Returns the Exit to raise."""
    typer.echo(
        f"Could not type into the focused window: {exc}\n"
        "  `yazses doctor` names what is missing; `yazses inject-backend` shows the "
        "other ways to type.",
        err=True,
    )
    return typer.Exit(1)


def _focus_report_lines() -> list[str]:
    """The `--diagnose` block, or one line saying why there isn't one.

    Split out so the CLI stays testable off Windows: the probe is the only part
    that needs the OS, and "not available here" is a real answer rather than a
    silently empty section.
    """
    from yazses.platform.windows import winfo

    if not winfo.available():
        return ["Focused window: --diagnose reports Windows windows only."]
    report = winfo.read_focus()
    if report is None:
        return ["Focused window: could not be determined (no foreground window)."]
    return ["Focused window:", *report.lines()]


@app.command(
    "inject-backend",
    rich_help_panel=_DICTATION,
    epilog=_examples(
        "yazses inject-backend                 show every backend and why it was or wasn't picked",
        "yazses inject-backend ydotool         type directly (needs `yazses setup` + a re-login)",
        "yazses inject-backend auto            go back to choosing automatically",
        "yazses inject-backend --allow-portal  permit the desktop portal (shows a sharing icon)",
    ),
)
def inject_backend(
    name: str = typer.Argument(
        "", help="Backend to pin, or omit to list what is available here."
    ),
    allow_portal: bool = typer.Option(
        False, "--allow-portal", help="Let `auto` use the desktop portal on Wayland."
    ),
    deny_portal: bool = typer.Option(
        False, "--deny-portal", help="Never use the desktop portal."
    ),
) -> None:
    """Show or pin the keystroke-injection backend.

    With no argument this reports what `auto` would choose on this machine and why
    each alternative was passed over — the same evaluation the daemon and `doctor`
    render, so all three cannot disagree.

    Until now nothing in the CLI could write `[injection] backend`, so a headless or
    SSH user had no supported way to change it and every remedy string had to say
    "edit config.toml".
    """
    from yazses.inject import registry
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    config_file = platform.paths.config_file

    if allow_portal and deny_portal:
        typer.echo("Pick one of --allow-portal or --deny-portal.")
        raise typer.Exit(2)
    if allow_portal or deny_portal or name.strip():
        _require_readable_config(config_file)
    if allow_portal or deny_portal:
        value = "allow" if allow_portal else "deny"
        set_config_key(config_file, "injection", "portal_consent", value, quote=True)
        typer.echo(f"[injection] portal_consent = {value!r}")
        typer.echo("Apply it:  yazses restart")
        if not name.strip():
            return

    if name.strip():
        wanted = name.strip().lower()
        legal = ("auto", *registry.config_values())
        if wanted not in legal:
            typer.echo(f"Unknown backend {wanted!r}. Choose one of: {', '.join(legal)}")
            raise typer.Exit(2)
        set_config_key(config_file, "injection", "backend", wanted, quote=True)
        typer.echo(f"[injection] backend = {wanted!r}")
        typer.echo("Apply it:  yazses restart")
        return

    from yazses.config import load_config

    cfg = load_config(config_file)
    env = registry.Env.detect(
        cfg.injection.backend or "auto",
        consent=getattr(cfg.injection, "portal_consent", "ask"),
    )
    selection = registry.select(env)
    typer.echo(f"Session: {env.session}    configured: {cfg.injection.backend!r}")
    typer.secho(f"Using:   {selection.chosen.name}", bold=True)
    if selection.chosen.cost:
        typer.echo(f"         {selection.chosen.cost}")
    typer.echo("")
    for item in selection.considered:
        if item.backend.name == selection.chosen.name:
            continue
        detail = item.capability.reason or item.eligibility.value
        line = f"  {item.backend.name:<10} {detail}"
        if item.capability.remedy:
            line += f"\n             {item.capability.remedy}"
        typer.echo(line)
    for item in selection.needs_consent:
        typer.echo("")
        typer.secho(
            f"  {item.backend.name} is available but needs your permission: "
            f"{item.backend.cost}",
            fg=typer.colors.YELLOW,
        )
        typer.echo("  Allow it:  yazses inject-backend --allow-portal")


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples('yazses say "hello there"    speak text aloud via offline TTS'),
)
def say(text: str = typer.Argument(..., help="Text to speak aloud.")) -> None:
    """Speak text aloud with the built-in offline voice.

    Requires `yazses features enable read-back`, which writes `[tts] enabled = true`
    and installs the voice.
    Routes through the running daemon so it reuses the loaded TTS backend.
    """
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("readback_speak", text=text)
    if result.get("ok"):
        typer.echo(f"Speaking via {result.get('backend')}...")
    else:
        typer.echo(f"Could not speak: {result.get('reason')}", err=True)
        raise typer.Exit(1)


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples("yazses overlay    preview the sonar voice-activity rings in the foreground"),
)
def overlay() -> None:
    """Run the sonar voice-activity overlay (needs the `overlay` extra: PySide6).

    Draws neon rings near the cursor that pulse with your voice while dictating.
    Normally auto-launched by the daemon when `[overlay] enabled = true`
    (`yazses features enable overlay`); run it
    here in the foreground to preview or debug it.
    """
    from yazses.overlay.app import run as run_overlay

    run_overlay()


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses reflow "First, set up. Then test. I need to ship."   bulleted outline',
        "cat notes.txt | yazses reflow    reflow piped text (e.g. a transcript)",
    ),
)
def reflow(
    text: Optional[str] = typer.Argument(None, help="Text to reflow (omit to read stdin)."),
) -> None:
    """Reflow a monologue into a bulleted outline — fully offline.

    Use it when: you dictated or recorded a long rambling monologue (a meeting,
    a brain-dump, a transcript) and want it structured into scannable bullets and
    a to-do list without re-typing it.

    Splits on sentence boundaries; strips a leading discourse marker
    ('first', 'then', 'finally', …); sentences with an action phrase
    ('I need to', 'to do', 'follow up') become '- [ ]' checkboxes. Reads the
    TEXT argument, or standard input when omitted (pipe a transcript in).
    """
    import sys as _sys

    from yazses.reflow.outline import reflow as _reflow

    src = text if text is not None else _sys.stdin.read()
    typer.echo(_reflow(src))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses table "row: Ada, 1815, London next row Bob, 1990, Paris"   -> CSV rows',
        "yazses table --sep ';' \"a, b next row c, d\"    use a semicolon separator",
    ),
)
def table(
    text: Optional[str] = typer.Argument(None, help="Spoken-style rows (omit to read stdin)."),
    sep: str = typer.Option(",", "--sep", help="Field separator for the output (default: comma)."),
) -> None:
    """Turn spoken rows into delimited (CSV) lines — fully offline.

    Use it when: you want to capture tabular data by voice or from a transcript —
    dictate rows of a table and get CSV you can paste into a spreadsheet, instead
    of tabbing between cells by hand.

    Cells split on commas/semicolons or the word 'and'; rows split on 'next row'
    or newlines; a leading 'row:'/'entry:'/'record:' marker is stripped. Reads the
    TEXT argument, or standard input when omitted.
    """
    import sys as _sys

    from yazses.tablecsv.entry import rows_to_delimited

    src = text if text is not None else _sys.stdin.read()
    for line in rows_to_delimited(src, sep=sep):
        typer.echo(line)


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses shellpipe "list files then filter for python then count lines"',
        "  -> ls | grep python | wc -l   (printed, never executed)",
    ),
)
def shellpipe(
    text: Optional[str] = typer.Argument(None, help="Spoken pipeline (omit to read stdin)."),
) -> None:
    """Render a spoken pipeline into a shell command — fully offline.

    Use it when: you know what you want a shell pipeline to do but not the exact
    flags — describe it in words and get a ready-to-review command, without
    anything running until you decide to run it.

    Recognises stages like 'list files', 'filter for X', 'count lines', 'sort',
    'unique'. Prints the pipeline for you to review and run — it NEVER executes
    anything. Exits non-zero (emitting nothing) if a stage isn't recognised.
    """
    import sys as _sys

    from yazses.shellpipe.build import parse_stages, render_pipeline

    src = text if text is not None else _sys.stdin.read()
    pipeline = render_pipeline(parse_stages(src))
    if not pipeline:
        typer.echo("Could not map every stage to a command; nothing emitted.", err=True)
        raise typer.Exit(1)
    typer.echo(pipeline)


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        "yazses gitvoice \"commit with message fix the parser\"   -> git commit -m 'fix the parser'",
        'yazses gitvoice "create branch feature slash login"     -> git checkout -b feature/login',
        'yazses gitvoice "push to origin main"                  -> git push origin main',
        'yazses gitvoice "force push" --run                     refuses: destructive, needs --yes',
    ),
)
def gitvoice(
    text: Optional[str] = typer.Argument(None, help="Spoken git command (omit to read stdin)."),
    run: bool = typer.Option(False, "--run", help="Run the command instead of only printing it."),
    yes: bool = typer.Option(False, "--yes", help="Confirm a destructive command so --run will run it."),
) -> None:
    """Turn a spoken git command into a git command — fully offline.

    Use it when: you want to drive git hands-free — 'commit with message …', 'create
    branch …', 'push', 'status', 'discard changes in …' — and either review the exact
    command first or run it on the spot.

    Always prints the resolved command and how to undo it. Destructive commands
    (force-push, hard reset, branch -D, discarding uncommitted changes, ...) are never
    run — even with --run — without --yes. Reads the TEXT argument, or standard input
    when omitted; exits non-zero if unparsed.
    """
    import shlex as _shlex
    import subprocess as _subprocess
    import sys as _sys

    from yazses.gitvoice.plan import build_git_argv, reversibility, undo_hint

    src = text if text is not None else _sys.stdin.read()
    argv = build_git_argv(src)
    if not argv:
        typer.echo(
            "Could not parse a git command. Try: 'commit with message …', 'create branch …', "
            "'push', 'status', 'discard changes in …'.",
            err=True,
        )
        raise typer.Exit(1)

    typer.echo(_shlex.join(argv))
    hint = undo_hint(argv)
    if hint:
        typer.echo(f"undo: {hint}")

    if not run:
        return
    if reversibility(argv) == "confirm" and not yes:
        typer.echo("Destructive — re-run with --yes to actually run it.", err=True)
        raise typer.Exit(1)

    try:
        result = _subprocess.run(argv)
    except FileNotFoundError:
        typer.echo("git is not installed or not on PATH — nothing was run.", err=True)
        raise typer.Exit(127) from None
    if result.returncode != 0:
        raise typer.Exit(result.returncode)


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses braille "hello world"       -> ⠓⠑⠇⠇⠕ ⠺⠕⠗⠇⠙',
        'yazses braille --grade 1 "abc"     Grade 1 (uncontracted)',
    ),
)
def braille(
    text: Optional[str] = typer.Argument(None, help="Text to translate (omit to read stdin)."),
    grade: int = typer.Option(
        2, "--grade", min=1, max=2, help="UEB grade: 1 (uncontracted) or 2 (contracted)."),
) -> None:
    """Translate text to Unicode Braille (UEB subset) — fully offline.

    Use it when: you need to produce Braille output for a refreshable display or a
    DeafBlind reader from dictated or piped text, entirely on-device.

    Reads the TEXT argument, or standard input when omitted.
    """
    import sys as _sys

    from yazses.brailleout.ueb import to_braille

    src = text if text is not None else _sys.stdin.read()
    typer.echo(to_braille(src, grade=grade))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses case --style snake "myVariableName"    -> my_variable_name',
        'yazses case "make this kebab case: My Title"   detect the style from the words',
        "cat name.txt | yazses case --style constant     read stdin",
    ),
)
def case(
    text: Optional[str] = typer.Argument(None, help="Text to recase (omit to read stdin)."),
    style: Optional[str] = typer.Option(
        None, "--style",
        help="Target case: snake|kebab|camel|pascal|title|sentence|upper|lower|constant. "
             "Omit to detect a spoken 'make this … case' command in the text.",
    ),
) -> None:
    """Recase text to a naming convention — fully offline.

    Use it when: you dictated or pasted an identifier/phrase and want it in a
    specific case (snake_case, kebab-case, camelCase, CONSTANT_CASE, Title Case, …)
    without hand-editing it.

    With --style, recases the whole TEXT. Without it, detects a spoken style command
    ('make this snake case …') and recases the remainder. The colon is optional --
    it cannot be dictated. Reads the TEXT argument,
    or standard input when omitted.
    """
    import sys as _sys

    from yazses.casetransform.transform import split_style_command, transform_case

    styles = ("snake", "kebab", "camel", "pascal", "title", "sentence", "upper", "lower", "constant")
    if style is not None:
        style = style.strip().lower()
        if style not in styles:
            typer.echo(f"Unknown --style {style!r}. Valid styles: {', '.join(styles)}.", err=True)
            raise typer.Exit(2)

    src = text if text is not None else _sys.stdin.read()
    chosen = style
    payload = src
    if chosen is None:
        chosen, payload = split_style_command(src)
        if chosen is None:
            typer.echo(
                "No --style given and no spoken style command detected. "
                "Pass --style snake|kebab|camel|pascal|title|sentence|upper|lower|constant.",
                err=True,
            )
            raise typer.Exit(1)

    typer.echo(transform_case(payload.strip(), chosen))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses screenplay "scene: interior coffee shop, day"   -> INT. COFFEE SHOP - DAY',
        'yazses screenplay "Alice (character) hello there"       -> ALICE / dialogue',
        "cat lines.txt | yazses screenplay    format each line as Fountain",
    ),
)
def screenplay(
    text: Optional[str] = typer.Argument(None, help="Utterance(s) to format (omit to read stdin)."),
) -> None:
    """Format dictated lines as Fountain screenplay markup — fully offline.

    Use it when: you're drafting a script by voice and want scene headings,
    character cues, transitions, and smart-quoted dialogue formatted for you.

    Recognises 'scene interior/exterior <place> <time>' → 'INT./EXT. …',
    (the colon and comma are optional — neither can be dictated),
    '<Name> (character) <dialogue>' → a character cue, and 'transition: cut to'
    → 'CUT TO:'; anything else becomes a smart-quoted action line. Each input line
    is formatted independently. Reads the TEXT argument, or standard input when omitted.
    """
    import sys as _sys

    from yazses.screenplay.fountain import to_fountain

    src = text if text is not None else _sys.stdin.read()
    lines = [ln for ln in src.splitlines()] or [src]
    out = [to_fountain(ln) for ln in lines if ln.strip()]
    typer.echo("\n\n".join(out))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses findreplace "replace every cat with dog" --in "the cat sat"   -> the dog sat',
        'echo "foo foo" | yazses findreplace "replace first foo with bar"      -> bar foo',
    ),
)
def findreplace(
    command: str = typer.Argument(..., help="Spoken find/replace, e.g. 'replace every X with Y'."),
    in_text: Optional[str] = typer.Option(
        None, "--in", help="Text to apply it to (omit to read stdin)."),
) -> None:
    """Apply a spoken find-and-replace to text — fully offline.

    Use it when: you want to preview or script a 'replace every X with Y' edit from
    words, without an editor — dictate the command, get the rewritten text.

    Parses commands like 'replace every/first X with Y' (add 'case-sensitive' to match
    case). Applies it to --in, or standard input when omitted. Exits non-zero if the
    command can't be parsed.
    """
    import sys as _sys

    from yazses.findreplace.parse import apply_replace, parse_replace_command

    op = parse_replace_command(command)
    if op is None:
        typer.echo(
            "Could not parse a find/replace command. Try: "
            "'replace every X with Y' (optionally 'case-sensitive').", err=True,
        )
        raise typer.Exit(1)
    src = in_text if in_text is not None else _sys.stdin.read()
    typer.echo(apply_replace(op, src))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses chords "press control shift P"   -> ctrl+shift+p',
        'yazses chords "escape twice"            -> Escape (one per line)',
    ),
)
def chords(
    text: Optional[str] = typer.Argument(None, help="Spoken key chord (omit to read stdin)."),
) -> None:
    """Turn a spoken key chord into injectable key combos — fully offline.

    Use it when: you want the exact key-combo string for a spoken shortcut
    ('press control shift P' → 'ctrl+shift+p') to review, script, or bind.

    Recognises modifiers (control/alt/shift/super), named keys (enter/escape/tab/…),
    F-keys, and a trailing repeat ('twice', 'three times'). Prints one combo per line.
    Reads the TEXT argument, or standard input when omitted; exits non-zero if unparsed.
    """
    import sys as _sys

    from yazses.chords.parse import parse_chord, render_chord

    src = text if text is not None else _sys.stdin.read()
    parsed = parse_chord(src)
    if not parsed:
        typer.echo(
            "Could not parse a key chord. Try: 'press control shift P' or 'escape twice'.",
            err=True,
        )
        raise typer.Exit(1)
    for chord in parsed:
        typer.echo(render_chord(chord))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses wordfind "finding something good by happy accident"   -> serendipity',
        "yazses wordfind \"smell after rain\" --limit 3               top 3 guesses",
    ),
)
def wordfind(
    description: str = typer.Argument(..., help="A description of the word you're reaching for."),
    limit: int = typer.Option(5, "--limit", "-n", help="Max candidates to show."),
    lexicon: Optional[str] = typer.Option(
        None, "--lexicon", help="Path to a JSON {word: definition} lexicon to merge in."),
) -> None:
    """Reverse dictionary: describe a word and get candidates — fully offline.

    Use it when: a word is on the tip of your tongue — describe what it means and get
    ranked guesses. Ships a small demo lexicon; extend it with --lexicon (a JSON object
    mapping words to definitions). Exits non-zero if nothing matches.
    """
    import json as _json
    import sys as _sys

    from yazses.wordfind.rank import rank_candidates

    user_lex = None
    if lexicon:
        try:
            user_lex = _json.loads(Path(lexicon).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            typer.echo(f"Could not read --lexicon: {exc}", err=True)
            raise typer.Exit(1)
        if not isinstance(user_lex, dict) or not all(isinstance(v, str) for v in user_lex.values()):
            typer.echo(
                "--lexicon must be a JSON object mapping each word to its definition, "
                'e.g. {"serendipity": "finding something good by accident"}.',
                err=True,
            )
            raise typer.Exit(1)
    results = rank_candidates(description, user_lex, limit=limit)
    if not results:
        typer.echo("No candidates — try describing it differently.", err=True)
        raise typer.Exit(1)
    for word, score in results:
        typer.echo(f"  {word}\t({score})")
    _ = _sys  # (kept for symmetry with the other one-shots' stdin pattern)


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses cite "vaswani 2017" --bib refs.bib             -> \\cite{vaswani2017}',
        'yazses cite "attention 2017" --bib refs.bib --style apa  -> Vaswani et al. (2017)',
    ),
)
def cite(
    query: str = typer.Argument(..., help="Spoken 'author year' reference, e.g. 'vaswani 2017'."),
    bib: str = typer.Option(..., "--bib", help="Path to a BibTeX (.bib) file."),
    style: str = typer.Option("latex", "--style", help="latex | plain | apa."),
) -> None:
    """Resolve a spoken 'author year' reference against a .bib file — fully offline.

    Use it when: you're writing and want the right citation key/label without leaving
    your flow — say the author and year, get the formatted citation. Exits non-zero if
    the file can't be read, has no entries, or no entry matches confidently. A .bib that
    is not UTF-8 is read as Latin-1.
    """
    from yazses.cite.library import (
        CITATION_STYLES,
        decode_bibtex,
        format_citation,
        parse_bibtex,
        resolve_citation,
    )

    if not query.strip():
        typer.echo("The query is empty. Try 'surname year', e.g. 'vaswani 2017'.", err=True)
        raise typer.Exit(1)
    if style not in CITATION_STYLES:
        typer.echo(
            f"Unknown --style {style!r}. Valid styles: {', '.join(CITATION_STYLES)}.", err=True
        )
        raise typer.Exit(2)
    try:
        raw = Path(bib).read_bytes()
    except OSError as exc:
        typer.echo(f"Could not read --bib: {exc}", err=True)
        raise typer.Exit(1)
    entries = parse_bibtex(decode_bibtex(raw))
    if not entries:
        typer.echo(f"The bibliography file has no entries: {bib}", err=True)
        raise typer.Exit(1)
    hit = resolve_citation(query, entries)
    if hit is None:
        typer.echo("No confident citation match. Try 'surname year'.", err=True)
        raise typer.Exit(1)
    typer.echo(format_citation(hit, style))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        'yazses slotfill "set priority high, open firefox" '
        '--slot priority:after=priority --slot browser:choices=firefox,chrome',
        "  -> {\"browser\": \"firefox\", \"priority\": \"high\"}",
    ),
)
def slotfill(
    text: str = typer.Argument(..., help="The utterance to extract fields from."),
    slot: list[str] = typer.Option(
        ..., "--slot",
        help="A field spec (repeatable): NAME:after=kw1,kw2  or  NAME:choices=a,b,c.",
    ),
) -> None:
    """Extract structured fields from one utterance by a schema — fully offline.

    Use it when: you want to turn a spoken sentence into structured values (a form, a
    command's arguments) — define each field as a trigger keyword ('after') or an enum
    ('choices') and get back JSON of the matched fields.

    ``after`` captures the token following a trigger keyword ('priority high' → 'high');
    ``choices`` picks the first enum member present. Prints a JSON object of matched fields.
    """
    import json as _json

    from yazses.slotfill.fill import Slot, fill_slots

    slots = []
    for spec in slot:
        name, colon, rest = spec.partition(":")
        kind, equals, raw = rest.partition("=")
        if not colon or not equals:
            typer.echo(f"Bad --slot {spec!r}. Use NAME:after=... or NAME:choices=...", err=True)
            raise typer.Exit(1)
        values = tuple(v.strip() for v in raw.split(",") if v.strip())
        kind = kind.strip().lower()
        if kind == "after":
            slots.append(Slot(name.strip(), after=values))
        elif kind == "choices":
            slots.append(Slot(name.strip(), choices=values))
        else:
            typer.echo(f"Unknown slot kind {kind!r}; use 'after' or 'choices'.", err=True)
            raise typer.Exit(1)
    result = fill_slots(text, slots)
    typer.echo(_json.dumps(result, ensure_ascii=False, sort_keys=True))


@app.command(
    rich_help_panel=_REMOTE,
    epilog=_examples(
        "yazses remote dev.example.com           forward voice typing over SSH",
        "yazses remote dev.example.com -p 2222   use a non-default SSH port",
        "yazses remote --stop                    disconnect the session",
    ),
)
def remote(
    host: str = typer.Argument("", help="SSH host to forward voice typing to. Omit with --stop."),
    port: int = typer.Option(22, "--port", "-p", help="SSH port."),
    key_file: str = typer.Option("", "--key-file", "-i", help="Path to SSH private key."),
    stop: bool = typer.Option(False, "--stop", help="Disconnect active remote session."),
) -> None:
    """Forward voice typing to a remote host over SSH."""
    # `--stop` needs no host -- the daemon knows which session it holds -- and requiring
    # one meant retyping it to close a tunnel that is already open.
    if not stop and not host:
        typer.echo("Error: a host is required (e.g. yazses remote dev.example.com).", err=True)
        raise typer.Exit(1)
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    if stop:
        result = client.call("remote_stop")
        if result.get("ok"):
            typer.echo("Remote session disconnected.")
        else:
            # Matches the start branch below: a failed teardown may have left the
            # tunnel up, so it must not exit 0 on stdout like a success.
            typer.echo(f"Error: {result.get('reason', result)}", err=True)
            raise typer.Exit(1)
    else:
        result = client.call("remote_start", host=host, port=port, key_file=key_file)
        if result.get("ok"):
            typer.echo(f"Connecting to {host}:{port}... (use --stop to disconnect)")
        else:
            typer.echo(f"Error: {result.get('reason', result)}", err=True)
            raise typer.Exit(1)


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples("yazses setup    install audio + injection deps, join input group, set up ydotoold"),
)
def setup(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would be installed/changed without doing it."
    ),
) -> None:
    """Provision all Linux runtime requirements so dictation works out of the box.

    Installs the audio + injection system packages (libportaudio2, xdotool,
    ydotool, wtype, xclip, wl-clipboard), adds you to the `input` group (needed
    for the hotkey and for ydotool's /dev/uinput access), and on Wayland sets up
    the `ydotoold` user service (required for injection on GNOME/KDE Wayland,
    where wtype is blocked). Safe to re-run — it only fixes what's missing.
    """
    import sys as _sys

    from yazses.system import streams as _streams

    if _sys.platform == "win32":
        from yazses.system import winsetup as _win

        wplan = _win.build_windows_plan()
        for note in wplan.notes:
            typer.secho(f"\n{note}", fg=typer.colors.YELLOW)
        if dry_run:
            typer.echo(
                "Would install: "
                + (", ".join([*wplan.pip_packages, *(["Visual C++ Redistributable"] if wplan.vc_redist else [])])
                   or "nothing — all requirements already satisfied")
            )
            typer.echo("\n(dry run — no changes made)")
            return
        win_ok = _win.apply_windows_plan(wplan, echo=typer.echo)
        typer.echo("\nVerifying with `yazses doctor`...\n")
        from yazses.system.doctor import run_doctor

        run_doctor()
        if not win_ok:
            typer.echo("\nSome steps need attention — see warnings above.", err=True)
            raise typer.Exit(1)
        return

    if _sys.platform != "linux":
        typer.echo("yazses setup currently provisions Linux and Windows only; nothing to do.")
        return

    from yazses.system import setup as _setup

    plan = _setup.build_plan()
    mic_pending = _setup.snap_mic_pending()
    rawinput_pending = _setup.snap_rawinput_pending()
    typer.echo(f"Session: {plan.session}")

    # A strictly confined snap: there is nothing to apply and nothing to ask
    # about. Printing a plan we cannot execute is what produced a `sudo`
    # traceback on a real install; the interfaces are the whole answer here.
    if plan.confined:
        for note in plan.notes:
            typer.secho(f"\n{note}", fg=typer.colors.YELLOW)
        _print_next_steps(_setup.next_steps(
            plan=plan, mic_pending=mic_pending, rawinput_pending=rawinput_pending,
        ))
        raise typer.Exit(0)

    if plan.is_noop and not mic_pending and not rawinput_pending:
        typer.echo("All Linux requirements already satisfied.")
        # Nothing to provision, but a fresh user still benefits from calibrating
        # their voice and starting the daemon — surface those as next steps.
        _print_next_steps(_setup.next_steps(
            plan=plan, mic_pending=mic_pending, rawinput_pending=rawinput_pending,
        ))
        raise typer.Exit(0)

    typer.echo("Plan:")
    if plan.apt_packages:
        typer.echo(f"  • install packages: {' '.join(plan.apt_packages)}")
    if plan.add_to_input_group:
        typer.echo("  • add you to the `input` group (sudo)")
    if plan.setup_ydotoold:
        typer.echo("  • set up + enable the ydotoold user service (Wayland injection)")
    if plan.install_udev_rule:
        typer.echo(
            f"  • install the /dev/uinput udev rule at {_setup.UDEV_RULE_PATH} (sudo)"
            " — without it ydotoold cannot open the device even in the `input` group"
        )
    if mic_pending:
        # The snap can't self-connect interfaces; this is the one manual step and
        # must be run outside confinement, so we print it rather than auto-apply.
        typer.echo("  • grant the snap microphone access (run this yourself, once):")
        typer.secho("      sudo snap connect yazses:audio-record",
                    fg=typer.colors.BRIGHT_WHITE, bg=typer.colors.RED, bold=True)
    if rawinput_pending:
        typer.echo("  • grant the snap hold-to-talk access (run this yourself, once):")
        typer.secho("      sudo snap connect yazses:raw-input",
                    fg=typer.colors.BRIGHT_WHITE, bg=typer.colors.RED, bold=True)

    if dry_run:
        typer.echo("\n(dry run — no changes made)")
        _print_next_steps(_setup.next_steps(
            plan=plan, mic_pending=mic_pending, rawinput_pending=rawinput_pending,
        ))
        return

    typer.echo("")
    ok = _setup.apply_plan(plan)
    typer.echo("")
    typer.echo("Verifying with `yazses doctor`...\n")
    from yazses.system.doctor import run_doctor

    run_doctor()
    if not ok:
        typer.echo("\nSome steps need attention — see warnings above.", err=True)

    # Ordered checklist of everything the user must still do themselves (the parts
    # a confined/unprivileged process can't do): connect the mic, re-login, tune
    # the voice, start dictating. Single source of truth: setup.next_steps().
    # Planned again, so a step `apply_plan` has just done is not listed as still to do.
    _print_next_steps(_setup.next_steps(
        plan=_setup.build_plan(), mic_pending=mic_pending, rawinput_pending=rawinput_pending,
    ))

    # Offer to "connect to voice" now — run the mic calibration interactively when
    # we have a terminal and nothing blocks recording (mic granted, no re-login due).
    can_calibrate = not mic_pending and not (plan.add_to_input_group or _setup.input_group_pending_relogin())
    if can_calibrate and _streams.stdin_isatty() and typer.confirm(
        "\nCalibrate the mic to your voice now?", default=True
    ):
        try:
            _calibrate_mic(seconds=4.0, set_threshold=True)
        except Exception as exc:  # never let calibration failure fail setup
            typer.secho(f"  (skipped — {exc}; run `yazses mic-level --set` later)",
                        fg=typer.colors.YELLOW)

    if not ok:
        raise typer.Exit(1)
    typer.echo("\nSetup complete.")
    typer.echo("")
    _echo_capabilities(
        get_platform(),
        header="What YazSes can do — every capability (● on / ○ off):\n",
    )


@app.command(
    rich_help_panel=_SETUP,
    epilog=_examples("yazses enroll    calibrate the mic/VAD thresholds to your voice (20 short utterances)"),
)
def enroll() -> None:
    """Run the accessibility enrollment wizard to calibrate VAD thresholds.

    Records 20 short utterances to derive vad_threshold and min_silence_ms
    values tuned to your voice and microphone. Results are written to config.toml.
    The wizard runs in this terminal; if YazSes is running, apply the result with
    `yazses restart`.
    """
    from yazses.accessibility.enroll import run_wizard

    platform = get_platform()
    # Always here, never through the daemon: the wizard asks you to press Enter, and a
    # background daemon has no terminal to ask in. Handing it over reported "started"
    # and then failed where nobody could see it.
    try:
        written = run_wizard(config_path=platform.paths.config_file)
    except (KeyboardInterrupt, EOFError):
        typer.echo(
            "\nEnrollment stopped; nothing was written. It needs a terminal where you "
            "can press Enter.",
            err=True,
        )
        raise typer.Exit(1) from None
    except PermissionError:
        raise
    except Exception as exc:  # noqa: BLE001 — no microphone, no PortAudio, ...
        raise _microphone_failed("Enrollment failed", exc) from None
    if not written:
        raise typer.Exit(1)
    if platform.lifecycle.is_running():
        typer.echo("Apply it:  yazses restart")


@app.command(
    name="enroll-voice",
    rich_help_panel=_SETUP,
    epilog=_examples("yazses enroll-voice    record a sample → save your speaker voiceprint"),
)
def enroll_voice() -> None:
    """Record a short voiceprint so YazSes can recognise your voice.

    Records a short sample of your voice, computes a speaker embedding, and stores
    it encrypted on this machine (never leaves the machine). Requires
    `[voiceprint] enabled = true` and the speaker-embedding library of your
    `[voiceprint] backend`; when either is missing this command says exactly what
    to run for your install. Run once; re-run to re-enroll.
    """
    from yazses.config import load_config
    from yazses.learning.crypto import Cipher, load_or_create_key
    from yazses.system.miclevel import record
    from yazses.voiceprint.enroll import enroll as do_enroll
    from yazses.voiceprint.factory import build_embedder, unavailable_message
    from yazses.voiceprint.store import save_voiceprint

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    embedder = build_embedder(cfg.voiceprint)
    if embedder is None:
        typer.echo(
            "Voiceprint unavailable. " + unavailable_message(cfg.voiceprint, cfg),
            err=True,
        )
        raise typer.Exit(1)

    # Before recording: with the key missing there is nowhere to save the result.
    with _explaining_a_damaged_corpus():
        cipher = Cipher(
            load_or_create_key(platform.paths.data_dir, cfg.meeting.participants_dir)
        )

    secs = cfg.voiceprint.enroll_seconds
    typer.echo(f"Recording {secs:.0f}s — speak normally now...")
    try:
        emb = do_enroll(record, embedder, seconds=secs, sample_rate=cfg.audio.sample_rate)
    except Exception as exc:  # noqa: BLE001 — recording or the embedding model
        raise _microphone_failed("Could not record a voiceprint", exc) from None
    save_voiceprint(emb, platform.paths.data_dir / "voiceprint.enc", cipher)
    typer.echo("Voiceprint saved (encrypted). Restart the daemon to use it:")
    typer.echo("  yazses restart")


facegesture_app = typer.Typer(
    name="facegesture",
    help="Face-gesture switch — capture your relaxed face so the gesture is judged against it.",
)
app.add_typer(facegesture_app, rich_help_panel=_SETUP)


@facegesture_app.command(
    "calibrate",
    epilog=_examples(
        "yazses facegesture calibrate    capture your relaxed face for the configured gesture",
        "yazses facegesture calibrate --gesture brow_raise --seconds 6",
        "yazses facegesture calibrate --active    also capture your deliberate gesture",
        "yazses facegesture calibrate --active --talk    ...and keep the threshold above your speech",
        "yazses facegesture calibrate --skip-rest --talk    add a speech capture to stored levels",
    ),
)
def facegesture_calibrate(
    gesture: str = typer.Option(
        "", "--gesture", help="Gesture to calibrate (default: [facegesture] gesture)."
    ),
    seconds: float = typer.Option(
        4.0, "--seconds", min=1.0, max=60.0, help="How long to watch your relaxed face."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Start without waiting for Enter."),
    active: bool = typer.Option(
        False, "--active",
        help="Also capture your ACTIVE level: a few deliberate holds of the gesture. "
        "Needed when your resting level is near zero and the default thresholds never fire.",
    ),
    talk: bool = typer.Option(
        False, "--talk",
        help="Also capture your TALK level: speak normally so the derived hold threshold "
        "stays above it. Needs an active level (from this run or stored).",
    ),
    skip_rest: bool = typer.Option(
        False, "--skip-rest",
        help="Reuse the stored resting baseline; capture only --active and/or --talk.",
    ),
    holds: int = typer.Option(3, "--holds", min=1, max=10, help="Deliberate holds for --active."),
    hold_seconds: float = typer.Option(
        2.0, "--hold-seconds", min=0.5, max=10.0, help="Seconds each --active hold is measured."
    ),
    talk_seconds: float = typer.Option(
        8.0, "--talk-seconds", min=2.0, max=60.0, help="Seconds of speech for --talk."
    ),
) -> None:
    """Capture your neutral (relaxed) face as the baseline for a face gesture.

    Watches the webcam for a few seconds while you keep your face relaxed, and stores
    only the derived resting level and its spread -- never a frame (ADR-011). Turn the
    baseline on with `[facegesture] use_baseline = true`, then `yazses restart`. Re-run to
    recalibrate; `yazses facegesture reset` forgets it. With no extra flag this recommends
    no threshold: it only changes what the existing thresholds are measured against.

    Add `--active` for a guided second step: hold the gesture on purpose a few times and
    your own ACTIVE level is stored beside the baseline (`--talk` adds a speech capture).
    The hold/release thresholds are then derived BETWEEN your rest and active levels --
    and above your speech -- when `[facegesture] use_active_levels = true`. If rest and
    active (or speech) cannot be separated by a margin, nothing is derived and the
    reason is printed; no threshold is ever guessed.
    """
    from dataclasses import replace

    from yazses.config import load_config
    from yazses.facegesture.backend import FaceGestureBackend
    from yazses.facegesture.calibration import (
        baseline_path,
        calibrate,
        load_baselines,
        save_baseline,
    )
    from yazses.facegesture.detector import gesture_names
    from yazses.facegesture.levels import (
        ACTIVE,
        LEAD_IN_S,
        TALK,
        GestureLevels,
        derive_thresholds,
        levels_path,
        load_levels,
        save_level,
        summarise_level,
    )

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    _apply_saved_camera(cfg)
    face_cfg = cfg.facegesture
    if gesture:
        wanted = gesture.strip().lower()
        if wanted not in gesture_names():
            typer.echo(f"Unknown gesture {gesture!r}. Valid: {', '.join(gesture_names())}.", err=True)
            raise typer.Exit(1)
        face_cfg = replace(face_cfg, gesture=wanted)

    guided = active or talk
    stored_rest = None
    stored = GestureLevels()
    if guided or skip_rest:
        name = (face_cfg.gesture or "").strip().lower()
        stored_rest = load_baselines(baseline_path(platform.paths.data_dir)).get(name)
        stored = load_levels(levels_path(platform.paths.data_dir)).get(name, GestureLevels())
        if skip_rest and not guided:
            typer.echo("--skip-rest needs --active and/or --talk (there is nothing else to capture).", err=True)
            raise typer.Exit(1)
        if skip_rest and stored_rest is None:
            typer.echo(
                f"--skip-rest needs a stored resting baseline for {name}; run "
                "`yazses facegesture calibrate` first.", err=True,
            )
            raise typer.Exit(1)
        if talk and not active and stored.active is None:
            typer.echo(
                f"--talk needs an active level for {name} to keep the threshold below; "
                "add --active.", err=True,
            )
            raise typer.Exit(1)

    _camera_guard("facegesture calibrate")
    backend = FaceGestureBackend(face_cfg)
    landmarker = backend._build_landmarker()
    if landmarker is None:
        typer.echo(
            "The face model is unavailable (mediapipe missing or the model could not load).\n"
            "  Try:  yazses features enable facegesture",
            err=True,
        )
        raise typer.Exit(1)
    cap, cv2 = backend._open_camera()
    if cap is None:
        if hasattr(landmarker, "close"):
            landmarker.close()
        typer.echo(_camera_open_failed("facegesture calibrate"), err=True)
        raise typer.Exit(1)

    floor = getattr(face_cfg, "confidence_floor", 0.0)
    level_why = {
        "no_frames": "no frames were captured",
        "no_reading": "no frame had a face with a readable score -- improve lighting / framing",
        "low_confidence": "every frame was below [facegesture] confidence_floor",
        "too_few_samples": "too few usable frames -- improve lighting / framing, or capture for longer",
    }
    fresh_active = fresh_talk = None
    rest = stored_rest
    try:
        try:
            import mediapipe as mp  # noqa: PLC0415 - optional dependency
        except ImportError:  # the landmarker above only exists when this imports
            mp = None

        if not skip_rest:
            if not yes:
                typer.prompt(
                    f"Relax your face and look at the screen, then press Enter ({seconds:.0f}s capture)",
                    default="", show_default=False,
                )
            readings = backend.collect_readings(landmarker, cap, cv2, mp, seconds)
            result = calibrate(backend._gesture, readings, confidence_floor=floor)
            if result.baseline is None:
                why = {
                    "too_few_samples": (
                        f"only {result.kept} usable frame(s) "
                        f"({result.dropped_no_reading} without a face, "
                        f"{result.dropped_low_confidence} below the confidence floor) — "
                        "improve lighting / framing, or capture for longer"
                    ),
                    "no_headroom": (
                        "your relaxed face already scores near the top of the range for this "
                        "gesture, so there is no room to detect a deliberate one — try another gesture"
                    ),
                }.get(result.reason, result.reason)
                typer.echo(f"Calibration failed: {why}.", err=True)
                raise typer.Exit(1)
            rest = result.baseline
            path = save_baseline(baseline_path(platform.paths.data_dir), rest)
            typer.echo(
                f"Baseline for {rest.gesture}: resting level {rest.level:.2f} "
                f"(spread {rest.spread:.3f}, {result.kept} frames) -> {path}"
            )
            if not rest.separable_from(face_cfg.hold_threshold):
                typer.echo(
                    f"  Warning: your relaxed face wobbles enough to reach hold_threshold = "
                    f"{face_cfg.hold_threshold}; raise it or recalibrate.",
                    err=True,
                )

        if active:
            held: list = []
            for i in range(1, holds + 1):
                if not yes:
                    typer.prompt(
                        f"Hold {i}/{holds}: press Enter, then make the gesture ON PURPOSE and "
                        "keep holding it until told to relax",
                        default="", show_default=False,
                    )
                typer.echo("  Make the gesture now and hold it ...")
                backend.collect_readings(landmarker, cap, cv2, mp, LEAD_IN_S)  # ramp-up, discarded
                held += backend.collect_readings(landmarker, cap, cv2, mp, hold_seconds)
                typer.echo("  Relax.")
            summary = summarise_level(backend._gesture, ACTIVE, held, confidence_floor=floor)
            if summary.capture is None:
                typer.echo(
                    f"Active capture failed: {level_why.get(summary.reason, summary.reason)} "
                    f"({summary.kept} usable of {summary.total} frames).", err=True,
                )
                raise typer.Exit(1)
            fresh_active = summary.capture
            typer.echo(
                f"Active level for {backend._gesture}: {fresh_active.level:.2f} "
                f"(peak {fresh_active.peak:.2f}, {summary.kept} frames)"
            )

        if talk:
            if not yes:
                typer.prompt(
                    f"Speak normally (read something aloud), then press Enter ({talk_seconds:.0f}s capture)",
                    default="", show_default=False,
                )
            spoken = backend.collect_readings(landmarker, cap, cv2, mp, talk_seconds)
            summary = summarise_level(backend._gesture, TALK, spoken, confidence_floor=floor)
            if summary.capture is None:
                typer.echo(
                    f"Talk capture failed: {level_why.get(summary.reason, summary.reason)} "
                    f"({summary.kept} usable of {summary.total} frames).", err=True,
                )
                raise typer.Exit(1)
            fresh_talk = summary.capture
            typer.echo(
                f"Talk level for {backend._gesture}: highest {fresh_talk.level:.2f} "
                f"({summary.kept} frames)"
            )
    finally:
        cap.release()
        if hasattr(landmarker, "close"):
            landmarker.close()

    if rest is not None:
        # A relaxed face that scores at or above the release threshold fires once and never lets
        # go -- an open microphone. Said now, with the numbers, while the person is still here.
        from yazses.facegesture.restcheck import assess_release, format_findings

        for line in format_findings(assess_release(
            rest.gesture,
            face_cfg.hold_threshold,
            face_cfg.release_threshold,
            rest=rest,
            use_baseline=face_cfg.use_baseline,
            levels=(
                load_levels(levels_path(platform.paths.data_dir)).get(rest.gesture)
                if face_cfg.use_active_levels else None
            ),
            use_active_levels=face_cfg.use_active_levels,
            hold_fraction=face_cfg.active_hold_fraction,
            release_fraction=face_cfg.active_release_fraction,
        )):
            typer.echo(f"  Warning: {line}", err=True)

    if not guided:
        typer.echo("Enable it with `[facegesture] use_baseline = true`, then `yazses restart`.")
        return

    derivation = derive_thresholds(
        rest,
        fresh_active or stored.active,
        fresh_talk or stored.talk,
        hold_fraction=face_cfg.active_hold_fraction,
        release_fraction=face_cfg.active_release_fraction,
    )
    if not derivation.ok:
        typer.echo(f"Cannot derive thresholds: {derivation.detail}.", err=True)
        typer.echo(
            "  The resting baseline was kept; the active/talk levels from this run were NOT saved.",
            err=True,
        )
        raise typer.Exit(1)
    lpath = levels_path(platform.paths.data_dir)
    for fresh in (fresh_active, fresh_talk):
        if fresh is not None:
            save_level(lpath, fresh)
    typer.echo(f"Derived: {derivation.detail}.")
    typer.echo(
        "Enable it with `[facegesture] use_active_levels = true`, then `yazses restart`. "
        "This derives thresholds from your own captures; it does not recommend any."
    )


@facegesture_app.command(
    "reset",
    epilog=_examples("yazses facegesture reset    forget every stored baseline and level"),
)
def facegesture_reset(
    gesture: str = typer.Option("", "--gesture", help="Forget only this gesture's baseline."),
) -> None:
    """Forget the stored neutral baseline(s) and active/talk levels; back to configured thresholds."""
    from yazses.facegesture.calibration import baseline_path, reset_baseline
    from yazses.facegesture.levels import levels_path, reset_levels

    platform = get_platform()
    which = gesture.strip().lower() or None
    removed = reset_baseline(baseline_path(platform.paths.data_dir), which)
    removed_levels = reset_levels(levels_path(platform.paths.data_dir), which)
    if removed and removed_levels:
        typer.echo("Baseline and active/talk levels forgotten.")
    elif removed:
        typer.echo("Baseline forgotten.")
    elif removed_levels:
        typer.echo("Active/talk levels forgotten.")
    else:
        typer.echo("No stored baseline to forget.")


@facegesture_app.command(
    "status",
    epilog=_examples(
        "yazses facegesture status    what select / confirm / cancel last did, and why not"
    ),
)
def facegesture_status() -> None:
    """Show what the face switch's select, confirm and cancel gestures last did.

    Each bound action reports its newest outcome: done, refused with the reason (for example the
    Head-Pointer is paused), or a no-op because nothing was waiting for a confirmation. Words,
    counts and ages only -- never a score or a frame. Reads the running daemon.
    """
    from yazses.facegesture.actions import line_from_row

    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("facegesture", action="status")
    if not isinstance(result, dict) or not result.get("ok"):
        reason = result.get("reason") if isinstance(result, dict) else None
        typer.echo(f"Face switch: {reason or 'failed'}", err=True)
        raise typer.Exit(1)
    if not result.get("active"):
        typer.echo(f"Face switch is not running: {result.get('reason') or 'turned off'}")
        return
    rows = result.get("actions")
    rows = rows if isinstance(rows, list) else []
    if not rows:
        typer.echo("No select, confirm or cancel gesture is bound.")
        typer.echo("Bind one with a [[facegesture.switches]] entry (see docs/configuration.md).")
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        typer.echo(line_from_row(row))
        counts = (
            f"done {row.get('done', 0)}, refused {row.get('refused', 0)}, "
            f"nothing to do {row.get('noop', 0)}"
        )
        age = row.get("age_s")
        suffix = f", last {age:g} s ago" if isinstance(age, (int, float)) else ""
        typer.echo(f"    {counts}{suffix}")


camera_app = typer.Typer(
    name="camera",
    help="Switch the camera on or off for every camera feature at once, without restarting.",
)
app.add_typer(camera_app, rich_help_panel=_SETUP)


#: Seconds the CLI waits for `camera on|off|use`; the IPC default (2 s) is too short.
_CAMERA_SWITCH_WAIT_S = 15.0


def _camera_call(action: str, **params: object) -> dict:
    """Ask the running daemon for a camera `action`; exits with a hint when it cannot."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    # A switch waits for the device to be released and reopened (the face loop alone
    # may take 2 s to let go), so on/off/use get a longer wait than the 2 s default.
    if action in ("on", "off", "use"):
        params["wait_s"] = _CAMERA_SWITCH_WAIT_S
    try:
        result = client.call("camera", action=action, **params)
    except IpcTimeoutError:
        typer.echo(
            "The daemon is still switching the camera and did not answer in time. "
            "It is running; check the result with: yazses camera status",
            err=True,
        )
        raise typer.Exit(1)
    except IpcUntrustedError:
        raise
    except IpcUnreachableError:
        typer.echo("Daemon is not running. Start it with: yazses start", err=True)
        raise typer.Exit(1)
    except IpcCallError as exc:
        typer.echo(
            f"The running daemon could not do that ({exc}). It may be an older version "
            "without the camera switch; restart it with: yazses restart",
            err=True,
        )
        raise typer.Exit(1)
    if not isinstance(result, dict) or not result.get("ok"):
        reason = result.get("reason") if isinstance(result, dict) else None
        typer.echo(f"Camera: {reason or 'failed'}", err=True)
        if isinstance(result, dict) and result.get("problem") == "ambiguous":
            typer.echo("Use the index or the /dev/v4l/by-id path to pick one.", err=True)
        raise typer.Exit(1)
    return result


def _saved_camera_index() -> int:
    """The ``[camera] index`` in the config file (-1 when no camera is saved)."""
    from yazses.config import load_config

    return load_config(get_platform().paths.config_file).camera.index


def _echo_camera(result: dict) -> None:
    on = result.get("state") == "on"
    holders = [str(h) for h in (result.get("holders") or [])]
    consumers = result.get("consumers") or []
    covered = result.get("covered") or []
    typer.echo(f"Camera: {'ON' if on else 'OFF'}")
    active = result.get("active")
    if isinstance(active, dict):
        label = active.get("name") or "unnamed"
        line = f"Using: {label} (index {active.get('index')})"
        # Only a camera that differs from the one saved in [camera] is "not saved" (#924).
        # The daemon marks what it found at start: a saved camera may have a new index.
        if active.get("fallback"):
            line += ", not the saved camera"
        elif not active.get("saved") and active.get("index") != _saved_camera_index():
            line += ", chosen with `yazses camera use`; not saved"
        typer.echo(line)
    for note in result.get("notes") or []:
        typer.echo(str(note))
    if not consumers:
        typer.echo("No camera feature is running, so nothing holds the camera.")
    elif holders:
        typer.echo(f"Held by: {', '.join(holders)}")
    elif not covered:
        typer.echo("YazSes is not holding the camera.")
    unreadable = result.get("unreadable") or []
    for index in covered:
        if index in unreadable:
            typer.echo(
                f"Camera {index} looked covered and now cannot be checked: it is not "
                "readable (unplugged, or in use by another application). YazSes keeps it "
                "released and keeps checking. Check now: yazses camera on"
            )
            continue
        typer.echo(
            f"Camera {index} looks covered: YazSes released it and resumes when it is "
            "uncovered. Check now: yazses camera on"
        )
    failures = result.get("failures") or {}
    for name, reason in failures.items():
        typer.echo(f"  {name}: could not reopen the camera -- {reason}")
    if on and failures:
        typer.echo("If another app is using the camera, close it, then retry: yazses camera on")
    if on and holders:
        typer.echo("Before a video call: yazses camera off")
    elif not on:
        typer.echo("Voice dictation is unaffected. Turn it back on with: yazses camera on")


def _camera_guard(feature: str) -> None:
    """Refuse to open the camera ourselves while a running daemon holds it (#924).

    A webcam is exclusive, so a calibration that opens its own capture would fail with a
    bare "could not open the camera". Ask the daemon first: when it holds the device, say
    so and how to hand it over; when the switch is OFF, say that too (the open can still
    work, but the user switched it off on purpose). A daemon that is not running, or too
    old to know the `camera` method, changes nothing.
    """
    platform = get_platform()
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        result = client.call("camera", action="status")
    except Exception:  # noqa: BLE001 - no daemon (or an old one) is simply "nothing holds it"
        return
    if not isinstance(result, dict) or not result.get("ok"):
        return
    holders = [str(h) for h in (result.get("holders") or [])]
    if holders:
        typer.echo(
            f"The running daemon holds the camera ({', '.join(holders)}), so {feature} "
            "cannot open it.\n"
            "  Release it:  yazses camera off\n"
            f"  Run {feature} again, then give it back:  yazses camera on",
            err=True,
        )
        raise typer.Exit(1)
    if result.get("state") == "off":
        typer.echo(
            "Note: the camera is switched OFF for the running daemon (yazses camera off). "
            f"{feature} opens the camera itself; turn the daemon's features back on "
            "afterwards with: yazses camera on",
            err=True,
        )


def _camera_open_failed(feature: str) -> str:
    """The message for a camera that would not open, with the switch guidance appended."""
    return (
        f"Could not open the camera for {feature} (in use, or no permission).\n"
        "  If YazSes is running, free it first:  yazses camera off  (then  yazses camera on)"
    )


def _camera_save(target: str) -> None:
    """Write the chosen camera to ``[camera]`` and the three legacy keys, atomically (#924).

    Resolves ``target`` against the cameras the OS lists and writes nothing for a camera
    that is not there, or that two cameras share a name with, so what is saved is always
    something that was seen.
    """
    from yazses.perception.devices import default_enumerator, resolve_camera, stable_handle
    from yazses.system.configedit import ConfigChange, set_config_keys_atomic

    devices = default_enumerator()()
    resolution = resolve_camera(devices, target)
    dev = resolution.device
    if dev is None:
        typer.echo(f"Camera: {resolution.message()}", err=True)
        raise typer.Exit(1)
    stable = stable_handle(dev)
    changes = [ConfigChange("camera", "device", stable), ConfigChange("camera", "index", dev.index)]
    changes += [ConfigChange(sec, "camera_index", dev.index)
                for sec in ("gaze", "facegesture", "perception")]
    paths = get_platform().paths
    _require_readable_config(paths.config_file)
    set_config_keys_atomic(paths.config_file, changes)
    typer.echo(f"Saved camera {dev.name!r} (index {dev.index}) to the config file.")
    if stable == dev.name and sum(1 for d in devices if d.name == dev.name) > 1:
        typer.echo(
            "Two cameras share this name and this one has no /dev/v4l/by-id path, so it "
            f"cannot be told apart after a restart: index {dev.index} will be used.",
            err=True,
        )
    from yazses.gaze.store import calibration_path

    data_dir = getattr(paths, "data_dir", None)
    if data_dir is not None:
        _camera_save_calibration_notice(data_dir, calibration_path(data_dir).exists())


def _camera_save_calibration_notice(data_dir, calibrated: bool) -> None:
    """What `camera use --save` does to the gaze calibration, and what it says (#924)."""
    from yazses.gaze.camera_binding import (
        cameras_listable,
        holds_index_only_calibration,
        refuse_legacy_calibration,
    )

    # A calibration that names only an index cannot say which camera made it, so a camera
    # saved now does not inherit it. It is kept, not deleted. Where cameras cannot be
    # listed every calibration names an index, and the index goes on deciding.
    if holds_index_only_calibration(data_dir):
        if not cameras_listable():
            typer.echo(
                "This system cannot list cameras without opening them, so the gaze "
                "calibration is applied by camera index. If it was not made on this "
                "camera, run `yazses gaze calibrate` after `yazses restart`."
            )
        elif refuse_legacy_calibration(data_dir):
            typer.echo(
                "The gaze calibration was made before cameras were identified, so it is not "
                "used for the saved camera. Run `yazses gaze calibrate` after "
                "`yazses restart`."
            )
        else:
            typer.echo(
                "The gaze calibration does not say which camera made it, and that could not "
                "be recorded, so it may still be used for the saved camera. Run "
                "`yazses gaze calibrate` after `yazses restart`.",
                err=True,
            )
    elif calibrated:
        typer.echo(
            "A gaze calibration belongs to the camera it was made on. If that was not "
            "this one, run `yazses gaze calibrate` after `yazses restart`."
        )


def _apply_saved_camera(cfg):
    """Point *cfg* at the camera saved in ``[camera] device``, as the daemon does (#924)."""
    from yazses.perception.saved import use_saved_camera

    saved = use_saved_camera(cfg)
    if saved is not None and saved.note():
        typer.echo(f"Camera: {saved.note()}", err=True)
    return saved


def _gaze_calibration_camera(cfg, data_dir, saved, *, new: bool = False):
    """The daemon's verdict on the calibration's camera (#924); *new* is for one being made."""
    from yazses.gaze.camera_binding import judge_calibration_camera

    stored = ""
    if not new:
        from yazses.gaze.store import load_calibration_record

        record = load_calibration_record(data_dir)
        if record is not None and record.context is not None:
            stored = record.context.camera_id
    return judge_calibration_camera(
        cfg.gaze.camera_index, saved=saved, stored=stored, data_dir=data_dir
    )


def _gaze_camera_id(cfg, data_dir, saved, *, new: bool = False) -> str:
    """The camera half of the calibration context; *new* is for a calibration being made."""
    return _gaze_calibration_camera(cfg, data_dir, saved, new=new).camera_id


def _camera_clear() -> None:
    """Forget the saved camera: ``[camera]`` back to unchosen, the three legacy keys back to 0."""
    from yazses.system.configedit import ConfigChange, set_config_keys_atomic

    changes = [ConfigChange("camera", "device", ""), ConfigChange("camera", "index", -1)]
    changes += [ConfigChange(sec, "camera_index", 0) for sec in ("gaze", "facegesture", "perception")]
    config_file = get_platform().paths.config_file
    _require_readable_config(config_file)
    set_config_keys_atomic(config_file, changes)
    typer.echo("Cleared the saved camera. Each camera feature uses its own camera_index again "
               "(reset to 0 in [gaze], [facegesture] and [perception]). Applies at the next start.")


@camera_app.command(
    "status",
    epilog=_examples("yazses camera status    is the camera on, and which features hold it"),
)
def camera_status() -> None:
    """Show whether the camera is on or looks covered, and which YazSes features hold it."""
    _echo_camera(_camera_call("status"))


@camera_app.command(
    "list",
    epilog=_examples("yazses camera list    every camera with its index and stable path"),
)
def camera_list() -> None:
    """List the cameras this computer has, with the name and path `camera use` accepts."""
    from yazses.perception.devices import CameraDevice, default_enumerator, format_devices

    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    devices: list[CameraDevice] = []
    active = None
    try:
        reply = client.call("camera", action="list")
        if isinstance(reply, dict) and reply.get("ok"):
            for row in reply.get("devices") or []:
                devices.append(CameraDevice(
                    int(row["index"]), str(row["name"]), tuple(row.get("paths") or ())
                ))
            active = reply.get("active")
        else:
            raise IpcUnreachableError("no usable reply")
    except (IpcUnreachableError, KeyError, TypeError, ValueError):
        # No daemon: list locally. (Without a device listing this opens each index
        # briefly, which is harmless while nothing of ours holds the camera.)
        devices = default_enumerator()()
    typer.echo(format_devices(devices))
    if isinstance(active, dict):
        typer.echo(f"Using: {active.get('name') or 'unnamed'} (index {active.get('index')})")
    if devices:
        typer.echo("Pick one with: yazses camera use <name-or-path>")


@camera_app.command(
    "use",
    epilog=_examples(
        "yazses camera use 'Logitech C920'    switch every camera feature to that camera, now",
        "yazses camera use /dev/v4l/by-id/usb-...-video-index0    the stable path from `camera list`",
    ),
)
def camera_use(
    target: str = typer.Argument("", help="Camera name (or part of it), index, or /dev/v4l/by-id path"),
    save: bool = typer.Option(
        False, "--save",
        help="Also remember the choice in the config file ([camera]), so it applies after a restart.",
    ),
    clear: bool = typer.Option(
        False, "--clear", help="Forget the saved choice; each feature uses its own camera_index again.",
    ),
) -> None:
    """Switch every camera feature to another camera without restarting. Add --save to keep it."""
    if clear:
        _camera_clear()
        return
    if not target.strip():
        typer.echo("Give a camera name, index or path (or --clear). See: yazses camera list", err=True)
        raise typer.Exit(2)
    if save:
        _camera_save(target)
        try:
            _echo_camera(_camera_call("use", target=target))
        except typer.Exit:
            typer.echo("Saved. The daemon was not switched live; it applies at the next start.")
        return
    _echo_camera(_camera_call("use", target=target))


@camera_app.command(
    "on",
    epilog=_examples("yazses camera on    let the enabled camera features have the camera back"),
)
def camera_on() -> None:
    """Switch the camera on: every enabled camera feature reopens the device."""
    _echo_camera(_camera_call("on"))


@camera_app.command(
    "off",
    epilog=_examples("yazses camera off    release the camera before a video call"),
)
def camera_off() -> None:
    """Switch the camera off: every camera feature releases the device. Dictation keeps working."""
    _echo_camera(_camera_call("off"))


gaze_app = typer.Typer(name="gaze", help="Aim dictation with your gaze — type into whichever pane you look at.")
app.add_typer(gaze_app, rich_help_panel=_SETUP)


@gaze_app.command(
    "calibrate",
    epilog=_examples("yazses gaze calibrate    fit the webcam gaze → screen-zone mapping (look at each point)"),
)
def gaze_calibrate(
    no_install: bool = typer.Option(
        False, "--no-install", help="Don't auto-install the gaze deps (mediapipe, opencv)."
    ),
) -> None:
    """Calibrate the webcam so your gaze maps to screen zones.

    Requires `[gaze] enabled = true` (`yazses features enable gaze --force`) and an
    X11 session with `xdotool`. The webcam
    gaze deps (mediapipe + opencv) are installed automatically on first run into
    the running environment (skip with --no-install). You look at each on-screen
    point in turn; the fitted map is saved so the daemon can route dictation to
    the pane you look at (set `[gaze] route_dictation`).
    """
    import importlib

    from yazses.config import load_config
    from yazses.gaze.calibrate import (
        calibration_blocker,
        collect_samples,
        default_targets,
        fit_calibration,
        targets_on_displays,
    )
    from yazses.gaze.desktop import build_desktop, unavailable_reason
    from yazses.gaze.display import build_topology_provider, current_context
    from yazses.gaze.factory import build_gaze
    from yazses.gaze.store import save_calibration
    from yazses.gaze.topology import settle_context
    from yazses.system.features import find_feature

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)

    # Ask the free questions first. Both are answerable without fetching anything -- one
    # is a config flag, the other an `xdotool` probe -- and asking them *after* the
    # install is how this command came to download ~219 MB on a default install and then
    # refuse, and to download the same 219 MB on Wayland, where nothing can make it work.
    desktop = build_desktop()
    blocked = calibration_blocker(
        enabled=cfg.gaze.enabled,
        desktop_ok=desktop is not None,
        desktop_reason=unavailable_reason() if desktop is None else "",
    )
    if blocked is not None:
        typer.echo(blocked, err=True)
        raise typer.Exit(1)

    _camera_guard("gaze calibrate")
    saved = _apply_saved_camera(cfg)

    # Auto-install the webcam gaze deps on first run (same path as
    # `yazses features enable gaze`), so calibration is turnkey.
    feat = find_feature(cfg, "gaze")
    if feat is not None:
        _install_feature_deps(feat, skip=no_install)
        importlib.invalidate_caches()  # let build_gaze import the freshly-installed deps

    backend = build_gaze(cfg.gaze)
    if backend is None:
        # Reaching here now means the dependencies themselves -- the one case an
        # install can repair, and the only one left after the checks above.
        typer.echo(
            "The webcam gaze deps are still unavailable after the install step.\n"
            "  Try:  yazses features enable gaze --force",
            err=True,
        )
        raise typer.Exit(1)
    assert desktop is not None  # calibration_blocker refused a None desktop above

    width, height = desktop.screen_size()
    # Read the layout NOW, before any sample is taken (ADR-v2-149): the wizard runs for
    # minutes, and the context stored with the map must be the one the samples were
    # measured on, not whatever the desktop looks like when the last prompt is answered.
    provider = build_topology_provider()
    from yazses.gaze.camera_binding import listed_camera

    camera = listed_camera(cfg.gaze.camera_index)
    camera_id = _gaze_camera_id(cfg, platform.paths.data_dir, saved, new=True)
    started = current_context(camera_id=camera_id, provider=provider)
    # Targets must be on a screen. With a known layout they are placed on the real
    # displays (a union of unequal monitors has corners with no pixels in them); with an
    # unknown one the desktop's reported size is all there is, exactly as before.
    targets = targets_on_displays(started.topology, cfg.gaze.calibration_points) or default_targets(
        width, height, cfg.gaze.calibration_points
    )
    typer.echo(
        f"Gaze backend '{backend.name}' ready — {len(targets)} points on a "
        f"{width}x{height} screen.\nLook at each point and press Enter (hold your gaze steady).\n"
    )

    def before_point(label: str, xy: tuple[int, int]) -> None:
        typer.prompt(
            f"  Look at the {label} of your screen {xy}, then press Enter",
            default="", show_default=False,
        )

    try:
        samples = collect_samples(backend, targets, before_point)
    finally:
        backend.close()

    if len(samples) < 3:
        typer.echo(
            f"Only {len(samples)} point(s) captured a face — need at least 3. "
            "Improve lighting / camera framing and retry.",
            err=True,
        )
        if not samples:
            typer.echo(
                "  If the camera would not open: " + _camera_open_failed("gaze calibrate").split("\n", 1)[1].strip(),
                err=True,
            )
        raise typer.Exit(1)

    try:
        cal = fit_calibration(samples)
    except ValueError as exc:
        # Degenerate (gaze never moved / moved along one line) or non-finite samples:
        # fitting them would save a map that sends every gaze to one point or line.
        typer.echo(
            f"Calibration failed, nothing was saved: {exc}.\n"
            "  Check the camera sees your eyes clearly, then run `yazses gaze calibrate` again.",
            err=True,
        )
        raise typer.Exit(1) from None
    if listed_camera(cfg.gaze.camera_index) != camera:
        # A replug during the wizard: the samples may be either camera's (#924).
        typer.echo(
            "The camera changed while you were calibrating, so nothing was saved.\n"
            "  Run `yazses gaze calibrate` again with the camera left in place.",
            err=True,
        )
        raise typer.Exit(1)
    # Bind the map to the desktop it was measured on (ADR-v2-149). Without this the
    # coefficients cannot be told apart from ones fitted on a different monitor
    # arrangement, which is the failure that misroutes dictation silently.
    finished = current_context(camera_id=camera_id, provider=provider)
    context, run_check = settle_context(started, finished)
    if run_check.stale:
        # No single layout produced these samples, so no context can honestly be stored
        # with the map. Refuse to save rather than bind it to either layout.
        typer.echo(
            "The screen layout changed while you were calibrating, so nothing was saved: "
            f"{run_check.reason}.\n  Run `yazses gaze calibrate` again once the layout is settled.",
            err=True,
        )
        raise typer.Exit(1)
    path = save_calibration(cal, platform.paths.data_dir, context)
    typer.echo(
        f"\n✓ Calibrated on {len(samples)}/{len(targets)} points → {path}\n"
        "Enable routing with `yazses features enable gaze` (already on if you set "
        "[gaze] route_dictation), then `yazses restart`."
    )


def _gaze_refine_live_line(platform) -> str:
    """What the running daemon's implicit refinement is doing, as one status line (#607).

    One read-only `status` call (``consume_notifications=False``, so no toast is taken off
    the tray's queue). ``""`` when the daemon did not answer or is too old to carry the
    ``gaze_refine`` block: "registered" above is then all that can honestly be said.
    """
    from yazses.gaze.refine_runtime import live_status_from_payload

    lifecycle = getattr(platform, "lifecycle", None)
    try:
        running = bool(lifecycle is not None and lifecycle.is_running())
    except Exception:  # noqa: BLE001 - a lifecycle that cannot answer is "not running"
        running = False
    if not running:
        return ("  - implicit refinement: the daemon is not running, so whether the observer "
                "starts is not known yet")
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        reply = client.call("status", consume_notifications=False)
    except Exception:  # noqa: BLE001 - no answer is "not determined", never a failure
        return ""
    status = live_status_from_payload(reply.get("gaze_refine") if isinstance(reply, dict) else None)
    if status is None:
        return ""
    if status.active:
        return (f"  ✓ implicit refinement: running in the daemon ({status.clicks} clicks seen, "
                f"{status.paired} paired with gaze)")
    return ("  ✗ implicit refinement: dormant in the running daemon -- "
            f"{status.reason or 'no reason was recorded'}")


@gaze_app.command(
    "status",
    epilog=_examples("yazses gaze status    show gaze deps, X11/xdotool, and calibration state"),
)
def gaze_status() -> None:
    """Show whether look-to-pane is ready: deps, desktop backend, calibration."""
    from yazses.config import load_config
    from yazses.gaze.desktop import build_desktop
    from yazses.gaze.display import current_context
    from yazses.gaze.factory import gaze_backend_available
    from yazses.gaze.store import (
        calibration_path,
        calibration_state,
        load_calibration_record,
        rollback_available,
    )
    from yazses.gaze.target_semantics import describe_gaze_target, glance_type_abilities
    from yazses.gaze.topology import Validity

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)

    def mark(ok: bool) -> str:
        return "✓" if ok else "✗"

    enabled = cfg.gaze.enabled
    # Probe deps regardless of the enabled flag so the row means "deps present", not
    # "feature on". Probe, don't build: building the backend loads the landmarker and
    # downloads its model on a cold cache, which a read-only status command must not do.
    deps_ok, _deps_why = gaze_backend_available(cfg.gaze)
    desktop = build_desktop()
    saved = _apply_saved_camera(cfg)
    judged = _gaze_calibration_camera(cfg, platform.paths.data_dir, saved)
    context = current_context(camera_id=judged.camera_id)
    cal, check = calibration_state(platform.paths.data_dir, context)

    typer.echo("Glance-Type (look-to-pane) status:")
    typer.echo(f"  {mark(enabled)} [gaze] enabled = {enabled}")
    typer.echo(f"  {mark(cfg.gaze.route_dictation)} route_dictation = {cfg.gaze.route_dictation}")
    typer.echo(f"  {mark(deps_ok)} gaze backend/deps ({cfg.gaze.backend})")
    typer.echo(f"  {mark(desktop is not None)} X11 desktop backend (xdotool)")
    # #418: say what a gaze target is on THIS session. On Wayland the answer is "none" and
    # the line carries the reason, so the ✗ above is not a missing package to go and fetch.
    target = describe_gaze_target()
    if target.available:
        typer.echo(f"  ✓ gaze target: {target.reason}")
    else:
        typer.echo(f"  ✗ gaze target: none -- {target.reason}")
    if target.capability_summary:
        # The evidence for the line above, one capability at a time; pointer injection is
        # printed as separate so a granted portal permission is not read as a target.
        typer.echo(f"    capabilities: {target.capability_summary}")
    # What that means for the user, one thing they would try per line (#418). The X11
    # "close this" rows depend on two [gaze] flags, so they are read from this config.
    typer.echo(f"  what Glance-Type does on this session ({target.session}):")
    for ability in glance_type_abilities(
        target,
        confirm_destructive=cfg.gaze.confirm_destructive,
        refuse_destructive_fallback=cfg.gaze.refuse_destructive_fallback,
    ):
        typer.echo(f"    {mark(ability.can)} {ability.label}: {ability.outcome}")
    typer.echo(f"  {mark(cal is not None)} calibration ({calibration_path(platform.paths.data_dir)})")
    if cal is None and check.stale:
        # #415: the file is there and damaged -- not the same as never having calibrated.
        typer.echo(f"  ✗ {check.reason}")
    if cal is not None:
        # ADR-v2-149: a map fitted on another monitor arrangement still answers, it
        # just answers wrongly. Say which of the three states this one is in, and why.
        typer.echo(f"  {mark(not check.stale)} calibration matches this desktop "
                   f"[{check.validity.value}] — {check.reason}")
        # The daemon refuses another camera's map even when the layout check cannot
        # tell (#924); say what it will do, not only what the layout says.
        if judged.refusal:
            typer.echo(f"  ✗ camera: {judged.refusal}")
        elif judged.note:
            typer.echo(f"  ! camera: {judged.note}")
        record = load_calibration_record(platform.paths.data_dir)
        if record is not None:
            if record.source == "implicit":
                evidence = record.refinement
                detail = (
                    f"; held-out error {evidence.baseline_error_px:.1f} px → "
                    f"{evidence.candidate_error_px:.1f} px over "
                    f"{evidence.train_samples}+{evidence.holdout_samples} click pairs"
                    if evidence is not None else ""
                )
                typer.echo(
                    f"  ✓ active map: implicitly refined from clicks (saved {record.saved_at}{detail})"
                )
            else:
                typer.echo("  ✓ active map: explicit calibration (the wizard)")
            if rollback_available(platform.paths.data_dir):
                typer.echo(
                    "  ✓ the previous calibration is kept — `yazses gaze rollback` restores it exactly"
                )
        typer.echo(f"  {mark(cfg.gaze_refine.enabled)} [gaze_refine] enabled = {cfg.gaze_refine.enabled}")
        if cfg.gaze_refine.enabled:
            # #607: refinement learns only from clicks, so say whether this session can see
            # one -- the same two attributes `yazses doctor` reads; nothing is opened.
            if getattr(platform, "click_observer_factory", None) is not None:
                typer.echo("  ✓ click observer: registered for this session")
                # Registered is not running: a refused hook or a denied permission is
                # known only to the daemon that tried, so ask it (read-only).
                live_line = _gaze_refine_live_line(platform)
                if live_line:
                    typer.echo(live_line)
            else:
                reason = (getattr(platform, "click_observer_unavailable_reason", None)
                          or "this platform has no click observer yet")
                typer.echo(f"  ✗ click observer: none -- {reason}; implicit refinement stays dormant")
    ready = all((
        enabled,
        cfg.gaze.route_dictation,
        deps_ok,
        desktop is not None,
        cal is not None,
        check.validity is not Validity.STALE,
        not judged.refusal,
        not judged.waiting,
    ))
    if ready:
        typer.echo("\nReady — dictation will land in the window you look at.")
    elif desktop is None:
        # Before every other "Next:": nothing else on this list can make look-to-pane work
        # here, and each of them sends the user to a command that goes on to refuse.
        typer.echo(
            "\nLook-to-pane is dormant on this session; dictation stays in the focused window."
            + (f"\n  Next: {target.remedy}." if not target.available and target.remedy else "")
        )
    elif not enabled:
        # `gaze calibrate` refuses while the feature is off, so naming it here as the
        # alternative would send the user to a command that cannot run yet.
        typer.echo(
            "\nNext: turn it on — `yazses features enable gaze --force` "
            "(this installs the webcam deps too), then `yazses gaze calibrate`."
        )
    elif not deps_ok:
        typer.echo(
            "\nNext: install the webcam deps — `yazses features enable gaze --force` "
            "(or run `yazses gaze calibrate`, which auto-installs them)."
        )
    elif cal is None and desktop is not None:
        typer.echo("\nNext: run `yazses gaze calibrate`.")
    elif check.stale:
        typer.echo(
            "\nGaze routing is off because the calibration no longer matches this desktop.\n"
            "  Next: run `yazses gaze calibrate` again."
        )
    elif judged.refusal:
        typer.echo(
            "\nGaze routing is off because the calibration belongs to another camera.\n"
            "  Next: run `yazses gaze calibrate` on this camera, or reconnect that one."
        )
    elif judged.waiting:
        typer.echo("\nNext: connect the calibrated camera.")


@gaze_app.command(
    "rollback",
    epilog=_examples(
        "yazses gaze rollback    undo the last implicit refinement; restore the previous calibration exactly"
    ),
)
def gaze_rollback() -> None:
    """Undo the last implicit refinement and restore the calibration it replaced.

    The previous calibration file is put back byte for byte (it is kept for exactly this,
    and removed by the next `yazses gaze calibrate`). Restart the daemon afterwards so the
    running process loads it: `yazses restart`.
    """
    from yazses.config import load_config
    from yazses.gaze.store import CalibrationWriteError, rollback_calibration

    platform = get_platform()
    try:
        record = rollback_calibration(platform.paths.data_dir)
    except CalibrationWriteError as exc:
        typer.echo(f"Could not roll back: {exc}", err=True)
        raise typer.Exit(1) from exc
    if record is None:
        typer.echo("Nothing to roll back: no implicit refinement has replaced your calibration.")
        return
    typer.echo(
        "✓ Restored the previous calibration (it was an "
        f"{record.source} one). Run `yazses restart` so the daemon loads it."
    )
    # A restored file is judged exactly like any other on the next start (ADR-v2-149), but
    # saying "restored" and nothing else lets the user restart into a calibration that is
    # refused, and wonder why. Tell them now, with the reason the daemon will log.
    from yazses.gaze.display import current_context
    from yazses.gaze.topology import Validity, check_context

    cfg = load_config(platform.paths.config_file)
    saved = _apply_saved_camera(cfg)
    judged = _gaze_calibration_camera(cfg, platform.paths.data_dir, saved)
    verdict = check_context(record.context, current_context(camera_id=judged.camera_id))
    if judged.refusal:
        # The daemon refuses it whatever the screen layout check can tell (#924).
        typer.echo(f"  But it will not be used: {judged.refusal}", err=True)
        return
    if judged.waiting:
        typer.echo(f"  Note: {judged.note}")
    if verdict.validity is Validity.STALE:
        typer.echo(
            f"  But it will not be used: {verdict.reason}.\n"
            "  Run `yazses gaze calibrate` to measure this setup.",
            err=True,
        )
    elif verdict.validity is Validity.UNVERIFIED:
        typer.echo(f"  Note: it could not be checked against this desktop — {verdict.reason}.")


@gaze_app.command(
    "measure",
    epilog=_examples(
        "yazses gaze measure --camera-class integrated",
        "    check your saved calibration at each target and write a shareable report",
        "yazses gaze measure --camera-class external --glasses glasses --lighting dim --rounds 3 --interval-s 120",
        "    three passes two minutes apart, to see drift; context you choose to volunteer",
        "yazses gaze measure --camera-class integrated --screen-diagonal-in 15.6 --viewing-distance-cm 60",
        "    add the screen size and distance so errors are also reported in degrees",
    ),
)
def gaze_measure(
    camera_class: str = typer.Option(
        ..., "--camera-class", help="integrated | external | virtual. Never guessed."
    ),
    out: Optional[Path] = typer.Option(
        None, "--out", "-o", help="Where to write the report JSON (default: ./yazses-gaze-report.json)."
    ),
    rounds: int = typer.Option(1, "--rounds", min=1, max=20, help="How many validation passes to run."),
    interval_s: float = typer.Option(
        0.0, "--interval-s", min=0.0, help="Seconds to wait between passes (to see drift over time)."
    ),
    per_point: int = typer.Option(8, "--per-point", min=1, max=60, help="Gaze samples averaged per target."),
    block_s: float = typer.Option(300.0, "--block-s", min=1.0, help="Drift bucket length in seconds."),
    study_mode: str = typer.Option(
        "community_qa", "--study-mode", help="community_qa | research. Never inferred."
    ),
    protocol_id: Optional[str] = typer.Option(
        None, "--protocol-id", help="The named, versioned protocol. Required by --study-mode research."
    ),
    camera_label: Optional[str] = typer.Option(
        None, "--camera-label",
        help="A short model name of your choosing, e.g. 'Integrated 720p'. No serial numbers.",
    ),
    glasses: str = typer.Option("not_stated", "--glasses", help="none | glasses | contacts | not_stated."),
    lighting: str = typer.Option(
        "not_stated", "--lighting", help="dim | normal | bright | backlit | not_stated."
    ),
    viewing_distance_cm: Optional[float] = typer.Option(
        None, "--viewing-distance-cm", min=1.0, help="Eyes to screen, in centimetres."
    ),
    screen_diagonal_in: Optional[float] = typer.Option(
        None, "--screen-diagonal-in", min=1.0,
        help="Screen diagonal in inches. With --viewing-distance-cm, errors are also given in degrees.",
    ),
    routing_attempts: Optional[int] = typer.Option(
        None, "--routing-attempts", min=0, help="Dictations you tried to aim with gaze (your own count)."
    ),
    routing_fallbacks: Optional[int] = typer.Option(
        None, "--routing-fallbacks", min=0, help="Of those, how many fell back to the focused window."
    ),
    wrong_target: Optional[int] = typer.Option(
        None, "--wrong-target", min=0, help="Of those, how many you had to correct (landed in the wrong window)."
    ),
) -> None:
    """Measure how well your saved gaze calibration works, and write a report to share.

    You look at each on-screen target in turn, exactly as in `yazses gaze calibrate`, but
    nothing is re-fitted: the saved calibration is checked and the error at each target is
    recorded. Run it again later (or use --rounds) to see how it drifts.

    The report is for issue #104 and holds derived numbers only: error in pixels (and in
    degrees if you give the screen size and distance), the spread of gaze confidence,
    routing counts if you tallied them, error per time block, context you chose to
    state, and a plain statement wherever there is too little data to mean anything. If the
    screen layout changes while you measure, no report is written. It has no field for a frame, a face mesh, a screenshot, anything you typed or
    dictated, a window title or who you are. Nothing is uploaded: it is one JSON file on your
    disk, validated and swept for identifiers *before* it is written. Read it, then attach
    it if you want to.

    Needs the same things as calibration: `[gaze] enabled`, an X11 session with `xdotool`, a
    saved calibration that still matches this desktop, and the daemon not holding the webcam.
    """
    import time
    from datetime import datetime, timezone
    from typing import NoReturn

    from yazses.config import load_config
    from yazses.eyeeval import (
        EyeEvalRunError,
        collect_provenance,
        local_identifiers,
        write_result,
    )
    from yazses.eyeeval.gaze_field import (
        CalibrationFacts,
        Environment,
        Geometry,
        MeasurementSession,
        RoutingCounts,
        build_report,
        collect_validation,
        render_markdown,
        report_problems,
    )
    from yazses.gaze.calibrate import calibration_blocker, default_targets
    from yazses.gaze.desktop import build_desktop, unavailable_reason
    from yazses.gaze.display import current_context
    from yazses.gaze.factory import build_gaze
    from yazses.gaze.store import calibration_state, load_calibration_record

    def fail(message: str) -> NoReturn:
        typer.secho(message, fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if study_mode not in ("community_qa", "research"):
        fail(f"--study-mode {study_mode!r} must be community_qa or research: a person ran this.")
    if study_mode == "research" and not protocol_id:
        fail(
            "--study-mode research requires --protocol-id: a named, versioned protocol the "
            "data was collected under. Changing the label afterwards is not consent (ADR-v2-150)."
        )
    if camera_class not in ("integrated", "external", "virtual"):
        fail(f"--camera-class {camera_class!r} must be integrated, external or virtual.")
    if screen_diagonal_in is not None and viewing_distance_cm is None:
        fail("--screen-diagonal-in needs --viewing-distance-cm too: degrees depend on both.")

    try:
        environment = Environment(
            glasses=glasses, lighting=lighting, viewing_distance_cm=viewing_distance_cm,
            camera_label=camera_label,
        )
        routing = RoutingCounts(
            attempts=routing_attempts, fallback_no_route=routing_fallbacks,
            wrong_target_corrections=wrong_target,
        )
    except ValueError as exc:
        fail(str(exc))

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    target = out or Path("yazses-gaze-report.json")
    if why := _output_refusal(target, platform.paths):
        fail(f"{why} Choose another path with --out.")
    desktop = build_desktop()
    blocked = calibration_blocker(
        enabled=cfg.gaze.enabled,
        desktop_ok=desktop is not None,
        desktop_reason=unavailable_reason() if desktop is None else "",
    )
    if blocked is not None:
        typer.echo(blocked, err=True)
        raise typer.Exit(1)
    assert desktop is not None  # calibration_blocker refused a None desktop above

    saved = _apply_saved_camera(cfg)
    judged = _gaze_calibration_camera(cfg, platform.paths.data_dir, saved)
    camera_id = judged.camera_id
    context = current_context(camera_id=camera_id)
    calibration, check = calibration_state(platform.paths.data_dir, context)
    if calibration is None:
        fail("There is no saved calibration to measure. Run `yazses gaze calibrate` first.")
    if judged.refusal or judged.waiting:
        fail(judged.refusal or judged.note)
    if check.stale:
        fail(
            "The saved calibration no longer matches this desktop, so measuring it would "
            f"measure the wrong thing ({check.reason}). Run `yazses gaze calibrate` again."
        )
    record = load_calibration_record(platform.paths.data_dir)

    backend = build_gaze(cfg.gaze)
    if backend is None:
        fail(
            "The webcam gaze deps are unavailable.\n"
            "  Try:  yazses features enable gaze --force"
        )

    width, height = desktop.screen_size()
    geometry = None
    if screen_diagonal_in is not None and viewing_distance_cm is not None:
        geometry = Geometry(
            screen_diagonal_in=screen_diagonal_in, screen_width_px=width, screen_height_px=height,
            viewing_distance_cm=viewing_distance_cm,
        )

    targets = default_targets(width, height, cfg.gaze.calibration_points)
    session = MeasurementSession(confidence_min=cfg.gaze.confidence_min)
    typer.echo(
        f"Measuring your saved calibration at {len(targets)} points, {rounds} pass(es).\n"
        "Look at each point and press Enter (hold your gaze steady). Nothing is re-fitted.\n"
    )

    def before_point(label: str, xy: tuple[int, int]) -> None:
        typer.prompt(
            f"  Look at the {label} of your screen {xy}, then press Enter",
            default="", show_default=False,
        )

    started = time.monotonic()
    try:
        for index in range(rounds):
            if index and interval_s > 0:
                typer.echo(f"\nPass {index + 1} of {rounds} in {interval_s:g} s ...")
                time.sleep(interval_s)
            collect_validation(
                backend, calibration, targets, before_point, session, time.monotonic,
                per_point=per_point, started_at=started, screen=(width, height),
            )
    finally:
        backend.close()
    session.set_duration(time.monotonic() - started)

    # The layout was read once, at the start. A pass can take minutes (--rounds with
    # --interval-s is meant to), and a monitor plugged in halfway would otherwise be
    # reported as "valid" for numbers measured on two different desktops -- the same
    # mistake the calibration wizard had to stop making (settle_context).
    from yazses.gaze.topology import Validity, settle_context

    _, settled = settle_context(context, current_context(camera_id=camera_id))
    if settled.stale:
        fail(
            "The screen layout changed while you were measuring, so these numbers describe "
            f"two different desktops and no report was written ({settled.reason}). "
            "Run `yazses gaze measure` again."
        )
    topology_validity = check.validity if settled.validity is Validity.VALID else Validity.UNVERIFIED

    saved_at = None
    if record is not None and record.saved_at:
        try:
            saved_at = datetime.fromisoformat(record.saved_at)
        except ValueError:
            saved_at = None
    age_s = None if saved_at is None else max(0.0, (datetime.now(timezone.utc) - saved_at).total_seconds())
    refinement = None if record is None else record.refinement
    facts = CalibrationFacts(
        source="explicit" if record is None else record.source,
        age_s=age_s,
        topology_validity=topology_validity.value,
        implicit_candidate_delta_px=(
            None if refinement is None else refinement.baseline_error_px - refinement.candidate_error_px
        ),
    )

    import dataclasses

    settings = {
        key: value
        for key, value in dataclasses.asdict(cfg.gaze).items()
        if key in ("backend", "calibration_points", "confidence_min", "route_dictation", "deixis")
    }
    doc = build_report(
        provenance=collect_provenance(),
        timestamp=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        session=session,
        calibration=facts,
        study_mode=study_mode,
        camera_class=camera_class,
        backend_name=cfg.gaze.backend,
        settings=settings,
        routing=routing,
        geometry=geometry,
        environment=environment,
        block_s=block_s,
    )
    if study_mode == "research":
        doc["protocol"]["protocol_id"] = protocol_id
    identifiers = local_identifiers()
    problems = report_problems(doc, identifiers)
    if problems:
        fail("The report is not valid, so nothing was written:\n  - " + "\n  - ".join(problems))
    try:
        write_result(doc, target, identifiers=identifiers)
    except EyeEvalRunError as exc:
        fail(str(exc))
    typer.echo(f"\n{render_markdown(doc)}\nWrote {target} — read it before you share it.")


#: Which `[section]` of the config describes each evaluation feature, so a result records
#: the settings that were actually in force. Only these three sections are read -- METRICS.md
#: is explicit that a result must not dump the whole config -- and `runner.safe_settings`
#: then drops anything that is not a flag, a number or an enum-shaped word, which is what
#: keeps `model_path` (an absolute path under the user's home directory) out of the file.
_EYE_EVAL_SECTIONS = {
    "gaze": "gaze",
    "head_pointer": "headpointer",
    "face_switch": "facegesture",
}

#: The task identifiers, spelled for `--help`. Hardcoded because `yazses.eyeeval` must not
#: be imported at CLI module scope (every `yazses status` and every Tab completion would
#: pay for it), and a help string cannot be lazy. `tests/test_cli_eye_eval.py` asserts this
#: matches `tasks.TASK_IDS` exactly, because a hand-written set beside a generated one is
#: the defect, not the documentation.
_EYE_EVAL_TASKS = "gaze_routing_4_pane | head_pointer_generated_targets | face_switch_blocks"


@app.command(
    "eye-eval",
    rich_help_panel=_SETUP,
    epilog=_examples(
        "yazses eye-eval gaze_routing_4_pane --synthetic",
        "    no-camera dry run — proves the pipeline works, measures nothing",
        "yazses eye-eval gaze_routing_4_pane --outcomes trials.json --study-mode community_qa --camera-class integrated",
        "    turn a real run's trial outcomes into a shareable result",
        "yazses eye-eval face_switch_blocks --blocked permission_denied --study-mode community_qa",
        "    a test you could not run is a valid result — record why",
        "yazses eye-eval gaze_routing_4_pane --synthetic -o /tmp/result.json",
        "    choose where the file goes",
    ),
)
def eye_eval(
    task: str = typer.Argument(..., metavar="TASK", help=f"Which task to run: {_EYE_EVAL_TASKS}."),
    out: Optional[Path] = typer.Option(None, "--out", "-o", help="Where to write the result JSON."),
    synthetic: bool = typer.Option(
        False, "--synthetic", help="No-camera dry run: generate the outcomes instead of measuring them."
    ),
    outcomes: Optional[Path] = typer.Option(
        None, "--outcomes", help="A JSON list of per-trial outcomes you recorded during a real run."
    ),
    blocked: Optional[str] = typer.Option(
        None, "--blocked", help="Record a BLOCKED result. One of: not_supported, not_measured, permission_denied, tracking_unavailable, participant_stopped, technical_invalidation."
    ),
    study_mode: Optional[str] = typer.Option(
        None, "--study-mode", help="ci | synthetic | community_qa | research. Never inferred."
    ),
    protocol_id: Optional[str] = typer.Option(
        None, "--protocol-id", help="The named, versioned research protocol. Required by --study-mode research."
    ),
    camera_class: Optional[str] = typer.Option(
        None, "--camera-class", help="integrated | external | virtual | none. Required with --outcomes."
    ),
    perception_backend: str = typer.Option(
        "none", "--perception-backend", help="Which camera perception backend ran, e.g. mediapipe."
    ),
    verdict: Optional[str] = typer.Option(
        None, "--verdict", help="Your own PASS/PARTIAL/FAIL/BLOCKED, overriding the computed one."
    ),
    seed: Optional[int] = typer.Option(
        None, "--seed", help="Task seed. Default: the seed the task fixture records."
    ),
) -> None:
    """Run an eye-control evaluation task and save a privacy-safe result you can inspect.

    Writes one JSON file to your own disk and nothing else. No upload, no network call,
    nothing sent anywhere — read it first, then attach it to an issue if you want to.

    The file carries safe provenance (YazSes and Python version, OS, kernel, CPU model,
    display geometry) and derived counts only. It has no field for your hostname, login
    name, home directory, serial number, window titles or anything a camera saw, and the
    result is validated and swept for those identifiers before it is written — a run that
    would leak produces no file at all.

    `--synthetic` needs no camera and is what CI runs. `--study-mode` is never guessed: a
    public hardware test is `community_qa`, and `research` needs a real protocol ID,
    because relabelling an artifact afterwards is not consent (ADR-v2-150).
    """
    import dataclasses
    import json
    from datetime import datetime, timezone
    from typing import Any, NoReturn

    from yazses.eyeeval import (
        CAMERA_CLASSES,
        MISSING_REASONS,
        STUDY_MODES,
        TASK_FEATURES,
        TASK_IDS,
        VERDICTS,
        EyeEvalRunError,
        build_result,
        check_records,
        check_task,
        collect_provenance,
        generate_task,
        local_identifiers,
        summarize,
        synthetic_records,
        write_result,
    )
    from yazses.eyeeval.runner import describe_missing_reasons

    def fail(message: str) -> NoReturn:
        typer.secho(message, fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    if task not in TASK_IDS:
        fail(f"Unknown task {task!r}. Available tasks:\n  " + "\n  ".join(TASK_IDS))

    chosen = [name for name, on in (("--synthetic", synthetic), ("--outcomes", outcomes is not None),
                                    ("--blocked", blocked is not None)) if on]
    if len(chosen) != 1:
        fail(
            "Choose exactly one of --synthetic, --outcomes or --blocked "
            f"(got {chosen or 'none'}). Each says something different about how the "
            "numbers were produced, and a result has to say which."
        )

    if blocked is not None and blocked not in MISSING_REASONS:
        fail(f"--blocked {blocked!r} is not a recognised reason. Use one of: {describe_missing_reasons()}.")

    mode = study_mode or ("synthetic" if synthetic else "")
    if not mode:
        fail(
            "--study-mode is required and is never inferred. A public hardware test is "
            "`community_qa`; `research` additionally needs --protocol-id (ADR-v2-150)."
        )
    if mode not in STUDY_MODES:
        fail(f"--study-mode {mode!r} is not one of {', '.join(STUDY_MODES)}.")
    if synthetic and mode in ("community_qa", "research"):
        fail(
            f"--synthetic cannot be {mode!r}: no person performed the task and no camera "
            "was opened. Use `ci` or `synthetic`."
        )
    if outcomes is not None and mode in ("ci", "synthetic"):
        fail(
            f"--outcomes cannot be {mode!r}: a person ran those trials on real hardware. "
            "Use `community_qa`, or `research` with --protocol-id."
        )
    if mode == "research" and not protocol_id:
        fail(
            "--study-mode research requires --protocol-id: a named, versioned protocol the "
            "data was collected under. Changing the label afterwards is not consent "
            "(ADR-v2-150 Rule 2)."
        )
    if verdict is not None and verdict.upper() not in VERDICTS:
        fail(f"--verdict {verdict!r} is not one of {', '.join(VERDICTS)}.")

    if outcomes is not None:
        camera = camera_class or ""
        if camera not in CAMERA_CLASSES:
            fail(
                "--camera-class is required with --outcomes and must be one of "
                f"{', '.join(CAMERA_CLASSES)}. Guessing it would put a wrong row in the "
                "platform matrix."
            )
        capture = "live"
    else:
        camera = camera_class or "none"
        if camera not in CAMERA_CLASSES:
            fail(f"--camera-class {camera!r} is not one of {', '.join(CAMERA_CLASSES)}.")
        capture = "synthetic_replay" if synthetic else "none"

    task_doc = generate_task(task, seed)
    check_task(task_doc)

    records: list[dict[str, Any]] = []
    if synthetic:
        records = synthetic_records(task_doc)
        source = "synthetic"
    elif outcomes is not None:
        try:
            parsed = json.loads(Path(outcomes).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            fail(f"Could not read {outcomes}: {exc}")
        problems = check_records(task_doc, parsed)
        if problems:
            fail(f"{len(problems)} problem(s) in {outcomes}:\n  - " + "\n  - ".join(problems))
        records = parsed
        source = "recorded"
    else:
        source = "none"

    platform = get_platform()
    settings: dict[str, Any] = {}
    try:
        from yazses.config import load_config

        cfg = load_config(platform.paths.config_file)
        section_name = _EYE_EVAL_SECTIONS[TASK_FEATURES[task]]
        section = getattr(cfg, section_name)
        settings = {
            f"{section_name}.{field.name}": getattr(section, field.name)
            for field in dataclasses.fields(section)
        }
    except Exception as exc:  # noqa: BLE001 — an unreadable config is recorded, not fatal
        typer.secho(f"Note: could not read the config ({exc}); settings recorded as empty.", err=True)

    doc = build_result(
        task=task_doc,
        records=records,
        provenance=collect_provenance(),
        study_mode=mode,
        timestamp=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        camera_class=camera,
        capture_mode=capture,
        records_source=source,
        perception_backend=perception_backend,
        settings=settings,
        protocol_id=protocol_id,
        blocked_reason=blocked,
        verdict=verdict.upper() if verdict else None,
    )

    target = Path(out) if out else platform.paths.data_dir / f"eye-eval-{task}.json"
    inputs = [outcomes] if outcomes is not None else []
    if why := _output_refusal(target, platform.paths, *inputs):
        fail(f"{why} Choose another path with --out.")
    try:
        written = write_result(doc, target, identifiers=local_identifiers())
    except EyeEvalRunError as exc:
        typer.secho(f"\n{exc}\n", fg=typer.colors.RED, err=True)
        typer.secho("Nothing was written.", fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from None

    typer.echo(summarize(doc))
    typer.echo(f"  written      : {written}")
    typer.echo(
        "\nNothing was sent anywhere. Read the file, then attach it to an issue yourself "
        "if you want to."
    )

@model_app.command(
    "list",
    epilog=_examples(
        "yazses model list    show every model (speech, VAD, intent router, voice, diarization, gaze)",
    ),
)
def model_list() -> None:
    """List every model YazSes can use, grouped by kind, with size and on-disk state."""
    from yazses.models.registry import KINDS, build_registry
    from yazses.stt.download import hub_cache_dir

    titles = {
        "stt": "Speech-to-text (`[stt] model`)",
        "vad": "Voice activity detection (`[meeting] vad_backend`)",
        "slm": "Intent routing (`[commands] slm_model_path`)",
        "tts": "Read-Back voice (`[tts]`)",
        "diarization": "Speaker diarization (`yazses transcribe --download-models`)",
        "gaze": "Gaze (`[gaze]`)",
    }
    entries = build_registry()
    for kind in KINDS:
        typer.echo(f"{titles[kind]}:\n")
        for e in (x for x in entries if x.kind == kind):
            size = f" (~{e.size_mb} MB)" if e.size_mb else ""
            if e.state == "present":
                where = f": {e.paths[0]}" if kind != "stt" and e.paths else ""
                state = f"downloaded, {_disk_mb(e.disk_bytes)}{where}"
            elif e.state == "partial":
                state = f"incomplete download, {_disk_mb(e.disk_bytes)}"
            elif e.state == "bundled":
                state = "bundled, no download"
            else:
                state = f"not downloaded{size}"
            typer.echo(f"  {e.name:<24}  [{state}]")
            if kind == "slm":
                typer.echo(f"  {'':24}  {e.description}")
        if kind == "stt":
            typer.echo(f"\n  Cache: {hub_cache_dir()}")
        typer.echo("")


def _disk_mb(size_bytes: int) -> str:
    return f"{size_bytes / (1024 * 1024):.1f} MB"


def _remove_target_hint(ident: str, entries) -> str:
    names = [e for e in entries if e.name == ident]
    if len(names) > 1:
        return "That name is ambiguous; use one of: " + ", ".join(e.id for e in names)
    return "Run `yazses model list` for the names (use kind:name, e.g. stt:base.en)."


@model_app.command(
    "remove",
    epilog=_examples(
        "yazses model remove stt:base.en    delete a cached speech model",
        "yazses model remove qwen2.5-0.5b   delete an intent-routing GGUF",
        "yazses model remove tts:kokoro -y  skip the confirmation",
    ),
)
def model_remove(
    model_id: str = typer.Argument(..., help="kind:name, or a bare name (see `yazses model list`)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation."),
) -> None:
    """Delete a downloaded model from disk to free space.

    Nothing is deleted when a model setting in your config names the model's files, a
    folder holding them or something inside them, or a folder with a link directly in it
    that leads to them; when a folder a model setting names cannot be read; when removal
    would delete a path that any other setting names (the message says which setting);
    when the model's file or folder is a symbolic link (for the voice, router,
    diarization and gaze files, also when the folder holding them is one); or when
    config.toml cannot be read.

    A speech model lives in the Hugging Face cache, which other applications share.
    Removing one, complete or half-downloaded, deletes that model's whole cache folder,
    whichever application downloaded it, and nothing outside that folder. A speech model
    that has a second name (`large`/`large-v3`, `turbo`/`large-v3-turbo`) shares one
    cache folder, so removing either removes both.
    """
    from yazses.models.registry import build_registry, find_entry, remove_entry

    entries = build_registry()
    entry = find_entry(entries, model_id)
    if entry is None:
        typer.echo(f"Unknown model {model_id!r}. {_remove_target_hint(model_id, entries)}", err=True)
        raise typer.Exit(1)
    if entry.state == "bundled":
        typer.echo(f"{entry.id} ships inside its package wheel; there is nothing to remove.", err=True)
        raise typer.Exit(1)
    if not entry.paths:
        typer.echo(f"{entry.id} is not downloaded — nothing to remove.")
        return
    if entry.keep_reason:
        typer.echo(
            f"Left {entry.id} in place. Nothing was deleted: {entry.keep_reason}", err=True
        )
        raise typer.Exit(1)
    mb = entry.disk_bytes / (1024 * 1024)
    partial = ", an incomplete download" if entry.state == "partial" else ""
    if not yes and not typer.confirm(f"Delete {entry.id} ({mb:.0f} MB{partial}) from disk?"):
        typer.echo("Left it in place.")
        return
    try:
        removed = remove_entry(entry)
    except OSError as exc:
        typer.echo(f"Could not remove {entry.id}: {exc}", err=True)
        raise typer.Exit(1)
    for p in removed:
        typer.echo(f"Removed {p}")
    if entry.kind == "stt" and _daemon_needs_restart_for_model(entry.name):
        typer.echo("\nThis is the model `[stt] model` selects; re-download it before the next start.")


@model_app.command(
    "disk",
    epilog=_examples("yazses model disk    how much disk each kind of model uses"),
)
def model_disk() -> None:
    """Show the disk space the downloaded models use, per kind and in total.

    An interrupted speech-model download is counted too, and reported as incomplete.
    """
    from yazses.models.registry import KINDS, build_registry, disk_usage

    entries = build_registry()
    usage = disk_usage(entries)
    for kind in KINDS:
        states = [e.state for e in entries if e.kind == kind]
        count = f"{states.count('present')} downloaded"
        if "partial" in states:
            count += f", {states.count('partial')} incomplete"
        typer.echo(f"  {kind:<12}  {usage[kind] / (1024 * 1024):>9.1f} MB   {count}")
    typer.echo(f"  {'total':<12}  {sum(usage.values()) / (1024 * 1024):>9.1f} MB")


@model_app.command(
    "recommend",
    epilog=_examples(
        "yazses model recommend    which speech profile suits this machine (changes nothing)",
    ),
)
def model_recommend() -> None:
    """Suggest a speech profile (fast, balanced or accurate) for this machine.

    Reads the installed RAM, the CPU count and your `[stt]` settings, then prints a
    suggestion with its reasons. It never edits the config and never downloads
    anything. The figures shown are from the published benchmarks, each measured on
    one machine, not on yours.
    """
    import os

    from yazses.config import load_config
    from yazses.language.capability import resolve_engine, resolve_model
    from yazses.platform import describe_host
    from yazses.stt.download import is_cached
    from yazses.stt.profiles import PROFILES, Machine, model_for, recommend

    platform = get_platform()
    stt = load_config(platform.paths.config_file).stt
    machine = Machine(ram_gb=describe_host().ram_gb, logical_cpus=os.cpu_count())
    result = recommend(machine, engine=stt.engine, language=stt.language)
    engine = resolve_engine(stt.engine)
    current = resolve_model(engine, stt.model)

    ram = "RAM unknown" if machine.ram_gb is None else f"{machine.ram_gb:g} GB RAM installed"
    cpus = "CPU count unknown" if machine.logical_cpus is None else f"{machine.logical_cpus} logical CPUs"
    typer.echo(f"This machine:  {ram}, {cpus}")
    typer.echo(
        f"Configured:    engine {engine}, model {current}, language {stt.language or 'auto'}\n"
    )

    if result.profile is None or result.model is None:
        for reason in result.reasons:
            typer.echo(reason)
        typer.echo("\nNothing was changed or downloaded.")
        return

    typer.echo("Profiles (* = suggested):\n")
    for profile in PROFILES:
        name = model_for(profile, stt.language)
        mark = "*" if profile == result.profile else " "
        state = "downloaded" if is_cached(name) else "not downloaded"
        figures = ""
        if name == profile.english_model:
            figures = (
                f"  WER {profile.wer_pct:.2f} %, peak memory {profile.peak_rss_mb} MB, "
                f"{profile.disk_mb} MB on disk"
            )
        typer.echo(f"  {mark} {profile.id:<9} {name:<9} [{state}]{figures}")
        if figures:  # the summaries rest on the same English-only measurements
            typer.echo(f"    {'':<9} {profile.summary}")
    if result.language == "en":
        typer.echo(
            "\n  WER: word error rate on 200 clean read-speech utterances; real dictation "
            "is harder.\n  Method and machines: docs/benchmarks.md"
        )

    typer.echo(f"\nSuggested:     {result.profile.id} ({result.model})")
    for reason in result.reasons:
        typer.echo(f"  {reason}")
    if result.notes:
        typer.echo("\nNotes:")
        for note in result.notes:
            typer.echo(f"  - {note}")

    if current == result.model:
        typer.echo("\nYour config already uses it. Nothing was changed or downloaded.")
        return
    typer.echo(f"\nNothing was changed or downloaded. Keeping {current} is fine if it works for you.")
    typer.echo("To switch:")
    if not is_cached(result.model):
        typer.echo(f"  yazses model download {result.model}")
    typer.echo(f"  edit {platform.paths.config_file}:")
    typer.echo("    [stt]")
    typer.echo(f'    model = "{result.model}"')
    typer.echo("  yazses restart")


@model_app.command(
    "download",
    epilog=_examples(
        "yazses model download base.en          fetch the speech model ahead of first use",
        "yazses model download qwen2.5-0.5b     download an SLM for intent routing",
    ),
)
def model_download(
    model_id: str = typer.Argument(..., help="Model ID (see `yazses model list`)."),
) -> None:
    """Download a model: a speech-to-text checkpoint, or a GGUF for intent routing.

    The speech model is normally fetched on the daemon's first run. Doing it here
    instead makes it an explicit, watchable step — which is the only workable
    route on a machine behind a firewall, where the implicit download fails with
    nothing useful on screen (#310).
    """
    from yazses.stt.download import is_cached, is_whisper_model, whisper_model_url

    if is_whisper_model(model_id):
        from yazses.stt.download import download_stt_model

        if is_cached(model_id):
            typer.echo(f"{model_id} is already downloaded — nothing to do.")
            return
        try:
            path = download_stt_model(model_id, echo=typer.echo)
        except Exception as exc:
            from yazses.stt.errors import model_unavailable_message

            typer.echo("", err=True)
            typer.echo(model_unavailable_message(model_id, exc), err=True)
            raise typer.Exit(1)
        typer.echo("\nDone. This is the model `[stt] model` selects:")
        typer.echo("  [stt]")
        typer.echo(f'  model = "{model_id}"')
        typer.echo(f"\nStored in {path}")
        if _daemon_needs_restart_for_model(model_id):
            typer.echo(
                "\nYazSes is running and does not pick up a new model by itself. "
                "Apply it with: yazses restart"
            )
        return

    from yazses.commands.model_manager import download_model

    try:
        path = download_model(model_id)
        typer.echo("\nDone. Add this to your config.toml:")
        typer.echo("  [commands]")
        typer.echo(f'  slm_model_path = "{path}"')
    except ValueError as exc:
        # Unknown to the GGUF registry — but the user may have meant a speech
        # model and mistyped it, so name that possibility rather than just
        # listing SLMs.
        typer.echo(str(exc), err=True)
        if whisper_model_url(model_id) is None:
            typer.echo(
                "\nIf you meant a speech-to-text model, `yazses model list` "
                "shows the valid names.",
                err=True,
            )
        raise typer.Exit(1)
    except Exception as exc:
        typer.echo(f"Download failed: {exc}", err=True)
        raise typer.Exit(1)


@app.command(
    name="mark-wrong",
    rich_help_panel=_LEARNING,
    epilog=_examples(
        "yazses mark-wrong                      flag the last dictation as wrong",
        'yazses mark-wrong -c "kubernetes pod"  flag it and attach the correct text',
    ),
)
def mark_wrong(
    correction: str = typer.Option(
        "", "--correction", "-c", help="What you actually said (optional)."
    ),
) -> None:
    """Flag the last dictation as a misrecognition (a learning signal).

    Requires `[learning] enabled = true` (`yazses features enable learning`). Routes
    through the running daemon so
    the flag lands on the event it just captured.
    """
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("mark_last_wrong", correction=correction or None)
    if result.get("ok"):
        typer.echo("Flagged the last dictation as wrong. `yazses tune` will use it.")
    else:
        typer.echo(f"Could not flag: {result.get('reason', 'no recent event')}", err=True)
        raise typer.Exit(1)


@app.command(
    rich_help_panel=_LEARNING,
    epilog=_examples(
        "yazses coach            speaking-style stats from your recent dictations",
        "yazses coach -n 200     analyse the last 200 dictations",
    ),
)
def coach(
    limit: int = typer.Option(
        100, "--limit", "-n", help="How many recent dictations to analyse."
    ),
) -> None:
    """Show private speaking-style analytics (filler rate, words-per-minute, vocabulary).

    Reads only your local encrypted learning corpus (requires `[learning] enabled = true`,
    i.e. `yazses features enable learning`).
    Nothing leaves the machine.
    """
    from yazses.coach.analytics import aggregate_stats
    from yazses.config import load_config
    from yazses.learning.capture import open_store

    platform = get_platform()
    data_dir = platform.paths.data_dir
    if not (data_dir / "corpus.db").exists():
        typer.echo("No corpus yet. Enable it with: yazses features enable learning")
        return
    cfg = load_config(platform.paths.config_file)
    with _explaining_a_damaged_corpus():
        store = open_store(data_dir, participants_dir=cfg.meeting.participants_dir)
        try:
            events = store.events()
        finally:
            store.close()
    # Only real dictations (injected, non-discarded) carry meaningful style signal.
    samples = [
        (e.final_text, e.audio_secs or 0.0)
        for e in events
        if e.injected and not e.discard_reason and e.final_text
    ]
    samples = samples[-max(1, limit):]
    if not samples:
        typer.echo("No dictations captured yet to analyse.")
        return
    s = aggregate_stats(samples)
    typer.echo(f"Speaking Coach — last {len(samples)} dictation(s):\n")
    typer.echo(f"  words:              {s.words}")
    typer.echo(f"  filler words:       {s.filler_count}  ({s.filler_rate * 100:.1f}% of words)")
    if s.wpm:
        typer.echo(f"  speaking pace:      {s.wpm:.0f} words/min")
    typer.echo(f"  vocabulary variety: {s.type_token_ratio * 100:.0f}% unique words")
    typer.echo("\n  Private + on-device. `yazses corpus destroy` deletes the corpus.")


@app.command(
    rich_help_panel=_LEARNING,
    epilog=_examples(
        "yazses recall kubernetes deploy   search past dictations for those words",
        "yazses recall                     show your most recent dictations",
    ),
)
def recall(
    query: Optional[list[str]] = typer.Argument(
        None, help="Words to search your past dictations for (omit for most recent)."
    ),
) -> None:
    """Search your past dictations.

    Requires `[learning] enabled = true` and `[recall] enabled = true`
    (`yazses features enable learning`, then `yazses features enable recall`). Reads the
    local encrypted corpus only — nothing leaves the machine.
    """
    q = " ".join(query or [])
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("recall", query=q)
    if not result.get("ok"):
        typer.echo(f"Recall unavailable: {result.get('reason')}", err=True)
        raise typer.Exit(1)
    hits = result.get("hits", [])
    if not hits:
        typer.echo("No matching dictations.")
        return
    for h in hits:
        typer.echo(f"  • {h['text']}")


@app.command(
    rich_help_panel=_LEARNING,
    epilog=_examples(
        "yazses scratch          list your ambient note-to-self notes",
        "yazses scratch clear    delete all scratch notes",
    ),
)
def scratch(
    action: str = typer.Argument("list", help="list | clear"),
) -> None:
    """Show or clear your ambient scratch notes (spoken "note to self …").

    Notes are captured in command mode when `[recall] scratch = true` and stored in
    a plain local file.
    """
    action = action.strip().lower()
    if action not in ("list", "clear"):
        typer.echo(f"Unknown action {action!r}. Use `yazses scratch` or `yazses scratch clear`.", err=True)
        raise typer.Exit(2)
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("scratch", action=action)
    if not result.get("ok"):
        typer.echo(f"Scratch unavailable: {result.get('reason')}", err=True)
        raise typer.Exit(1)
    if action == "clear":
        typer.echo(f"Cleared {result.get('cleared', 0)} note(s).")
        return
    notes = result.get("notes", [])
    if not notes:
        typer.echo("No scratch notes yet. Say \"note to self …\" in command mode.")
        return
    for n in notes:
        typer.echo(f"  • {n['text']}")


#: Seconds `punch-in` allows for the decode and retype, on top of the recording window.
_PUNCH_IN_DECODE_WAIT_S = 60.0


@app.command(
    name="punch-in",
    rich_help_panel=_DICTATION,
    epilog=_examples(
        "yazses punch-in              re-speak the phrase; correct the best match",
        "yazses punch-in --dry-run    list candidate spans without editing",
        "yazses punch-in --choose 1   apply the 2nd-ranked candidate",
    ),
)
def punch_in(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="List candidate spans without editing (confirm first)."
    ),
    choose: int = typer.Option(
        0, "--choose", "-n", help="Apply the candidate at this rank (0 = best)."
    ),
) -> None:
    """Correct the last dictation by re-speaking just the wrong phrase.

    Requires `[punch_in] enabled = true` (`yazses features enable punch-in`). The
    daemon records a short window, aligns
    the respoken phrase against the last burst it typed, then deletes that burst and
    retypes it corrected. Use --dry-run to review candidate spans first, then re-run
    with --choose N to apply a specific one.
    """
    from yazses.config import load_config

    platform = get_platform()
    punch = load_config(platform.paths.config_file).punch_in
    window = max(0.0, punch.record_seconds)
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    if punch.enabled and _daemon_is_running() is not False:
        typer.echo(f"Re-speak the phrase now — listening for {window:g} s...")
    # The daemon records the whole window and decodes it before it answers, so the
    # client's default 2 s wait reported every punch-in as "daemon is not running".
    result = client.call(
        "punch_in", wait_s=window + _PUNCH_IN_DECODE_WAIT_S,
        choose=choose, apply=not dry_run,
    )
    cands = result.get("candidates") or []
    if result.get("ok"):
        typer.echo(f"Corrected: {result['old']!r} -> {result['new']!r}")
        return
    if dry_run and cands:
        typer.echo("Candidate spans (re-run with --choose N to apply):")
        for i, c in enumerate(cands):
            typer.echo(f"  [{i}] {c['old']!r} -> {c['new']!r}  (score {c['score']})")
        return
    typer.echo(f"Punch-In failed: {result.get('reason', 'no candidates')}", err=True)
    raise typer.Exit(1)


headpointer_app = typer.Typer(
    name="headpointer",
    help="Control the Head-Pointer: recenter, pause or resume it, hold a clutch, toggle dwell-click.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(headpointer_app, rich_help_panel=_SETUP)


#: How `yazses headpointer status` words each pointer-consent state. Plain statements of what
#: is true, and for the two the user can act on, the one thing to do.
_HEADPOINTER_CONSENT_WORDS = {
    "not_required": "not needed on this backend",
    "pending_consent": "PENDING -- answer the desktop's Remote Desktop permission dialog; "
    "the pointer starts by itself once you approve",
    "granted": "granted for this session",
    "denied": "DENIED -- no pointer this session; restart YazSes (`yazses restart`) to be asked again",
    "unavailable": "the desktop offers no pointer on this session (dictation is unaffected)",
    "unknown": "could not be read",
}


def _headpointer_call(action: str, **params: object) -> dict:
    """Send one Head-Pointer command to the daemon, or exit with the reason it cannot."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("headpointer", action=action, **params)
    return result if isinstance(result, dict) else {"ok": False, "reason": "bad reply"}


def _echo_pause_still_holds() -> None:
    """After a named resume, say so when the user's pause still holds for the rest (#1021).

    One extra read of the same status `yazses handsfree status` shows. Best effort: if it
    fails or the daemon cannot answer, nothing is printed and the exit code stays as it was.
    """
    try:
        from yazses.config import load_config
        from yazses.handsfree.panel import pause_still_holds_hint
        from yazses.handsfree.panel_io import gather_panel_inputs

        platform = get_platform()
        cfg = load_config(platform.paths.config_file)
        client = platform.ipc_client_factory(platform.paths.ipc_socket)

        def _ipc(method: str, params: dict) -> object:
            return client.call(method, **params)

        hint = pause_still_holds_hint(gather_panel_inputs(cfg, platform, _ipc))
    except Exception:
        return
    if hint:
        typer.echo(hint)


def _headpointer_do(action: str, done: str, **params: object) -> None:
    result = _headpointer_call(action, **params)
    if result.get("ok"):
        typer.echo(done)
        return
    typer.echo(f"Head-Pointer: {result.get('reason') or 'failed'}", err=True)
    raise typer.Exit(1)


@headpointer_app.command(
    "status",
    epilog=_examples("yazses headpointer status    is it tracking, paused, or waiting for your permission, and why"),
)
def headpointer_status() -> None:
    """Show whether the Head-Pointer is running, and if not, why not.

    Prints states, flags and ages only -- never an angle, a position or a frame.
    """
    result = _headpointer_call("status")
    if not result.get("ok"):
        typer.echo(f"Head-Pointer: {result.get('reason') or 'failed'}", err=True)
        raise typer.Exit(1)
    if not result.get("active"):
        typer.echo(f"Head-Pointer is not running: {result.get('reason') or 'turned off'}")
        # Only when it IS off. A reason means it is on and could not be built (no pointer
        # backend, no shared camera); "turn it on" then sends the user in a circle.
        if not result.get("reason"):
            typer.echo("Turn it on with:  yazses features enable headpointer")
        else:
            typer.echo("It is switched on; `yazses doctor` names what is missing.")
        return
    typer.echo(f"state:    {result['state']}" + (f" ({result['reason']})" if result.get("reason") else ""))
    typer.echo(f"backend:  {result.get('backend') or 'unknown'}")
    consent = str(result.get("consent") or "")
    if consent:
        typer.echo(f"consent:  {_HEADPOINTER_CONSENT_WORDS.get(consent, consent)}")
    if result.get("notice"):
        typer.echo(f"note:     {result['notice']}")
    typer.echo(f"centred:  {'yes' if result.get('calibrated') else 'not yet'}")
    typer.echo(f"paused:   {'yes' if result.get('paused') else 'no'}")
    typer.echo(f"clutch:   {'held' if result.get('clutched') else 'released'}")
    if result.get("dwell_enabled"):
        typer.echo(f"dwell:    on, {round(float(result.get('dwell_progress') or 0.0) * 100)}% to a click")
    else:
        typer.echo("dwell:    off (moves the pointer only; it will never click)")
    if result.get("fault"):
        typer.echo(f"fault:    {result['fault']}  (clear it with: yazses headpointer resume)")


@headpointer_app.command(
    "recenter",
    epilog=_examples("yazses headpointer recenter    treat the way you are sitting now as straight ahead"),
)
def headpointer_recenter() -> None:
    """Make your current head position the neutral one. No motion and no click while it happens."""
    _headpointer_do("recenter", "Recentering on the next camera frame.")


@headpointer_app.command(
    "pause",
    epilog=_examples("yazses headpointer pause    stop all motion and clicks until you resume"),
)
def headpointer_pause() -> None:
    """Stop the pointer: no motion, no dwell progress, no click."""
    _headpointer_do("pause", "Head-Pointer paused.")


@headpointer_app.command(
    "resume",
    epilog=_examples("yazses headpointer resume    start moving again (also clears a pointer fault)"),
)
def headpointer_resume() -> None:
    """Resume after a pause or a fault. The first frame afterwards never moves or clicks."""
    _headpointer_do("resume", "Head-Pointer resumed.")
    _echo_pause_still_holds()


@headpointer_app.command(
    "clutch",
    epilog=_examples(
        "yazses headpointer clutch         freeze the pointer where it is",
        "yazses headpointer clutch --off   let go of the clutch",
    ),
)
def headpointer_clutch(
    off: bool = typer.Option(False, "--off", help="Release the clutch instead of holding it."),
) -> None:
    """Hold the pointer still without turning the feature off (e.g. while you pull a face)."""
    _headpointer_do(
        "clutch", "Clutch released." if off else "Clutch held: the pointer is frozen.",
        source="cli", active=not off,
    )


@headpointer_app.command(
    "dwell",
    epilog=_examples(
        "yazses headpointer dwell on     click by holding still",
        "yazses headpointer dwell off    move only; never click",
    ),
)
def headpointer_dwell(
    state: str = typer.Argument(..., help="'on' or 'off'."),
) -> None:
    """Turn dwell-click on or off without touching pointer motion."""
    choice = state.strip().lower()
    if choice not in ("on", "off"):
        typer.echo("Say 'on' or 'off'.", err=True)
        raise typer.Exit(2)
    _headpointer_do("dwell", f"Dwell-click {choice}.", enabled=choice == "on")


handsfree_app = typer.Typer(
    name="handsfree",
    help="Turn on the hands-free preset; stop, re-arm and inspect every camera-driven input at once.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(handsfree_app, rich_help_panel=_SETUP)


def _handsfree_call(action: str) -> dict:
    """Send one global hands-free command to the daemon, or exit with the reason it cannot."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    try:
        result = client.call("handsfree", action=action)
    except IpcCallError:
        raise  # worded by the root group, like every other command
    except Exception as exc:  # an older daemon has no such method
        typer.echo(f"Hands-free: the running YazSes did not accept that ({exc}). "
                   "Try `yazses restart`.", err=True)
        raise typer.Exit(1)
    return result if isinstance(result, dict) else {"ok": False, "reason": "bad reply"}


@handsfree_app.command(
    "status",
    epilog=_examples("yazses handsfree status    is hands-free input active, paused or faulted, and why"),
)
def handsfree_status() -> None:
    """Show the same panel the settings window shows: state, health and what to do next.

    Prints states, flags and ages only -- never an angle, a position or a frame, and it never
    opens the camera.
    """
    from yazses.config import load_config
    from yazses.handsfree.panel import build_panel, render_text
    from yazses.handsfree.panel_io import gather_panel_inputs

    platform = get_platform()
    cfg = load_config(platform.paths.config_file)
    client = platform.ipc_client_factory(platform.paths.ipc_socket)

    def _ipc(method: str, params: dict) -> object:
        return client.call(method, **params)

    inputs = gather_panel_inputs(cfg, platform, _ipc)
    for line in render_text(build_panel(inputs)):
        typer.echo(line)


@handsfree_app.command(
    "pause",
    epilog=_examples("yazses handsfree pause    stop every hands-free input; nothing needs pointing"),
)
def handsfree_pause() -> None:
    """Stop all hands-free input: no pointer motion, no click, no face-switch key press."""
    result = _handsfree_call("pause")
    if not result.get("ok"):
        typer.echo(f"Hands-free: {result.get('reason') or 'failed'}", err=True)
        raise typer.Exit(1)
    scope = ", ".join(str(x) for x in result.get("scope") or []) or "hands-free input"
    typer.echo(f"Paused: {scope}.")


@handsfree_app.command(
    "resume",
    epilog=_examples("yazses handsfree resume    re-arm after a pause or a fault"),
)
def handsfree_resume() -> None:
    """Re-arm hands-free input after a pause or a fault. The first frame afterwards never acts."""
    result = _handsfree_call("resume")
    scope = ", ".join(str(x) for x in result.get("scope") or [])
    if not result.get("ok"):
        typer.echo(f"Hands-free: {result.get('reason') or 'failed'}", err=True)
        if scope:
            typer.echo(f"Re-armed so far: {scope}.", err=True)
        raise typer.Exit(1)
    typer.echo(f"Resumed: {scope or 'hands-free input'}.")


def _handsfree_raw_config(config_file) -> dict:
    """The user's config file as parsed, or ``{}`` when it is missing or unreadable."""
    from pathlib import Path

    from yazses import tomlio

    try:
        path = Path(config_file)
        return tomlio.read(path) if path.exists() else {}
    except Exception:  # an unparseable file: the loader already reports it; explain on defaults
        return {}


@handsfree_app.command(
    "explain",
    epilog=_examples("yazses handsfree explain    the exact per-feature config the preset sets, and why"),
)
def handsfree_explain() -> None:
    """Print the ordinary feature settings the hands-free preset sets, without applying anything.

    Works whether or not the preset is on: off, it shows what `enable` would set. Each line says
    whether the value is the preset's or yours (a key you wrote yourself always wins, except the
    safety floor). Prints names and values only -- it never opens the camera.
    """
    from yazses.handsfree.preset import expand, render

    platform = get_platform()
    raw = _handsfree_raw_config(platform.paths.config_file)
    expansion = expand(raw, assume_enabled=True)
    on = expand(raw).requested
    for line in render(expansion, enabled_in_file=on):
        typer.echo(line)


@handsfree_app.command(
    "enable",
    epilog=_examples(
        "yazses handsfree enable    compose gaze + head pointer + face switch + chords",
        "yazses handsfree explain   see exactly what that sets",
        "yazses restart            apply the change",
    ),
)
def handsfree_enable(
    force: bool = typer.Option(
        False, "--force", help="Allow the experimental camera features the preset turns on."
    ),
    no_install: bool = typer.Option(
        False, "--no-install", help="Don't auto-install the camera features' optional deps."
    ),
) -> None:
    """Turn the hands-free preset ON: one switch that sets the ordinary feature configs.

    Writes only `[handsfree] enabled = true`; the per-feature settings are filled in when the
    config is loaded, so `yazses handsfree explain` shows them and a value you set yourself wins.
    Refuses, naming the key, if your config weakens the safety floor. Same as
    `yazses features enable handsfree`.
    """
    from yazses.handsfree.preset import expand
    from yazses.system.configedit import set_config_key
    from yazses.system.features import EXPERIMENTAL, find_feature

    platform = get_platform()
    raw = _handsfree_raw_config(platform.paths.config_file)
    expansion = expand(raw, assume_enabled=True)
    if expansion.refusal:
        typer.echo(f"Hands-free preset not enabled. {expansion.refusal}", err=True)
        raise typer.Exit(1)

    from yazses.config import load_config

    cfg = load_config(platform.paths.config_file)
    feats = [f for f in (find_feature(cfg, slug) for slug in expansion.features) if f is not None]
    experimental = [f for f in feats if f.tier == EXPERIMENTAL]
    if experimental and not force:
        names = ", ".join(f.name for f in experimental)
        typer.echo(f"The hands-free preset turns on experimental features ({names}).", err=True)
        typer.echo("Enable anyway with: yazses handsfree enable --force", err=True)
        raise typer.Exit(1)
    for feat in feats:
        blocked = _feature_deps_blocked(feat)
        if blocked is not None:
            typer.echo(f"Can't enable the hands-free preset: {feat.name}: {blocked}", err=True)
            raise typer.Exit(1)
    _require_readable_config(platform.paths.config_file)
    set_config_key(platform.paths.config_file, "handsfree", "enabled", True)
    typer.echo("Enabled the hands-free preset. Its values are provisional starting points.")
    from yazses.system.features import PRESET_SLUG, enable_caveat

    caveat = enable_caveat(PRESET_SLUG, cfg)
    if caveat:
        typer.echo(f"\n{caveat}\n")
    # Installed in turn, and every one attempted even after a failure: the camera
    # features share mediapipe, so one failure usually means all, but a partial run
    # must still leave as much working as it can and then say what is not.
    failed = [f.slug for f in feats if _install_feature_deps(f, skip=no_install) is False]
    if failed:
        typer.echo(
            f"The preset is on, but {', '.join(failed)} stay dormant until their "
            "libraries install.",
            err=True,
        )
        raise typer.Exit(1)
    typer.echo("See what it sets:  yazses handsfree explain")
    typer.echo("Stop any time:     yazses handsfree pause")
    typer.echo("Apply it:          yazses restart")


@handsfree_app.command(
    "disable",
    epilog=_examples(
        "yazses handsfree disable    stop pointer, switch and camera consumers",
        "yazses restart              release the camera",
    ),
)
def handsfree_disable() -> None:
    """Turn the hands-free preset OFF: stops the pointer and switch now, frees the camera on restart.

    Writes `[handsfree] enabled = false` and, if the daemon is running, pauses every hands-free
    input at once so nothing keeps moving the pointer until the restart releases the camera.
    Your calibration and any value you set yourself are kept.
    """
    from yazses.system.configedit import set_config_key

    platform = get_platform()
    # The pause comes first: stopping the inputs must not depend on a readable config.
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        result = client.call("handsfree", action="pause")
    except Exception:  # no daemon running: nothing to stop
        result = None
    if isinstance(result, dict) and result.get("ok"):
        scope = ", ".join(str(x) for x in result.get("scope") or []) or "hands-free input"
        typer.echo(f"Paused now: {scope}.")
    _require_readable_config(platform.paths.config_file)
    set_config_key(platform.paths.config_file, "handsfree", "enabled", False)
    typer.echo("Disabled the hands-free preset.")
    typer.echo("Apply it (releases the camera):  yazses restart")


gesture_app = typer.Typer(
    name="gesture",
    help="Control Gesture Chords: see what is bound and why nothing fires, pause or resume them.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(gesture_app, rich_help_panel=_SETUP)


def _gesture_call(action: str) -> dict:
    """Send one Gesture Chords command to the daemon, or exit with the reason it cannot."""
    platform = get_platform()
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    result = client.call("gesture", action=action)
    return result if isinstance(result, dict) else {"ok": False, "reason": "bad reply"}


@gesture_app.command(
    "status",
    epilog=_examples("yazses gesture status    are chords running, and what is bound"),
)
def gesture_status() -> None:
    """Show whether Gesture Chords are running, and if not, why not.

    Prints names, counts and flags only -- never an angle, a score or a frame.
    """
    result = _gesture_call("status")
    if not result.get("ok"):
        typer.echo(f"Gesture Chords: {result.get('reason') or 'failed'}", err=True)
        raise typer.Exit(1)
    for problem in result.get("problems") or []:
        typer.echo(f"ignored:  {problem}")
    for note in result.get("notes") or []:
        typer.echo(f"note:     {note}")
    if not result.get("active"):
        typer.echo(f"Gesture Chords are not running:{result.get('reason') or 'turned off'}")
        if not result.get("reason"):
            typer.echo("Turn them on with:  yazses features enable gesture")
        return
    typer.echo(f"chords:   {result.get('chords')} bound")
    typer.echo(f"watching: {', '.join(result.get('watching') or []) or 'nothing'}")
    typer.echo(f"paused:   {'yes' if result.get('paused') else 'no'}")
    typer.echo(f"pointer:  {'held still for a gesture' if result.get('pointer_frozen') else 'free'}")
    if result.get("unwired"):
        typer.echo(f"inert:    {', '.join(result['unwired'])} (nothing implements them in this build)")


@gesture_app.command(
    "pause",
    epilog=_examples("yazses gesture pause    stop chords from acting until you resume"),
)
def gesture_pause() -> None:
    """Stop chords from acting. The pause chord itself still works."""
    result = _gesture_call("pause")
    if not result.get("ok"):
        typer.echo(f"Gesture Chords: {result.get('reason') or 'failed'}", err=True)
        raise typer.Exit(1)
    typer.echo("Gesture Chords paused.")


@gesture_app.command(
    "resume",
    epilog=_examples("yazses gesture resume    let chords act again (a handsfree pause still holds the rest)"),
)
def gesture_resume() -> None:
    """Resume after a pause, a fault or a stale camera. Chords never fire from before it."""
    result = _gesture_call("resume")
    if not result.get("ok"):
        typer.echo(f"Gesture Chords: {result.get('reason') or 'failed'}", err=True)
        raise typer.Exit(1)
    typer.echo("Gesture Chords resumed.")
    _echo_pause_still_holds()


biosignal_app = typer.Typer(
    name="biosignal",
    help="EEG/EMG/EOG switches: muscle squeeze, double blink, jaw clench -- check, calibrate, watch, measure.",
    context_settings=CONTEXT_SETTINGS,
    no_args_is_help=True,
)
app.add_typer(biosignal_app, rich_help_panel=_SETUP)


def _biosignal_context():
    """The loaded config and data directory every `biosignal` command works from."""
    platform = get_platform()
    from yazses.config import load_config

    return load_config(platform.paths.config_file), platform.paths.data_dir


@biosignal_app.command(
    "doctor",
    epilog=_examples(
        "yazses biosignal doctor            what this machine has, plus a no-hardware self-check",
        "yazses biosignal doctor --boards   list every board BrainFlow supports",
    ),
)
def biosignal_doctor(
    boards: bool = typer.Option(False, "--boards", help="List every BrainFlow board id, not just the relevant ones."),
    source: str = typer.Option("", "--source", help="Check this source instead of [biosignal] source."),
) -> None:
    """Check BrainFlow, serial ports, your calibration, and run a synthetic self-check.

    Needs no hardware and never opens your source (`check-source` does): the self-check pushes scripted blinks through the real filters,
    quality gate and detector. A missing board is reported, not an error; the exit code is
    1 only when the self-check itself fails. The last line is a verdict: ready, or the one
    thing to do next.
    """
    from yazses.biosignal.cli_impl import run_doctor

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_doctor(cfg, data_dir, boards=boards, source=source))


@biosignal_app.command(
    "calibrate",
    epilog=_examples(
        "yazses biosignal calibrate                 guided: relax, squeeze light, squeeze hard, blink...",
        "yazses biosignal calibrate --no-blink      skip the blink step",
        "yazses biosignal calibrate --clench --yes  include jaw clenches, start without waiting",
    ),
)
def biosignal_calibrate(
    source: str = typer.Option("", "--source", help="Calibrate on this source instead of [biosignal] source."),
    blink: bool | None = typer.Option(None, "--blink/--no-blink", help="Include the blink step (default: [biosignal] double_blink)."),
    clench: bool | None = typer.Option(None, "--clench/--no-clench", help="Include the jaw-clench step (default: [biosignal] jaw_clench)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Start without waiting for Enter."),
) -> None:
    """Guided calibration: learn YOUR resting level and your squeeze, blink and clench size.

    Thresholds come from your own signal, never a population average. Prompts appear on
    screen; follow them. Only the derived thresholds are saved (owner-only file, see
    `[biosignal] calibration_file`); no raw signal is stored. Without a profile the
    muscle-squeeze switch stays off.
    """
    from yazses.biosignal.cli_impl import run_calibrate

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_calibrate(cfg, data_dir, source=source, blink=blink, clench=clench, yes=yes))


@biosignal_app.command(
    "monitor",
    epilog=_examples(
        "yazses biosignal monitor                       live quality and detections from [biosignal] source",
        "yazses biosignal monitor --source synthetic    no hardware: scripted gestures through the pipeline",
        "yazses biosignal monitor --seconds 60          stop by itself after a minute",
    ),
)
def biosignal_monitor(
    source: str = typer.Option("", "--source", help="Watch this source instead of [biosignal] source (synthetic | file:<path> | brainflow:<id>[:<port>] | thinkgear:<port>)."),
    seconds: float = typer.Option(0.0, "--seconds", min=0.0, help="Stop after this long (0 = until Ctrl-C)."),
    interval: float = typer.Option(1.0, "--interval", min=0.1, max=60.0, help="Seconds between status lines."),
    emg: bool | None = typer.Option(None, "--emg/--no-emg", help="Override [biosignal] emg for this run."),
    blink: bool | None = typer.Option(None, "--blink/--no-blink", help="Override [biosignal] double_blink for this run."),
    clench: bool | None = typer.Option(None, "--clench/--no-clench", help="Override [biosignal] jaw_clench for this run."),
) -> None:
    """Watch signal quality and detections live. Nothing is typed or acted on.

    Prints a per-channel quality table whenever the overall quality changes (with the fix
    for each problem), a status line every interval, and each detection as it happens.
    While events are held it says which gate holds them: the source's own contact or
    framing health (ThinkGear), stream integrity, or waveform quality.
    Ctrl-C ends it with a count of what was detected and your measured activation rate.
    """
    from yazses.biosignal.cli_impl import run_monitor

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_monitor(
        cfg, data_dir, source=source, seconds=seconds, interval=interval,
        emg=emg, blink=blink, clench=clench))


@biosignal_app.command(
    "replay",
    epilog=_examples(
        "yazses biosignal replay session.csv                run a recording through the pipeline",
        "yazses biosignal replay session.npz --clench --json   try the jaw-clench switch, machine-readable",
    ),
)
def biosignal_replay(
    file: str = typer.Argument(..., help="A recording: CSV, or .npz with data/fs/channels."),
    emg: bool | None = typer.Option(None, "--emg/--no-emg", help="Override [biosignal] emg for this run."),
    blink: bool | None = typer.Option(None, "--blink/--no-blink", help="Override [biosignal] double_blink for this run."),
    clench: bool | None = typer.Option(None, "--clench/--no-clench", help="Override [biosignal] jaw_clench for this run."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of a table."),
) -> None:
    """Run a recording through the pipeline and print each detection and the false-positive summary.

    The way to judge a switch before turning it on: replay a stretch of normal work
    (typing, talking, chewing) and count what fires. Processed faster than real time, but
    rates are per hour of recorded signal.
    """
    from yazses.biosignal.cli_impl import run_replay

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_replay(cfg, data_dir, file, emg=emg, blink=blink, clench=clench, as_json=as_json))


@biosignal_app.command(
    "report",
    epilog=_examples(
        "yazses biosignal report          your activations per hour and how many you cancelled",
        "yazses biosignal report --json   the same, machine-readable",
    ),
)
def biosignal_report(
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of a table."),
) -> None:
    """Show your own measured activation and cancel rate from the local counters.

    The daemon keeps aggregate counters only (sessions, active time, activations and
    cancellations per event kind) in your data directory; no signal and no timestamps.
    A cancel is an "undo" you spoke soon after a switch fired, so treat the cancel rate as
    a floor on the false-positive rate.
    """
    from yazses.biosignal.cli_impl import run_report

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_report(cfg, data_dir, as_json=as_json))


@biosignal_app.command(
    "record",
    epilog=_examples(
        "yazses biosignal record --seconds 60 --out session.csv         60 s of [biosignal] source",
        "yazses biosignal record --source synthetic --seconds 90 --out demo.csv --truth-out demo.json",
        "yazses biosignal record --seconds 30 --out session.npz --force   replace an existing file",
    ),
)
def biosignal_record(
    out: str = typer.Option(..., "--out", "-o", help="File to write: .csv (streamed) or .npz."),
    source: str = typer.Option("", "--source", help="Record this source instead of [biosignal] source (synthetic | file:<path> | brainflow:<id>[:<port>] | thinkgear:<port>)."),
    seconds: float = typer.Option(30.0, "--seconds", min=1.0, max=86400.0, help="How much signal to record."),
    force: bool = typer.Option(False, "--force", help="Overwrite --out (and --truth-out) if it exists."),
    seed: int = typer.Option(0, "--seed", min=0, help="Synthetic source only: seed for the scripted gestures and noise."),
    truth_out: str = typer.Option("", "--truth-out", help="Synthetic source only: also write the scripted gestures as a truth file for `evaluate`."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of text."),
) -> None:
    """Record raw signal to a local file, to replay or evaluate later.

    A recording is raw biosignal data: sensitive, biometric-adjacent information about
    you. It is written only to the file you name, owner-only (mode 0600), and never sent
    anywhere. An existing file is never overwritten without --force. Ctrl-C stops early
    and keeps what was captured. A synthetic source needs no hardware.
    """
    from yazses.biosignal.cli_impl import run_record

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_record(
        cfg, data_dir, source=source, seconds=seconds, out=out, force=force, seed=seed,
        truth_out=truth_out, as_json=as_json))


@biosignal_app.command(
    "field-test",
    epilog=_examples(
        "yazses biosignal field-test                      guided: sit still, talk, chew, type, look around",
        "yazses biosignal field-test --minutes 10         a longer, steadier measurement",
        "yazses biosignal field-test --cues 16            16 cues per gesture instead of 8",
        "yazses biosignal field-test --json --out ft.json   machine-readable, and keep the counts",
    ),
)
def biosignal_field_test(
    source: str = typer.Option("", "--source", help="Test this source instead of [biosignal] source (synthetic | file:<path> | brainflow:<id>[:<port>] | thinkgear:<port>)."),
    minutes: float = typer.Option(0.0, "--minutes", min=0.0, max=120.0, help="Stretch or shrink the test to about this long (0 = the standard length)."),
    cues: int = typer.Option(8, "--cues", min=5, max=100, help="Cues per deliberate-gesture phase; each adds about 5 s per gesture."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of text."),
    out: str = typer.Option("", "--out", "-o", help="Also write the counts to this JSON file (owner-only; never overwrites)."),
) -> None:
    """Guided test of how often the switches fire by mistake during ordinary activity.

    Prompts on screen ask you to sit still, talk, chew, type and look around while the
    real detectors run on your signal. Afterwards you get the phantom activations per
    hour for each activity: the number that decides whether a switch is safe to leave on.
    Only those counts are reported or saved, never the signal. Nothing is typed or acted on.
    Only the switches turned on in [biosignal] are cued, and one that cannot fire on
    this source (a squeeze without a muscle channel or calibration, a blink or jaw clench
    on channels its detector does not read) is skipped with the reason.
    """
    from yazses.biosignal.cli_impl import run_field_test

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_field_test(
        cfg, data_dir, source=source, minutes=minutes, cues=cues, as_json=as_json, out=out))


@biosignal_app.command(
    "field-test-pool",
    epilog=_examples(
        "yazses biosignal field-test-pool ft-mon.json ft-tue.json   one result from two sessions",
        "yazses biosignal field-test-pool ft-*.json --json          the same, machine-readable",
    ),
)
def biosignal_field_test_pool(
    files: list[str] = typer.Argument(..., help="Result files written by `field-test --out` (or --json)."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of text."),
) -> None:
    """Pool several field-test results: add their counts and recompute the bounds.

    A short session bounds a rate only loosely; repeated sessions tighten it. Counts and
    usable seconds are summed and every rate and bound is computed again from the totals,
    including the exact Poisson upper bound for each activity. Pool one person and one
    configuration at a time: the files record neither. Reads only the named files, writes
    nothing; exit 2 when a file cannot be read, holds numbers no session could have
    written, or the results cannot be combined.
    """
    from yazses.biosignal.cli_impl import run_field_test_pool

    raise typer.Exit(run_field_test_pool(files, as_json=as_json))


@biosignal_app.command(
    "evaluate",
    epilog=_examples(
        "yazses biosignal evaluate                     scripted synthetic session, no hardware",
        "yazses biosignal evaluate --seconds 300 --seed 7 --json",
        "yazses biosignal evaluate --file session.csv --truth events.json   your own labelled recording",
    ),
)
def biosignal_evaluate(
    source: str = typer.Option("synthetic:mixed", "--source", help="synthetic[:emg|eeg|eog|mixed]; ignored with --file."),
    seconds: float = typer.Option(120.0, "--seconds", min=30.0, max=86400.0, help="Length of the synthetic session."),
    seed: int = typer.Option(0, "--seed", min=0, help="Seed for the scripted gestures and noise (same seed, same result)."),
    file: str = typer.Option("", "--file", help="Score this recording (CSV or .npz) instead; needs --truth."),
    truth: str = typer.Option("", "--truth", help='JSON list of events you labelled: [{"kind": "double_blink", "t": 12.3}].'),
    tolerance: float = typer.Option(0.3, "--tolerance", min=0.05, max=5.0, help="Seconds a detection may differ from the true time and still count."),
    emg: bool | None = typer.Option(None, "--emg/--no-emg", help="Include the muscle-squeeze switch (default on; needs a calibration profile)."),
    blink: bool | None = typer.Option(None, "--blink/--no-blink", help="Include the double-blink switch (default on)."),
    clench: bool | None = typer.Option(None, "--clench/--no-clench", help="Include the jaw-clench switch (default on)."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of a table."),
) -> None:
    """Score the detectors against known events: precision, recall, latency, false alarms per hour.

    Every detector is tested unless you turn it off (this ignores which are enabled in
    [biosignal]). Synthetic numbers show the pipeline is wired correctly, not how it
    will perform on your skin and electrodes; for that, use a labelled recording of
    yourself or `yazses biosignal report`.
    """
    from yazses.biosignal.cli_impl import run_evaluate

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_evaluate(
        cfg, data_dir, source=source, seconds=seconds, seed=seed, file=file, truth=truth,
        tolerance=tolerance, emg=emg, blink=blink, clench=clench, as_json=as_json))


@biosignal_app.command(
    "profile",
    epilog=_examples(
        "yazses biosignal profile          which board and channels, and how old",
        "yazses biosignal profile --json   the same, machine-readable",
    ),
)
def biosignal_profile(
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of text."),
) -> None:
    """Show the saved calibration profile: board, channels, age. Never an amplitude.

    The thresholds describe your body, so they are not printed (or logged) anywhere.
    """
    from yazses.biosignal.cli_impl import run_profile_show

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_profile_show(cfg, data_dir, as_json=as_json))


@biosignal_app.command(
    "profile-clear",
    epilog=_examples(
        "yazses biosignal profile-clear          ask first, then delete the profile",
        "yazses biosignal profile-clear --yes    delete without asking",
    ),
)
def biosignal_profile_clear(
    yes: bool = typer.Option(False, "--yes", "-y", help="Delete without asking."),
) -> None:
    """Delete the saved calibration profile.

    The muscle-squeeze switch stays off until you run `yazses biosignal calibrate` again.
    Only the profile file is removed; the activation counters used by `report` are kept.
    """
    from yazses.biosignal.cli_impl import run_profile_clear

    cfg, data_dir = _biosignal_context()
    raise typer.Exit(run_profile_clear(cfg, data_dir, yes=yes))


@biosignal_app.command(
    "check-source",
    epilog=_examples(
        "yazses biosignal check-source                       the configured source, 5 s",
        "yazses biosignal check-source lsl:type=EEG -s 20    an LSL stream for 20 s",
        "yazses biosignal check-source file:session.edf --json",
    ),
)
def biosignal_check_source(
    source: str = typer.Argument("", help="Source spec; defaults to [biosignal] source, else synthetic."),
    seconds: float = typer.Option(5.0, "--seconds", "-s", help="How long to drive the source."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of a report."),
) -> None:
    """Check that a device or recording keeps the source contract the detectors rely on.

    Opens the source for a few seconds and checks start/stop, the declared channels and
    sample rate, block shapes, timestamps, gaps and rate accuracy. Use it when bringing up
    a new board or driver. Exit 1 if any check fails.

    For a `thinkgear:` source it also summarises the protocol health it saw (contact
    reports, rejected packets, trusted reads). That summary does not change the exit code
    and does not show that the waveform or a gesture is usable.
    """
    from yazses.biosignal.cli_impl import run_check_source

    cfg, _data_dir = _biosignal_context()
    raise typer.Exit(run_check_source(cfg, source=source, seconds=seconds, as_json=as_json))


@biosignal_app.command(
    "boards",
    epilog=_examples(
        "yazses biosignal boards          boards known to work, with their ids",
        "yazses biosignal boards --json   the same, machine-readable",
    ),
)
def biosignal_boards(
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object instead of a table."),
) -> None:
    """List the EEG/EMG boards the switches are known to work with and their BrainFlow ids.

    Use the id in `[biosignal] source = "brainflow:<id>[:<serial port>]"`. Needs no hardware.
    """
    from yazses.biosignal.cli_impl import run_boards

    raise typer.Exit(run_boards(as_json=as_json))


@app.command(
    rich_help_panel=_LEARNING,
    epilog=_examples(
        "yazses tune                     dry-run: print proposed config changes",
        "yazses tune --apply             review and write approved changes",
        "yazses tune --limit 200         only the 200 most recent clips (much faster)",
        "yazses tune --no-retranscribe   skip the slower re-transcription pass",
    ),
)
def tune(
    apply: bool = typer.Option(False, "--apply", help="Review and apply proposals interactively."),
    retranscribe: bool = typer.Option(
        True, "--retranscribe/--no-retranscribe",
        help="Re-transcribe captured audio with a larger model to find errors.",
    ),
    limit: int = typer.Option(
        0, "--limit", min=0,
        help="Re-transcribe only the N most recent clips (0 = all). Budget roughly "
             "10 s per clip on a laptop CPU — measured at 9.6 s with small.en — and a "
             "corpus at the default 500 MB cap holds ~1500, so a full run is several "
             "hours, not one. This is the middle ground between that and "
             "--no-retranscribe.",
    ),
) -> None:
    """Analyze the learning corpus and propose accuracy improvements.

    Dry-run by default: prints proposed config changes (vocabulary, VAD
    threshold, model, disfluency rules, SLM few-shots). Use --apply to choose
    which to write to config.toml.
    """
    from yazses.config import load_config
    from yazses.learning.capture import open_store
    from yazses.learning.tuner import run_tune

    platform = get_platform()
    data_dir = platform.paths.data_dir
    if not (data_dir / "corpus.db").exists():
        typer.echo(
            "No corpus yet. Enable it with `yazses features enable learning` "
            f"(writes `[learning] enabled = true` to {platform.paths.config_file}), "
            "then dictate for a while.",
            err=True,
        )
        raise typer.Exit(1)

    cfg = load_config(platform.paths.config_file)
    # The patterns matter here specifically: --retranscribe writes `retx_text`, a fresh
    # transcription of the same audio the user added them to scrub.
    with _explaining_a_damaged_corpus():
        store = open_store(
            data_dir,
            tuple(cfg.learning.redact_patterns),
            cfg.meeting.participants_dir,
        )

    transcribe_fn = None
    if retranscribe:
        from yazses.stt.faster_whisper import FasterWhisperEngine

        typer.echo(f"Loading re-transcription model '{cfg.learning.tune_model}'...")
        engine = FasterWhisperEngine(
            model_name=cfg.learning.tune_model,
            device=cfg.stt.device,
            compute_type=cfg.stt.compute_type,
            # `[stt] language` reaches the decoder only through this argument, and it
            # defaults to "en". Without it, a re-transcription meant to be *ground
            # truth* was decoded in the wrong language, and every proposal `tune` drew
            # from it — vocabulary, thresholds, the model itself — was drawn from noise.
            language=cfg.stt.language,
        )
        transcribe_fn = engine.transcribe

    with _explaining_a_damaged_corpus():
        try:
            run_tune(
                store,
                cfg,
                platform.paths.config_file,
                data_dir / "few_shots.toml",
                do_apply=apply,
                do_retranscribe=retranscribe,
                transcribe_fn=transcribe_fn,
                echo=typer.echo,
                confirm=typer.confirm,
                # 0 means "all", which `retranscribe` spells as None. Passing 0 through
                # would mean "re-transcribe nothing" and look like a silent no-op.
                limit=limit or None,
            )
        finally:
            store.close()


@app.command(
    name="mcp-server",
    rich_help_panel=_REMOTE,
    epilog=_examples(
        "yazses mcp-server        speak MCP on stdin/stdout (for an agent to spawn)",
    ),
)
def mcp_server() -> None:
    """Expose YazSes to another agent over MCP, on stdin/stdout (ADR-020).

    Not a service you leave running: an MCP client *spawns* this as a child
    process and talks to it over pipes. There is no port, no bind address and
    nothing another machine can reach — the same structural property as YazSes's
    own Unix-socket IPC, which is why ADR-020 chose stdio over HTTP for a daemon
    that holds a live microphone.

    The tools it offers:

    - `transcribe` turns an audio or video file into text on this machine.
      Always offered.
    - `ask_human` lets an agent ask you a question out loud and get your spoken
      answer back. It needs the daemon running, an hourly budget limits it, and
      it is offered only when `[mcp] ask_human = true`.

    Point an MCP client at it with:

        {"command": "yazses", "args": ["mcp-server"]}
    """
    from yazses.config import load_config
    from yazses.mcp.server import serve

    platform = get_platform()
    raise typer.Exit(serve(load_config(platform.paths.config_file)))


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples(
        "yazses transcribe talk.mp3                          transcribe → talk.txt beside it",
        "yazses transcribe talk.mp3 -o notes.txt             choose the output path",
        "yazses transcribe lecture.mp3 --format srt          subtitle file with timestamps",
        "yazses transcribe lecture.mp3 -f md                 Markdown (also: vtt, json)",
        "yazses transcribe talk.mp3 --model small.en         more accurate, slower model",
        "yazses transcribe talk.fr.m4a --language translate  any language → English text",
        "yazses transcribe mtg.m4a --diarize                 tag speakers: 'Speaker 1: …'",
        "yazses transcribe mtg.m4a --diarize --speakers 3    force an exact speaker count",
        "yazses transcribe mtg.wav --diarize --names 'Alice,Bob,Carol'   name them in order",
        "yazses transcribe mtg.wav --diarize --rename speaker_0=Alice    name one speaker",
        "yazses transcribe mtg.m4a --download-models         fetch the ~45 MB diarize models, then exit",
    ),
)
def transcribe(
    audio_file: Optional[Path] = typer.Argument(
        None, exists=True, dir_okay=False, readable=True,
        help="Audio file to transcribe (wav/mp3/m4a/ogg/flac/opus/mp4…).",
    ),
    fmt: str = typer.Option(
        "txt", "--format", "-f",
        help="Output format: txt (default) | md | srt | vtt | json (srt/vtt add timestamps)."),
    diarize: Optional[bool] = typer.Option(
        None, "--diarize/--no-diarize",
        help="Tag who said what with local speaker models (needs the diarization extra)."),
    speakers: int = typer.Option(
        0, "--speakers", help="Force an exact speaker count (0 = auto-detect)."),
    min_speakers: int = typer.Option(
        0, "--min-speakers",
        help="Ignored by the default sherpa diarizer — only the pyannote backend "
             "reads a lower bound (optional `diarization-pyannote` extra). The run "
             "warns and continues. Use --speakers to constrain the count."),
    max_speakers: int = typer.Option(
        0, "--max-speakers",
        help="Force exactly this many speakers on the shipped diarizer (same as "
             "--speakers). 0 = auto-detect."),
    names: Optional[str] = typer.Option(
        None, "--names",
        help="Comma list mapped to speakers in order of first appearance: 'Alice,Bob,Carol'."),
    rename: Optional[list[str]] = typer.Option(
        None, "--rename",
        help="Explicit speaker→name map, repeatable: --rename speaker_0=Alice --rename speaker_1=Bob."),
    language: Optional[str] = typer.Option(
        None, "--language",
        help="Spoken language as a Whisper code -- 'en' (default), 'fa', 'de'; '' auto-detects; "
             "'translate' renders any-language audio into English text. A non-English code "
             "needs a multilingual model (drop the .en suffix)."),
    model: Optional[str] = typer.Option(
        None, "--model",
        help="STT model override, e.g. base.en (fast) or small.en (more accurate). Default: your config model."),
    out: Optional[str] = typer.Option(
        None, "--out", "-o", help="Output file path (default: sidecar <audio_file>.<format>)."),
    download_models: bool = typer.Option(
        False, "--download-models",
        help="Download the ~45 MB sherpa diarization models, then exit (no transcription)."),
) -> None:
    """Transcribe an audio file to text — fully offline, on your machine.

    Runs faster-whisper (the same local Whisper STT engine as live dictation)
    over any audio/video file and writes a sidecar next to it (talk.mp3 →
    talk.txt). No cloud, no network, no account — the audio and the transcript
    never leave this computer.

    Input formats: wav, mp3, m4a, ogg, flac, opus, mp4 and most other
    ffmpeg-decodable media (decoded to 16 kHz mono; no extra dependency).

    Output formats (-f / --format): txt (default), md, srt, vtt, json.
    srt/vtt carry timestamps for subtitles. The model defaults to your STT
    config; override per-run with --model (e.g. small.en for better accuracy).
    --language translate transcribes non-English audio into English text.

    With --diarize it also tags who said what, using local sherpa-onnx speaker
    models (install the `diarization` extra, then fetch the ~45 MB of models
    once with --download-models; a diarized run does not download them, and
    without them writes a plain transcript and says so). Each utterance is
    then prefixed by a speaker label; provide --names (positional) or
    --rename (explicit map) to use real names, force the count with
    --speakers, or let an enrolled voiceprint name you ("You"). Everything
    stays on this machine; speaker naming stores no new data and never enrolls
    anyone automatically.
    """
    import dataclasses

    from yazses.config import load_config
    from yazses.recimport.output import write_transcript
    from yazses.recimport.render import VALID_FORMATS, render_transcript

    fmt = (fmt or "txt").lower()
    if fmt not in VALID_FORMATS:
        typer.echo(f"Unknown --format {fmt!r}; expected one of {', '.join(VALID_FORMATS)}.", err=True)
        raise typer.Exit(1)

    # Refused before any config or model is touched. A bare unknown name would otherwise
    # fail inside the decoder with a suggestion (`yazses model download <name>`) that
    # cannot work for a name that is not a Whisper model. A hub id (org/repo) or a local
    # folder is a valid faster-whisper model, so it is let through to the loader.
    from yazses.stt.download import WHISPER_MODELS, is_whisper_model

    if model and not is_whisper_model(model) and "/" not in model and not Path(model).exists():
        typer.echo(
            f"Unknown --model {model!r}. Valid Whisper models: "
            f"{', '.join(sorted(WHISPER_MODELS))} (or a Hugging Face id like org/repo).",
            err=True)
        raise typer.Exit(2)

    # 0 means auto-detect. Any other value below zero is meaningless, and it was not
    # refused: both diarizers read a non-positive count as "no count", so `--speakers -3`
    # silently ran auto-detection.
    for flag, count in (("--speakers", speakers), ("--min-speakers", min_speakers),
                        ("--max-speakers", max_speakers)):
        if count < 0:
            typer.echo(
                f"{flag} must be 0 (auto-detect) or a positive speaker count, not {count}.",
                err=True)
            raise typer.Exit(2)

    # A --rename without "=" was dropped without a word. Refused before the model loads.
    rename_map = _parse_pairs(rename)

    # get_paths(), not get_platform(): transcribing a file needs a config
    # location and nothing else from the platform layer. Routing it through the
    # backend made it raise UnsupportedPlatformError on an OS without one —
    # while that very error told the user `yazses transcribe` still worked here.
    paths = get_paths()
    cfg = load_config(paths.config_file)
    ri = cfg.recimport

    if download_models:
        # Optional above, required here. `--download-models` exits before any
        # transcription and is what the tool tells you to run when diarization is
        # unavailable — with a required argument, that advice could not be
        # followed at all ("Missing argument 'audio_file'").
        from yazses.recimport.download import download_models as _dl

        try:
            _dl(ri, echo=typer.echo)
        except Exception as exc:  # pragma: no cover - network/tooling dependent
            typer.echo(f"Model download failed: {exc}", err=True)
            raise typer.Exit(1)
        return

    if audio_file is None:
        typer.echo(
            "Missing argument 'audio_file'. Pass a file to transcribe, or use "
            "`yazses transcribe --download-models` to fetch the diarization models.",
            err=True,
        )
        raise typer.Exit(2)

    # Checked before the model loads: a destination that cannot work should not cost a
    # transcription, and one that is the recording itself would destroy it.
    out_path = Path(out) if out else Path(audio_file).with_suffix("." + fmt)
    if out_path.exists() and out_path.samefile(audio_file):
        typer.echo(
            f"Refusing to write the transcript over the input file {audio_file}. "
            "Choose another path with --out.", err=True)
        raise typer.Exit(2)
    if why := _output_refusal(out_path, paths):
        typer.echo(f"{why} Choose another path with --out.", err=True)
        raise typer.Exit(2)
    if out_path.is_dir() or not out_path.parent.is_dir():
        typer.echo(
            f"Cannot write to {out_path}: --out must name a file in an existing folder.",
            err=True)
        raise typer.Exit(2)

    want_diarize = ri.diarize if diarize is None else diarize
    eff = dataclasses.replace(
        ri,
        diarize=want_diarize,
        max_speakers=speakers or max_speakers or ri.max_speakers,
        min_speakers=min_speakers or ri.min_speakers,
        output_format=fmt,
        model=model or ri.model,
        # `is None`, not `or`: `--language ""` is the documented way to auto-detect.
        language=ri.language if language is None else language,
    )

    # `--min-speakers` is read only by recimport/pyannote_backend.py, which ships
    # behind the optional `diarization-pyannote` extra rather than by default. (An
    # earlier version of this comment said the adapter was not shipped at all, and
    # so did the message below -- it has shipped since 90c801f. Telling someone no
    # backend honours a floor stops them installing the one that does.) The default
    # `sherpa` diarizer reads max_speakers alone, so a lower bound silently does
    # nothing -- said here, before a long transcription, rather than after it.
    if want_diarize and min_speakers and (eff.backend or "sherpa").strip().lower() != "pyannote":
        typer.echo(
            f"Note: --min-speakers is ignored by the '{eff.backend}' diarizer; only the "
            "pyannote backend honours a lower bound. Install the optional "
            "'diarization-pyannote' extra and set [recimport] backend = \"pyannote\" "
            "to use one, or use --speakers to force an exact count.", err=True)

    # Said here rather than after the transcription, for the same reason as the note
    # above: on a long recording the run is measured in minutes, and advice that
    # arrives with the result costs a second pass.
    from yazses.recimport.factory import speaker_count_advice

    if hint := speaker_count_advice(
        eff, "Pass `--speakers N` if you know how many people are on the recording."
    ):
        typer.echo(f"Note: {hint}", err=True)

    # Built by the pipeline's own builder rather than here, so this path cannot drift
    # from the one `yazses meeting` uses. It also carries `--language` into the decoder,
    # which this call site did not: the flag set `task` for "translate" and was
    # otherwise inert, so `--language fa` transcribed Persian audio as English.
    #
    # The model name echoed here comes from the same pure rule the builder uses
    # (`stt/decoder_settings.py`), so the line cannot name a model other than the one
    # that loads -- e.g. when `[stt] model` names a Parakeet checkpoint Whisper cannot
    # load and the file decode falls back.
    from yazses.recimport.pipeline import _build_engine
    from yazses.stt.decoder_settings import file_decoder_settings
    from yazses.stt.errors import LanguageUnsupportedError, ModelUnavailableError

    typer.echo(f"Loading model '{file_decoder_settings(cfg.stt, eff).model}'…", err=True)
    try:
        engine = _build_engine(eff, stt=cfg.stt)
    except LanguageUnsupportedError as exc:
        # Refused, not transcribed as English (#515): a transcript of Persian audio
        # written in fluent English is the output nobody can tell is wrong.
        typer.echo(str(exc), err=True)
        typer.echo("Pass --model with a multilingual checkpoint, e.g. --model small.", err=True)
        raise typer.Exit(2) from None
    except ModelUnavailableError as exc:
        # The model is absent and could not be fetched. The exception's text is already
        # the full remedy, so it is the whole output; the traceback is kept at DEBUG.
        import logging

        logging.getLogger("yazses").debug("transcribe: model unavailable", exc_info=True)
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None

    # Speaker naming: parse explicit maps; load the enrolled voiceprint (→ "You").
    name_list = [n.strip() for n in names.split(",")] if names else None
    embedder, profiles = None, None
    if want_diarize and eff.name_from_voiceprints:
        embedder, profiles = _load_voiceprints(cfg, paths)
        if profiles:
            typer.echo(
                "Speaker naming uses voiceprints stored only on this machine; "
                "unrecognised speakers stay labelled 'Speaker N'.", err=True)

    from yazses.recimport.pipeline import transcribe_file

    if want_diarize:
        typer.echo("Transcribing and diarizing…", err=True)
    else:
        typer.echo("Transcribing…", err=True)
    try:
        result = transcribe_file(
            str(audio_file), eff,
            names=name_list, renames=rename_map,
            engine=engine, embedder=embedder, profiles=profiles,
        )
    except Exception as exc:
        typer.echo(f"Transcription failed: {exc}", err=True)
        raise typer.Exit(1)

    if result.diarization_error:
        typer.echo(
            f"Note: speaker labelling failed ({result.diarization_error}); wrote a plain "
            "transcript.", err=True)
    elif want_diarize and not result.diarized:
        typer.echo(
            "Note: diarization was unavailable (install the `diarization` extra and run "
            "`yazses transcribe --download-models`); wrote a plain transcript.", err=True)

    # A --rename naming a speaker who is not in the recording renamed nobody. Silently
    # doing nothing leaves the user reading "Speaker 1" and guessing why, so name the
    # keys that matched nothing and list the ones that exist.
    if rename_map:
        from yazses.recimport.naming import unmatched_renames

        stray = unmatched_renames(result.utterances, rename_map)
        if stray:
            present = sorted({u.speaker for u in result.utterances if u.speaker})
            typer.echo(
                f"Note: --rename {', '.join(stray)} matched no speaker in this recording"
                + (f"; it has {', '.join(present)}." if present else "."),
                err=True,
            )

    text = render_transcript(result, fmt)
    try:
        write_transcript(out_path, text)
    except (OSError, UnicodeError) as exc:
        # The decode may have taken an hour. Put the text where it can still be saved.
        typer.echo(
            f"Could not write {out_path}: {exc}. The transcript follows on standard "
            "output so it is not lost.", err=True)
        # As bytes: a redirected stream's own encoding (cp1252, C locale) may not
        # hold the text, and failing here would lose it.
        typer.echo(text.encode("utf-8", "replace"), nl=False)
        raise typer.Exit(1)
    n_spk = len({u.speaker for u in result.utterances if u.speaker})
    summary = f" ({n_spk} speaker{'s' if n_spk != 1 else ''})" if result.diarized else ""
    typer.echo(f"Wrote {out_path}{summary}")

    # Nothing was recognised. Say so: "Wrote transcript.txt" over an empty file is the
    # silent failure this project spends its earcons and guards avoiding, and it lands
    # on the surface where most people meet YazSes working for the first time.
    #
    # Tested on `result.utterances` rather than on the rendered text, because the text
    # is not empty for every format -- a VTT with no cues is still "WEBVTT\n", so a
    # check on the string would stay quiet for exactly one of the five.
    if not result.utterances:
        typer.echo(
            f"Note: no speech was recognised, so {out_path.name} is empty. Common "
            "causes: the file holds music or silence; it is speech in another language "
            "while the model is English-only (`[stt] model` ending in `.en`); or the "
            "audio decoded to nothing. `yazses doctor` reports the configured model.",
            err=True,
        )

    # Silence that produced *words* -- the case the note above cannot see, because the
    # transcript is not empty. Two seconds of digital silence decodes to "You", with a
    # start and an end time, and nothing about that output marks it as invented. The
    # evidence is in the input, so that is where it is measured.
    elif result.silent_input:
        typer.echo(
            f"Note: the audio carries no signal, so the text in {out_path.name} was "
            "produced from silence and is not trustworthy -- speech models answer "
            "silence with confident invented words rather than nothing. Common causes: "
            "the microphone was muted, another application held the input device, or "
            "the wrong device was recorded. `yazses audio devices` lists the inputs.",
            err=True,
        )

    # Sound was recorded and none of it is speech. The peak test above cannot see
    # this -- a quiet room sits far above its floor -- yet it hallucinates just the
    # same: four seconds of faint hiss decodes to the single word "You". Kept apart
    # from the note above because the remedy is different: nothing here is wrong
    # with the input device, the file simply does not hold speech.
    elif result.no_speech:
        typer.echo(
            f"Note: sound was recorded but a speech detector found no speech in it, so "
            f"the text in {out_path.name} was invented rather than heard -- speech "
            "models answer non-speech audio with confident words rather than nothing. "
            "Common causes: the file holds music or room noise, the recording captured "
            "the wrong source, or the speech is too faint to detect. Play the file back "
            "to check before trusting the transcript.",
            err=True,
        )

    # A separate `if`, deliberately outside the chain above: this is not a fourth way
    # for a transcript to be empty or invented. The words are real and correctly heard;
    # only the names attached to them are wrong, so it can and must be reported
    # alongside a transcript that is otherwise worth keeping.
    if result.attribution_suspect:
        typer.echo(
            f"Note: {result.attribution_suspect} Re-run with `--speakers N` to give the "
            "number of people who spoke -- on this backend that is an exact cluster "
            "count, so it replaces the estimate rather than capping it. The words "
            f"themselves are unaffected; only the speaker labels in {out_path.name} are.",
            err=True,
        )

    # `transcribe` is where most people meet this project working for the first time --
    # it is the one path that needs no microphone, no hotkey and no re-login, so it is
    # also what the container and Codespace trials run. An empty transcript is not the
    # moment to ask them for a star.
    _maybe_point_at_project(
        paths.data_dir,
        succeeded=bool(result.utterances) and not result.silent_input and not result.no_speech,
    )


def _load_voiceprints(cfg, paths):
    """Return (embedder, {name: embedding}) from the enrolled voiceprint, or (None, None).

    Takes `paths`, not a `Platform`: it only ever needed the data directory, and
    depending on a backend for that made `yazses transcribe` unusable on an OS
    without one.
    """
    try:
        from yazses.learning.crypto import Cipher, MissingKeyError, load_or_create_key
        from yazses.voiceprint.factory import build_embedder
        from yazses.voiceprint.store import load_voiceprint

        embedder = build_embedder(cfg.voiceprint)
        if embedder is None:
            return None, None
        if not (paths.data_dir / "voiceprint.enc").exists():
            return embedder, None
        try:
            key = load_or_create_key(paths.data_dir)
        except MissingKeyError as exc:
            typer.echo(f"Your voiceprint is not used: {exc}", err=True)
            return embedder, None
        cipher = Cipher(key)
        emb = load_voiceprint(paths.data_dir / "voiceprint.enc", cipher)
        if emb is None:
            return embedder, None
        return embedder, {"You": emb.vector}
    except Exception:  # pragma: no cover - optional/beckend dependent
        return None, None


@contextmanager
def _explaining_a_damaged_corpus():
    """Turn a damaged database or key into one sentence instead of a traceback."""
    from yazses.learning.store import damage_advice

    try:
        yield
    except Exception as exc:
        if (advice := damage_advice(exc)) is None:
            raise
        typer.echo(advice, err=True)
        raise typer.Exit(1) from exc


@corpus_app.command(
    "status",
    epilog=_examples("yazses corpus status    show corpus location, event counts, size, and date range"),
)
def corpus_status() -> None:
    """Show the learning corpus size, event counts, and date range."""
    import datetime as _dt

    from yazses.learning.capture import open_store

    platform = get_platform()
    data_dir = platform.paths.data_dir
    if not (data_dir / "corpus.db").exists():
        from yazses.learning.store import has_corpus

        if has_corpus(data_dir):
            typer.echo(
                f"Corpus files without a database are in {data_dir}. "
                "`yazses corpus destroy --i-mean-it` deletes them."
            )
            return
        typer.echo("No corpus yet (learning capture is off or unused).")
        return
    with _explaining_a_damaged_corpus():
        store = open_store(data_dir, without_text=True)
        try:
            s = store.stats()
        finally:
            store.close()

    def _fmt(ts):
        return _dt.datetime.fromtimestamp(ts).isoformat(timespec="seconds") if ts else "-"

    # The size used to print bare, with nothing to compare it against -- so a corpus
    # sitting exactly on its cap, evicting the oldest events on every capture, looked
    # identical to one with room to spare.
    from yazses.config import load_config
    from yazses.learning.store import capacity_line

    lc = load_config(platform.paths.config_file).learning
    size_text, warning = capacity_line(s.size_bytes, lc.max_corpus_mb, lc.retention_days)

    typer.echo(f"  location:  {data_dir}")
    typer.echo(f"  events:    {s.count} ({s.discarded} discarded, {s.wrong} flagged wrong)")
    typer.echo(f"  size:      {size_text}")
    if warning:
        typer.echo(f"  ⚠          {warning}")
    typer.echo(f"  range:     {_fmt(s.oldest_ts)} → {_fmt(s.newest_ts)}")


@corpus_app.command(
    "forget",
    epilog=_examples("yazses corpus forget -m 10    delete the last 10 minutes of events"),
)
def corpus_forget(
    minutes: float = typer.Option(..., "--minutes", "-m", help="Delete events from the last N minutes."),
) -> None:
    """Delete recently captured events (e.g. after dictating something private)."""
    from yazses.learning.capture import open_store

    _require_positive(minutes, "--minutes")
    platform = get_platform()
    data_dir = platform.paths.data_dir
    if not (data_dir / "corpus.db").exists():
        from yazses.learning.store import forget_without_database, has_corpus

        if not has_corpus(data_dir):
            typer.echo("No corpus to forget from.")
            return
        n = forget_without_database(data_dir, minutes)
        typer.echo(
            f"No corpus database. Removed {n} leftover file(s) from the last "
            f"{minutes:g} minute(s)."
        )
        if has_corpus(data_dir):
            typer.echo(
                "Other corpus files remain. `yazses corpus destroy --i-mean-it` deletes them."
            )
        return
    with _explaining_a_damaged_corpus():
        store = open_store(platform.paths.data_dir, without_text=True)
        try:
            n = store.forget(minutes)
        finally:
            store.close()
    typer.echo(f"Forgot {n} event(s) from the last {minutes:g} minute(s).")


@corpus_app.command(
    "destroy",
    epilog=_examples("yazses corpus destroy --i-mean-it    delete corpus.db and the audio clips"),
)
def corpus_destroy(
    confirm: bool = typer.Option(False, "--i-mean-it", help="Required: confirm the irreversible delete."),
) -> None:
    """Irreversibly delete the corpus database (corpus.db) and its audio clips (clips/).

    Also deletes few_shots.toml, the utterances `yazses tune` copied from the corpus.
    Files are unlinked, not overwritten. The key (corpus.key, which also protects your
    voiceprints), meeting transcripts, scratch notes and settings stay, including words
    `yazses tune --apply` wrote to config.toml. Works on a damaged corpus. Does nothing
    when there is no database, clip or few-shot file.
    """
    from yazses.learning.store import destroy_files, has_corpus

    platform = get_platform()
    if not confirm:
        typer.echo("Refusing without --i-mean-it (this is irreversible).", err=True)
        raise typer.Exit(1)
    if not has_corpus(platform.paths.data_dir):
        typer.echo("No corpus to destroy.")
        return
    try:
        destroy_files(platform.paths.data_dir)
    except PermissionError as exc:
        typer.echo(
            f"Could not delete {exc.filename}: it is in use or not writable. "
            "Run `yazses stop`, then this command again.",
            err=True,
        )
        raise typer.Exit(1) from exc
    typer.echo("Learning corpus destroyed.")


@app.command(
    rich_help_panel=_DICTATION,
    epilog=_examples("yazses test    focus an editor first, then watch for 'YazSes OK'"),
)
def test() -> None:
    """End-to-end self-test: confirm the injector works without speaking.

    Focus a text editor first; this command types `YazSes OK` into the
    focused window. If you see those words appear, injection is working.
    """
    platform = get_platform()
    typer.echo(f"Platform: {platform.name}")
    typer.echo(f"Hotkey:   {_resolved_hotkey(platform)}")
    typer.echo(f"Config:   {platform.paths.config_file}")
    typer.echo("")
    typer.echo("Focus a text editor or browser address bar.")
    typer.echo("Typing 'YazSes OK' into the focused window in 3 seconds...")
    import time

    for i in range(3, 0, -1):
        typer.echo(f"  {i}...")
        time.sleep(1)

    # If the daemon's running, route through it (closer to real hold-to-talk
    # path); otherwise fall back to a local injector.
    client = platform.ipc_client_factory(platform.paths.ipc_socket)
    if client.is_reachable():
        typer.echo("Routing through running daemon over IPC.")
        try:
            result = client.call("inject", text="YazSes OK")
        except IpcTimeoutError:
            raise  # it may still be typing: a local fallback could type it twice
        except IpcCallError as exc:
            typer.echo(f"Daemon inject failed ({exc}); falling back to local.")
        else:
            if isinstance(result, dict) and result.get("ok") is False:
                typer.echo(
                    f"Nothing was typed: {result.get('reason') or 'the daemon refused'}",
                    err=True,
                )
                raise typer.Exit(1)
            typer.echo(f"Result: {result}")
            return

    from yazses.config import load_config
    from yazses.inject.auto import apply_injection_config, describe_injector

    apply_injection_config(load_config(platform.paths.config_file).injection)
    try:
        injector = platform.injector_factory()
        typer.echo(f"Local injector: {describe_injector(injector)}")
        injector.inject("YazSes OK")
    except Exception as exc:  # noqa: BLE001
        raise _injection_failed(exc) from None
    typer.echo("Done. If you saw 'YazSes OK' appear, injection works.")


def main() -> None:
    """Console-script entry point.

    Wraps the Typer app solely to turn `UnsupportedPlatformError` into a readable
    message instead of a traceback. On a system with no backend — Solaris, Haiku,
    anything unforeseen — the pure-CPU half of YazSes still works (`transcribe`,
    the text commands), and a stack trace tells the user none of that. Click's
    standalone mode only converts its own exception types, so this has to sit
    outside it.
    """
    from yazses.cli_help import apply as escape_help_sections
    from yazses.platform.base import UnsupportedPlatformError
    from yazses.system.streams import ensure_printable_streams

    # Before anything prints. On Windows a redirected stdout is cp1252, which cannot
    # encode the arrow, the warning sign or the box rule this CLI prints everywhere --
    # so `yazses doctor > log.txt` and `yazses features | findstr x` aborted with
    # UnicodeEncodeError on a real Windows host. See the function's own docstring.
    ensure_printable_streams()

    # Rich parses `[meeting]` in a help string as a style tag and drops it, so twelve
    # commands named a config key without naming its section. Escaped here rather
    # than in the source strings, so the generators that read those strings raw --
    # the docs page and the man page -- keep seeing what was written.
    escape_help_sections(app)

    try:
        app()
    except UnsupportedPlatformError as exc:
        typer.secho(f"\n{exc}\n", fg=typer.colors.RED, err=True)
        raise SystemExit(2) from None


if __name__ == "__main__":  # pragma: no cover - exercised by `python -m yazses.cli`
    # `python -m yazses.cli --version` printed nothing and exited 0 without this.
    #
    # That matters more than it looks: `-m yazses.cli` is the documented last-resort
    # launch path -- the one `tray/launch.py` and `settingsui/app.py::_run_restart`
    # fall back to when there is no console script to be found -- and it silently did
    # nothing on every install that actually needed it. A fallback that fails quietly
    # is worse than no fallback, because the code above it reports success.
    main()
