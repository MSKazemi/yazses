"""`yazses doctor` — diagnostics for the active platform.

Permission checks delegate to platform.permissions. Linux-specific extras
(X11/Wayland session, injection tool availability) remain inline here for now;
when Mac and Windows ship they grow their own extras blocks.
"""

from __future__ import annotations

import importlib.util
import os
import platform as platform_module  # `platform` is a local in run_doctor (the Platform bundle)
import re
import shlex
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import replace
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version
from pathlib import Path

from yazses.platform import PermissionState, get_platform
from yazses.platform.base import (
    BSD_PREFIXES,
    LINUX_PLATFORM_NAME,
    MACOS_PLATFORM_NAME,
    WINDOWS_PLATFORM_NAME,
)
from yazses.system import streams
from yazses.system.intel_macos import ceiling_advice
from yazses.system.miclevel import LevelStats
from yazses.system.snap import in_strict_snap, keyboard_capture_advice

# (name, status, detail) — status is "OK" | "FAIL" | "SKIP" | "WARN"
_Check = tuple[str, str, str]


def _tool(label: str, *, required: bool) -> _Check:
    found = bool(shutil.which(label))
    if found:
        return (f"  {label}", "OK", "found")
    if required:
        return (f"  {label}", "FAIL", "not installed")
    return (f"  {label}", "SKIP", "not needed on this session type")


# Wayland compositors where `wtype` is blocked (no virtual-keyboard protocol),
# so keystroke injection requires ydotool + a running ydotoold.
_UINPUT_ONLY_DESKTOPS = ("gnome", "kde", "plasma", "cinnamon", "unity", "mate", "xfce", "lxqt")


def _binary_runs(cmd: list[str]) -> bool:
    """True when *cmd* executes and exits 0 within a short timeout.

    Distinguishes "the binary is on PATH" from "the binary actually runs" — a
    bundle that ships an executable without its shared libraries exits 127
    (loader error) even though ``shutil.which`` finds it.
    """
    import subprocess

    try:
        r = subprocess.run(cmd, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _clipboard_injection_check(is_wayland: bool) -> _Check:
    """The verdict for a forced ``[injection] backend = clipboard``.

    `ClipboardInjector` copies and then presses Ctrl+V, with one tool for each half:
    ``wl-copy`` and then ydotool or wtype on Wayland, ``xclip`` and then ``xdotool``
    otherwise. A copy tool alone leaves every dictation on the clipboard, untyped.
    """
    from yazses.inject.auto import ydotool_ready

    copy_tool = "wl-copy" if is_wayland else "xclip"
    if not shutil.which(copy_tool):
        return ("Injection", "FAIL",
                f"`[injection] backend = clipboard` but {copy_tool} is not installed "
                "(wl-copy on Wayland, xclip on X11) — run `yazses setup`")
    if is_wayland:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        wtype_works = shutil.which("wtype") and not any(
            d in desktop for d in _UINPUT_ONLY_DESKTOPS
        )
        can_paste = ydotool_ready() or bool(wtype_works)
    else:
        can_paste = bool(shutil.which("xdotool"))
    if not can_paste:
        return ("Injection", "FAIL",
                "`[injection] backend = clipboard` copies your words but nothing here can "
                "press Ctrl+V, so you have to paste them yourself — run `yazses setup`")
    return ("Injection", "OK",
            "clipboard paste — forced by `[injection] backend = clipboard`; "
            "a no-op in terminals, where Ctrl+V is literal")


def _portal_consented(configured: str, consent: str) -> bool:
    """Whether `get_injector` may take the RemoteDesktop portal, by its own rule."""
    from yazses.inject import registry

    backend = registry.by_value("portal")
    assert backend is not None  # the table always carries it
    return registry.has_consent(backend, registry.Env.detect(configured, consent=consent))


def _injection_readiness(
    is_wayland: bool, is_x11: bool, configured: str = "auto", consent: str = "ask"
) -> list[_Check]:
    """Report whether keystroke injection will actually work, with the fix.

    *configured* is ``[injection] backend``. It has to be here, because this check used
    to answer a different question from the one its output reads as: it probed the
    session and the installed tools, and printed ``Injection: xdotool (X11)`` as though
    naming the backend in use. `inject.auto.get_injector` consults the setting, so on a
    machine with ``backend = "clipboard"`` the daemon typed through `ClipboardInjector`
    while `doctor` -- the command whose whole job is to tell you what your system is
    doing -- named xdotool. Two of the three disagreements were silent in both
    directions:

    * ``clipboard`` short-circuits before any probe, so every environment verdict below
      it was irrelevant;
    * ``wtype`` on X11 cannot be honoured at all (it speaks the Wayland
      virtual-keyboard protocol), and nothing said so -- the setting simply did nothing;
    * ``wtype`` on Wayland *wins over* a running ydotoold in `get_injector`, while this
      check reported ydotool.

    A setting that cannot be honoured gets its own ``Injection setting`` line rather than
    a second ``Injection`` one, so exactly one line names the backend actually in use and
    `tests/test_doctor_names_the_injector_in_use.py` can hold the two derivations equal.
    """
    from yazses.inject.auto import (
        find_ydotool_socket,
        ydotool_ready,
        ydotool_socket_path,
    )
    from yazses.inject.portal import portal_available
    from yazses.inject.ydotool import (
        DIALECT_V0,
        ydotool_dialect,
    )

    configured = (configured or "auto").strip().lower()
    out: list[_Check] = []

    if configured == "unicode":
        from yazses.inject.unicode import runtime_availability
        from yazses.system.backends import probe_backend

        status = probe_backend(
            "unicode",
            adapter="yazses.inject.unicode",
            requires=(),
            runtime=runtime_availability,
        )
        if status.available:
            out.append((
                "Injection",
                "OK",
                "unicode — forced by `[injection] backend = unicode`",
            ))
        else:
            out.append(("Injection", "FAIL", status.message))
        return out

    if configured in ("clipboard", "portal") and not (is_wayland or is_x11):
        # Over SSH or from a service the desktop's tools and portal cannot be judged;
        # "Session type" already warns, and a FAIL here would fail a healthy machine.
        return out

    if configured == "clipboard":
        # get_injector returns ClipboardInjector before it looks at anything else, so
        # the session probes below would describe a backend that is not going to run.
        out.append(_clipboard_injection_check(is_wayland))
        return out

    if configured == "portal":
        # Naming the portal forces it in every session, ahead of everything below.
        if portal_available():
            out.append(("Injection", "OK",
                        "xdg-desktop-portal RemoteDesktop — forced by "
                        "`[injection] backend = portal`"))
        else:
            out.append(("Injection", "FAIL",
                        "`[injection] backend = portal` but this session has no "
                        "xdg-desktop-portal RemoteDesktop — unset `[injection] backend`"))
        return out

    if is_wayland and configured in ("ydotool", "type") and not ydotool_ready():
        # Forced: get_injector builds it anyway, so no other backend below is used.
        out.append(("Injection", "FAIL",
                    f"`[injection] backend = {configured}` but ydotool is not ready "
                    "(not installed, or ydotoold is not running) — run `yazses setup`"))
        return out

    if configured == "wtype" and not is_wayland:
        out.append(("Injection setting", "WARN",
                    "`[injection] backend = wtype` needs Wayland — this is not a Wayland "
                    "session, so the setting is ignored and the backend below is used"))
    elif configured == "wtype" and not shutil.which("wtype"):
        out.append(("Injection setting", "WARN",
                    "`[injection] backend = wtype` but wtype is not installed — "
                    "falling back to the backend below"))

    if is_wayland and configured == "wtype" and shutil.which("wtype"):
        # get_injector honours this ahead of ydotool, running ydotoold or not.
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        if any(d in desktop for d in _UINPUT_ONLY_DESKTOPS):
            out.append(("Injection", "FAIL",
                        "wtype does not work on GNOME/KDE Wayland — unset "
                        "`[injection] backend` or run `yazses setup` for ydotool"))
        else:
            out.append(("Injection", "OK",
                        "wtype — forced by `[injection] backend = wtype`"))
        return out

    if is_wayland:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
        gnome_like = any(d in desktop for d in _UINPUT_ONLY_DESKTOPS)
        sock = ydotool_socket_path()
        # Mirrors get_injector's Wayland order exactly -- ydotool, then the
        # RemoteDesktop portal, then wtype. A doctor that reports a different
        # backend from the one the daemon will choose is worse than no doctor:
        # it certifies a path that is not taken.
        portal_ok = portal_available()
        allow_portal = ""
        if portal_ok and not _portal_consented(configured, consent):
            # `get_injector` skips an unconsented portal, so it is not a working backend.
            portal_ok = False
            if consent != "deny":
                allow_portal = (
                    ". Or allow the desktop portal (it shows a sharing indicator): "
                    "`yazses inject-backend --allow-portal`, then `yazses restart`"
                )
        if ydotool_ready():
            # The path it is ACTUALLY listening on, not the one we asked for.
            # ydotoold 0.1.8 ignores `--socket-path` and binds /tmp/.ydotool_socket
            # (see `ydotool_socket_candidates`), so printing the requested path named
            # a file that does not exist on exactly the machines the fallback exists
            # for -- a doctor line the user cannot verify by looking.
            out.append(("ydotoold", "OK", f"running ({find_ydotool_socket() or sock})"))
            # Which ydotool, not just whether one is on PATH. 1.x and 0.1.x take
            # incompatible command lines, and 0.1.x exits 0 when it refuses one --
            # so "ydotool: found" was reported as a working backend on every
            # Debian/Ubuntu machine while nothing it was asked to type arrived.
            if ydotool_dialect() == DIALECT_V0:
                out.append(("Injection", "OK",
                            "ydotool 0.1.x — works on any Wayland compositor "
                            "(Debian/Ubuntu's older CLI: typed with --key-delay and "
                            "symbolic key names; the key-up flood guard 1.x offers "
                            "is not expressible here)"))
            else:
                out.append(("Injection", "OK", "ydotool 1.x — works on any Wayland compositor"))
        elif portal_ok:
            if shutil.which("ydotool"):
                out.append(("ydotoold", "WARN",
                            f"not running (no socket at {sock}) — not needed, the "
                            "desktop portal is being used instead"))
            out.append(("Injection", "OK",
                        "xdg-desktop-portal RemoteDesktop — works on GNOME and KDE "
                        "Wayland, and needs no /dev/uinput. The first dictation asks "
                        "once for permission; approve it and the answer is remembered."))
        elif shutil.which("ydotool"):
            out.append(("ydotoold", "FAIL" if gnome_like else "WARN",
                        f"not running (no socket at {sock}) — run `yazses setup`"))
            if gnome_like:
                out.append(("Injection", "FAIL",
                            "GNOME/KDE Wayland needs ydotool+ydotoold (wtype is blocked) — run `yazses setup` "
                            f"(Debian 13: ydotool is only in trixie-backports){allow_portal}"))
            elif shutil.which("wtype"):
                out.append(("Injection", "OK", "wtype — ydotoold off but fine on wlroots compositors"))
            else:
                out.append(("Injection", "FAIL",
                            f"no working backend — run `yazses setup`{allow_portal}"))
        elif shutil.which("wtype"):
            if gnome_like:
                out.append(("Injection", "FAIL",
                            "wtype does not work on GNOME/KDE Wayland — run `yazses setup` for ydotool+ydotoold "
                            f"(Debian 13: ydotool is only in trixie-backports){allow_portal}"))
            else:
                out.append(("Injection", "OK", "wtype (wlroots)"))
        else:
            out.append(("Injection", "FAIL",
                        f"no Wayland injector installed — run `yazses setup`{allow_portal}"))
    elif is_x11:
        if shutil.which("xdotool"):
            # Presence isn't enough: a snap that bundles the xdotool binary but
            # not its library (libxdo.so.3) exits 127 on every type() and injection
            # silently fails. Actually invoke it so a broken bundle is caught here.
            if _binary_runs(["xdotool", "getdisplaygeometry"]):
                out.append(("Injection", "OK", "xdotool (X11)"))
            else:
                out.append(("Injection", "FAIL",
                            "xdotool installed but fails to run — missing shared library "
                            "(libxdo.so.3). Reinstall/upgrade the package."))
        elif shutil.which("xclip"):
            # The clipboard fallback presses Ctrl+V with xdotool too.
            out.append(("Injection", "FAIL",
                        "xdotool is not installed, so your words are only copied to the "
                        "clipboard, never typed — run `yazses setup`"))
        else:
            out.append(("Injection", "FAIL", "no X11 injector — run `yazses setup`"))
    return out


def _injection_layout_check(cfg, *, detect=None) -> _Check:
    """One row: the speech language, the XKB layout keys resolve against, and what Persian needs.

    The Unicode injector sends keycodes and the compositor maps them with its own active
    layout, so Persian letters are typed only while an ``ir`` layout is the one the
    compositor is using. ``detect`` is injectable; the default is read-only and local.
    Not verified against a live compositor: the row states what YazSes reads, not what
    the windows receive.
    """
    from yazses.inject.unicode import PERSIAN_LAYOUT, detect_layout
    from yazses.language.capability import normalise_language

    try:
        language = normalise_language(getattr(getattr(cfg, "stt", None), "language", "en"))
        found = (detect or detect_layout)()
    except Exception as exc:  # noqa: BLE001 - a diagnostic never raises
        return ("Injection layout", "WARN", f"could not be checked ({exc})")

    listed = ", ".join(found.listed) or "none reported"
    facts = (
        f"speech language {language}; keys resolve against layout {found.active!r} "
        f"(from {found.source}); layouts the session lists: {listed}"
    )
    if language != "fa":
        return ("Injection layout", "OK", facts)
    if found.active == PERSIAN_LAYOUT:
        return (
            "Injection layout", "OK",
            f"{facts}. Persian letters can be typed while the compositor is on the "
            f"{PERSIAN_LAYOUT!r} layout. Not verified against a live compositor.",
        )
    also = (
        f" The session also lists {PERSIAN_LAYOUT!r}, but YazSes uses the layout the "
        f"session reports as active, so Persian typing needs {PERSIAN_LAYOUT!r} to be "
        "the active layout."
        if PERSIAN_LAYOUT in found.listed else ""
    )
    return (
        "Injection layout", "WARN",
        f"{facts}. Persian letters need an active Persian ({PERSIAN_LAYOUT!r}) layout in "
        "the compositor. Otherwise YazSes pastes the text through the clipboard instead "
        f"(the fallback).{also}",
    )


def _prosody_check(enabled: bool) -> _Check | None:
    """Report whether the optional ``prosody`` extra (parselmouth) is importable.

    Only runs when ``[prosody] enabled`` (spec-prosody-ink). Absent is a WARN, not
    a FAIL: pause→paragraph still works with no dep; only emphasis→bold needs
    parselmouth and degrades to pause-only when it is missing.
    """
    if not enabled:
        return None
    try:
        import parselmouth  # type: ignore  # noqa: F401
    except Exception:
        return (
            "prosody extra (parselmouth)",
            "WARN",
            "not installed — emphasis disabled, pause→¶ still works "
            "(install it: yazses features enable prosody)",
        )
    return ("prosody extra (parselmouth)", "OK", "importable")


#: Dormant capabilities with a dedicated doctor row that says more than "missing"
#: (prosody degrades to pause-only rather than doing nothing), so the generic row
#: would only repeat it.
_DORMANT_REPORTED_ELSEWHERE = frozenset({"prosody"})


def _dormant_feature_checks(cfg, *, dormant=None) -> list[_Check]:
    """One WARN row per enabled capability whose libraries are not installed.

    Silent when there are none — which is every clean install — so doctor does not
    grow a row per optional feature. *dormant* is injectable for tests.
    """
    if dormant is None:
        try:
            from yazses.system.dormant import dormant_features

            dormant = dormant_features(cfg)
        except Exception:  # noqa: BLE001 - doctor must survive its own probes
            return []
    return [
        (f"{d.name} [{d.slug}]", "WARN",
         f"on, but {d.what()} — dormant. {d.remedy}")
        for d in dormant
        if d.slug not in _DORMANT_REPORTED_ELSEWHERE
    ]


def _click_observer_check(cfg, platform, live: object = None) -> _Check | None:
    """One row for implicit gaze refinement's click producer, only while it is on (#607).

    Silent on a default install (``[gaze_refine] enabled = false``), so this costs nothing
    for anyone who did not ask. For somebody who did, the row answers the one question the
    daemon log otherwise answers alone: can clicks be observed on *this* session? WARN with
    the platform's own sentence when no backend is registered -- on Wayland that is "no
    global click stream", which is not a missing package to go and fetch.

    Registered is not running: a refused hook or a denied macOS permission is only known to
    the daemon that tried. *live* is the ``gaze_refine`` block of the daemon's ``status``
    reply; when the daemon answered, the row reports what it actually did (running, with
    counts, or dormant with its reason). Without an answer (no daemon, an older one) the
    row stays "registered". Reads attributes and a dict; opens nothing.
    """
    try:
        if not bool(cfg.gaze_refine.enabled):
            return None
    except AttributeError:
        return None
    factory = getattr(platform, "click_observer_factory", None)
    if factory is not None:
        try:
            from yazses.gaze.refine_runtime import live_status_from_payload

            status = live_status_from_payload(live)
        except Exception:  # noqa: BLE001 - doctor must survive its own probes
            status = None
        if status is not None and status.active:
            return ("Click observer [gaze_refine]", "OK",
                    f"running in the daemon: {status.clicks} clicks seen, {status.paired} "
                    "paired with gaze (`yazses gaze status` shows what it learned)")
        if status is not None:
            return ("Click observer [gaze_refine]", "WARN",
                    f"registered, but the daemon's implicit refinement is dormant — "
                    f"{status.reason or 'no reason was recorded'}. Dictation and gaze "
                    "routing are unaffected.")
        return ("Click observer [gaze_refine]", "OK",
                "a desktop click observer is registered for this session; the daemon starts "
                "it with implicit refinement (`yazses gaze status` shows what it learned)")
    reason = (getattr(platform, "click_observer_unavailable_reason", None)
              or "this platform has no click observer yet")
    return ("Click observer [gaze_refine]", "WARN",
            f"on, but no clicks can be observed here — {reason}. Implicit refinement stays "
            "dormant; dictation and gaze routing are unaffected.")


def _opencv_check(*, versions=None, broken=None, repair=None) -> _Check | None:
    """Is OpenCV (``cv2``) whole? Shown only when an OpenCV distribution is installed.

    The camera features installed two OpenCV builds up to 2.43.2, and removing either
    one (an older YazSes's ``uv tool upgrade``, ``uv sync``, ``pip uninstall``) leaves
    ``cv2`` a husk that still imports -- so no import probe sees it, and the camera
    feature fails later. FAIL carries the pinned repair ``yazses update`` would print
    (``updater.cv2_repair_here``). The decision is ``opencv_health.cv2_half_deleted``,
    the same one the daemon's start-up check uses, and ``cv2`` is never imported.
    Every probe is injectable for tests; a diagnostic, so it never raises.
    """
    try:
        from yazses.system import opencv_health

        found = (versions or opencv_health.installed_cv2_versions)()
        if not found:
            return None
        owners = ", ".join(f"{d} {v}" for d, v in sorted(found.items()))
        if not (broken or opencv_health.cv2_half_deleted)():
            return ("OpenCV", "OK", f"cv2 is whole ({owners})")
        from yazses.system.dormant import CV2_HALF_DELETED, cv2_repair_remedy

        if repair is None:
            from yazses.system.updater import cv2_repair_here

            repair = cv2_repair_here
        try:
            argv = repair()
        except Exception:  # noqa: BLE001 - the finding stands without its command
            argv = None
        return (
            "OpenCV", "FAIL",
            f"{CV2_HALF_DELETED}: removing one of two OpenCV builds deleted the files "
            f"they share, so cv2.VideoCapture is gone (installed: {owners}). Camera "
            f"features will fail. {cv2_repair_remedy(argv)}  Then restart YazSes.",
        )
    except Exception:  # noqa: BLE001 - doctor must survive its own probes
        return None


def _extra_check(label: str, enabled: bool, module: str, hint: str) -> _Check | None:
    """Generic optional-extra importability check (None when the feature is off)."""
    if not enabled:
        return None
    try:
        __import__(module)
    except Exception:
        return (label, "WARN", f"not installed — feature dormant ({hint})")
    return (label, "OK", "importable")


def _dysfluency_check(enabled: bool) -> _Check | None:
    """Report Dysfluency-Friendly Mode status (ADR-015). Skipped when off."""
    if not enabled:
        return None
    return (
        "Dysfluency-friendly mode",
        "OK",
        "on — collapsing repetitions/prolongations, wider onset padding",
    )


def _version_check() -> _Check:
    """Report the installed YazSes version (one-stop health check)."""
    try:
        return ("Version", "OK", f"yazses {_pkg_version('yazses')}")
    except PackageNotFoundError:
        return ("Version", "WARN", "yazses version metadata not found")


def _update_managed_by() -> str:
    """Who updates this install when it is not YazSes itself ("" for everyone else).

    Asks the same question ``check_update`` does, so the row and `yazses update` cannot
    disagree. Never raises: a failed probe is "not packaged".
    """
    try:
        from yazses.system import updater

        if updater.detect_install_method() in updater.MSIX_METHODS:
            return updater.MSIX_MANAGED_BY
    except Exception:  # noqa: BLE001 - a doctor row must never fail the report
        pass
    return ""


def _update_check_check(enabled: bool, *, managed_by: str = "") -> _Check:
    """Is the release watcher on — and when it is not, say how to turn it on.

    This is the only feature in YazSes that opens an outbound connection, so it
    ships off (ADR-011) and ``firstrun`` never seeds it. That default is right and
    is not revisited here. The problem it created is that "off" was also
    *invisible*: someone running a build with a since-fixed bug had no way to
    learn a newer release existed, because nothing in the product ever mentioned
    the watcher. It appears in ``yazses features`` among ~60 other entries, and
    nowhere else — and nobody reads a 60-row table looking for a row they do not
    know is there.

    So the remedy is discoverability, not a changed default: one line in the
    report a user already runs, carrying the exact command.

    ``SKIP`` rather than ``WARN`` is deliberate. Off is the documented,
    privacy-preserving default and nothing is broken; a check that nags about a
    deliberate default is how people learn to skim past the whole report, which
    costs far more than this line gains. SKIP renders dim, so it informs without
    competing with a real failure.
    """
    if managed_by:
        # A packaged (Microsoft Store) build never checks or installs updates itself, so
        # the watcher setting changes nothing and the enable-it advice would not apply.
        return (
            "Update check",
            "SKIP",
            f"managed by {managed_by} — YazSes does not check for or install updates "
            "itself; nothing reaches the network for it",
        )
    if enabled:
        return (
            "Update check",
            "OK",
            "on — one notification per new release; it asks for a version "
            "number and sends nothing about you",
        )
    return (
        "Update check",
        "SKIP",
        "off — nothing reaches the network. To be told once when a new "
        "release ships:\n    yazses features enable update-check",
    )


def _stale_daemon_note(daemon_version: str) -> str:
    """Is the running daemon a different build from the CLI asking? Pure.

    An upgrade replaces the files on disk and does not touch the process that is
    already running: the daemon keeps executing the build it started with until
    `yazses restart`. So after every upgrade there is a window in which `yazses
    --version` says one thing and the code actually handling your dictation is
    another, and until this check nothing in the product could see it. `doctor`
    printed the CLI's version beside the daemon's *liveness* and called it healthy,
    which is the exact shape of "exit 0 is not proof an upgrade happened".

    An **empty** version is itself the answer rather than a missing one: the field
    was added in 2.24.0, so a daemon that does not report one is necessarily older
    than the CLI reading this. Silence is evidence here, not an unknown.
    """
    try:
        installed = _pkg_version("yazses")
    except PackageNotFoundError:
        return ""  # nothing to compare against; _version_check already warns

    if not daemon_version:
        return (
            "the daemon predates version reporting, so it is older than this "
            "install — run `yazses restart` to pick up the upgrade"
        )
    if daemon_version != installed:
        return (
            f"daemon is running {daemon_version}, you have {installed} — "
            "run `yazses restart` so dictation uses the version you installed"
        )
    return ""


def divergent_build_note(cli_prefix: str, daemon_prefix: str | None) -> str:
    """Same version string, different code on disk. Pure.

    `_stale_daemon_note` compares **version strings**, which is only half the question.
    Two installs routinely report the same version and run entirely different code: a
    repository checkout and an installed copy both say "2.39.0" while one carries a fix
    the other has never seen. `yazses` on PATH can resolve to one of them and
    `yazses-daemon` to the other, so the CLI you type into and the process handling your
    dictation are different builds and every version check agrees they are fine.

    Measured on a real machine: a fix was written, tested, and confirmed working through
    `.venv/bin/yazses`, while the daemon doing the dictation was
    `~/.local/share/uv/tools/yazses/bin/yazses-daemon` -- an installed 2.39.0 that did
    not contain it. Doctor reported the daemon healthy, `yazses restart` restarted the
    *other* install, and the bug went on happening with no line anywhere naming the
    cause.

    `yazses restart` cannot fix this and saying so is the point: the daemon comes back
    from whichever install owns `yazses-daemon`, so restarting reproduces the split.

    An unknown prefix returns "" rather than a warning -- the probe is Linux-only and a
    guard that fires wherever it cannot see is ADR-021's dismissed guard.
    """
    if not daemon_prefix or not cli_prefix:
        return ""
    if os.path.normpath(daemon_prefix) == os.path.normpath(cli_prefix):
        return ""
    return (
        f"the daemon runs from {daemon_prefix}, this CLI from {cli_prefix} — same "
        "version, different code. `yazses restart` will not fix it: the daemon comes "
        "back from whichever install owns `yazses-daemon` on PATH"
    )


def _daemon_install_prefix(pid) -> str | None:
    """The Python prefix the running daemon was launched from, or None. Never raises.

    Reads `argv[0]` from `/proc`, deliberately **not** `/proc/<pid>/exe`: a uv-managed
    interpreter is shared between environments, so the resolved binary is byte-identical
    for two installs carrying different code, and comparing it would answer "same build"
    exactly when the answer is "different build". `argv[0]` is the environment's own
    `bin/python`, which is what distinguishes them.

    Linux-only by construction. Elsewhere there is no `/proc`, the open fails, and the
    caller treats an unknown prefix as nothing to report.
    """
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as fh:
            argv = [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
        if not argv:
            return None
        # The pid must actually BE our daemon. A pid alone is not identity: a stale pid
        # file, or a recycled pid, points at an unrelated process, and reading its prefix
        # would report a "split install" that does not exist. Measured on a CI runner,
        # where `_daemon_check` was handed a stubbed pid 1234 that happened to be a live
        # unrelated process -- doctor flipped from OK to WARN on a machine with no split
        # at all. ADR-021 again: a guard that fires on a coincidence is worse than none.
        if not any(os.path.basename(a).lower().startswith("yazses") for a in argv):
            return None
        bindir = os.path.dirname(argv[0])
        if os.path.basename(bindir) not in ("bin", "Scripts"):
            return None
        return os.path.dirname(bindir) or None
    except Exception:  # pragma: no cover - a diagnostic may never raise
        return None


# The verdict line decides "is it already running?" from the daemon check's own
# detail rather than re-asking the OS, so the bottom line can never contradict the
# lines printed above it. Both sides go through this constant so they cannot drift.
_RUNNING_PREFIX = "running"


def hotkey_drift_note(configured: str, running: str | None, *, default: str) -> str | None:
    """Is the running daemon listening on a different key than the config names?

    The daemon binds its hotkey once, at start, and never re-reads the file. So
    `yazses hotkey set <k>` without a `yazses restart` leaves the machine in a state
    no other check notices: you hold the new key, nothing happens, and doctor prints
    `[OK]` on the key from the file. Both facts were already here -- the configured
    key on one row and the daemon's own `status` payload two rows above -- and nothing
    compared them.

    `auto` must be resolved before comparing, or every machine using the platform
    default reports drift against itself.

    Returns None when there is nothing to say: no daemon running, IPC silent, or the
    keys agree.
    """
    if not running:
        return None
    resolved = default if configured == "auto" else configured
    if resolved == running:
        return None
    return (
        f"config says {resolved!r} but the running daemon is listening on {running!r} — "
        f"holding {resolved} will do nothing. A hotkey change does not reach a daemon "
        f"that is already running. Fix: yazses restart"
    )


def _toggle_key_check(cfg, platform_default: str) -> _Check | None:
    """A WARN row when toggle mode is on a key that cannot take a quick tap (#869).

    In `[hotkey] mode = "toggle"` a tap of a modifier key counts on every backend, but a
    key that also types (`space`) must still type when tapped, so each toggle press on it
    has to last `hold_threshold_ms`. Silent for hold mode and for a modifier key.
    """
    from yazses.hotkeys.toggle import toggle_key_note

    hotkey = cfg.hotkey
    key = hotkey.key if hotkey.key != "auto" else (platform_default or hotkey.key)
    note = toggle_key_note(getattr(hotkey, "mode", "hold"), key, hotkey.hold_threshold_ms)
    if note is None:
        return None
    return ("Hotkey mode", "WARN", note)


def _daemon_check(platform) -> tuple[_Check, dict]:
    """Report whether the daemon is running, with live state when IPC answers.

    Returns the `status` payload alongside the row so later checks can compare what
    the daemon is *actually* doing against what the config file says. Handing it back
    rather than calling `status` a second time keeps doctor to one IPC round trip.
    """
    lifecycle = platform.lifecycle
    if not lifecycle.is_running():
        return ("Daemon", "WARN", "not running — start with `yazses start`"), {}
    pid = lifecycle.read_pid()
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        info = client.call("status", consume_notifications=False)
        bits = [b for b in (
            f"state {info.get('state')}" if info.get("state") else "",
            f"model {info.get('model')}" if info.get("model") else "",
        ) if b]
        suffix = (", " + ", ".join(bits)) if bits else ""

        stale = _stale_daemon_note(str(info.get("version") or ""))
        if stale:
            return ("Daemon", "WARN", f"{_RUNNING_PREFIX} (PID {pid}{suffix}) — {stale}"), info
        from yazses.system.permission_alerts import stale_grant_note

        grants = info.get("stale_permissions")
        if isinstance(grants, list) and grants:
            note = stale_grant_note([str(g) for g in grants])
            return ("Daemon", "WARN", f"{_RUNNING_PREFIX} (PID {pid}{suffix}) — {note}"), info
        # A matching version is not a matching build -- see `divergent_build_note`.
        split = divergent_build_note(sys.prefix, _daemon_install_prefix(pid))
        if split:
            return ("Daemon", "WARN", f"{_RUNNING_PREFIX} (PID {pid}{suffix}) — {split}"), info
        return ("Daemon", "OK", f"{_RUNNING_PREFIX} (PID {pid}{suffix})"), info
    except Exception:
        # Running but IPC not yet ready (still loading the model) or unreachable.
        return ("Daemon", "OK", f"{_RUNNING_PREFIX} (PID {pid}; IPC not ready)"), {}


_VC_REDIST_URL = "https://aka.ms/vs/17/release/vc_redist.x64.exe"


def _stt_engine_check(engine: str) -> _Check:
    """Can the thing that turns speech into text actually load?

    Every other STT row answers a question one layer above this one. On a real Windows
    host doctor reported exactly two problems, and neither was that dictation could
    never run there: it printed "[WARN] STT model: base.en not downloaded -- fetched
    automatically on first dictation" while `import ctranslate2` was dying with

        FileNotFoundError: Could not find module '...\\ctranslate2\\ctranslate2.dll'
        (or one of its dependencies)

    A model that will be fetched on first use is fine. A decoder that cannot load is
    not, and the first hold of the key -- with no terminal open and a traceback naming
    a DLL path -- is the worst possible place to find out.

    CTranslate2 is probed whatever `[stt] engine` says, because `stt/factory.py` falls
    back to faster-whisper whenever the configured engine cannot be built. It is the
    decoder every path can land on, so it is the one whose absence is unconditional.

    A compiled extension fails at *load*, not at resolution, and the two need different
    fixes, so they are reported differently: a missing package is a `pip install`, while
    a DLL that will not load is (on Windows) the Microsoft Visual C++ runtime, which
    CTranslate2's own installation docs list as a requirement and which a fresh Windows
    image does not always carry. Naming the wrong one costs a wasted reinstall.

    Costs ~0.2 s, which is the price of the one check that says whether YazSes can do
    the thing it is for.
    """
    label = "STT engine"
    name = (engine or "").strip().lower() or "faster-whisper"
    # Whatever is configured, this is what will be decoding if that engine cannot build.
    via = "" if name == "faster-whisper" else f" \u2014 also the fallback for [stt] engine = {name}"
    try:
        import ctranslate2  # type: ignore[import-untyped]
    except ModuleNotFoundError:
        return (
            label,
            "FAIL",
            "ctranslate2 is not installed, so nothing can be transcribed. "
            "Fix: pip install --force-reinstall ctranslate2",
        )
    except Exception as exc:
        fix = (
            f"install the Microsoft Visual C++ Redistributable (x64) from {_VC_REDIST_URL}, "
            "or if that is already present the install is partial: "
            "pip install --force-reinstall ctranslate2"
        ) if sys.platform == "win32" else (
            "the C++ runtime it links against is missing or mismatched \u2014 "
            "reinstall it with: pip install --force-reinstall ctranslate2"
        )
        return (
            label,
            "FAIL",
            f"ctranslate2 is installed but will not load ({type(exc).__name__}: {exc}) "
            f"\u2014 dictation cannot transcribe anything. Fix: {fix}",
        )
    return (label, "OK", f"faster-whisper ready (ctranslate2 {ctranslate2.__version__}){via}")


# Import name -> (feature slug, human name), for every non-default `[stt] engine`.
# Kept beside `stt/factory.py::_build_raw_engine`'s own dispatch rather than
# imported from it, because that function is heavy-import-guarded and this
# check must stay a cheap `find_spec` -- importing the factory to ask it would
# import `numpy` and the engine modules just to answer a yes/no question.
_ENGINE_MODULES = {
    "parakeet": ("onnx_asr", "stt-parakeet", "Parakeet"),
    "moonshine": ("moonshine_onnx", "stt-moonshine", "Moonshine"),
}


def _configured_engine_check(engine: str) -> _Check | None:
    """Is the *configured* `[stt] engine` actually the one that will decode?

    `_stt_engine_check` above answers a different, unconditional question --
    "can faster-whisper load at all" -- because `stt/factory.py` falls back to
    it no matter what `[stt] engine` says, so its absence is the one failure
    that always matters. That is also exactly why it cannot tell you whether a
    *configured* Parakeet or Moonshine engine is the one actually running:
    "faster-whisper ready" is true in both the working case and the silently
    degraded one.

    Found on a real machine: `[stt] engine = "parakeet"` with `onnx_asr` missing
    logs one WARNING line to a rotating file nobody reads, and dictation falls
    back to a much smaller Whisper model with no error surfaced anywhere a user
    would see it -- for as long as the mismatch lasts, which was until someone
    happened to grep the log. `yazses doctor` is the one place that answer
    belongs, next to the model and hotkey checks it already reports.

    Returns ``None`` for the default engine (nothing extra to check) or an
    unrecognised one (`_stt_engine_check`'s own "unknown engine" warning covers
    that at decode time; doctor is not the place to re-derive the valid set).
    """
    name = (engine or "").strip().lower()
    if name not in _ENGINE_MODULES:
        return None
    module, slug, human = _ENGINE_MODULES[name]
    label = f"{human} engine"
    if importlib.util.find_spec(module) is not None:
        return (label, "OK", f"configured and installed ({module})")
    return (
        label,
        "WARN",
        f"[stt] engine = \"{name}\" but its dependency ({module}) is not installed "
        f"— dictation is silently using faster-whisper instead. "
        f"Fix: yazses features enable {slug}",
    )


def _model_check(model: str, hf_cache: Path) -> _Check:
    """Report whether the configured STT model is available locally.

    Delegates the "is it here?" question to ``stt.download.is_cached``, which
    matches on the hub cache's directory name (no ``faster_whisper`` import) so
    doctor stays fast.
    """
    from yazses.stt.download import is_cached

    if Path(model).expanduser().exists():
        return ("STT model", "OK", f"{model} (local files)")
    if is_cached(model, hf_cache):
        return ("STT model", "OK", f"{model} (cached)")
    # Naming the command matters more than it looks: on a firewalled machine the
    # automatic fetch is precisely what fails, and this is the route that reports
    # why (#310).
    return (
        "STT model",
        "WARN",
        f"{model} not downloaded — fetched automatically the first time the daemon starts "
        f"(needs network once). To do it now: yazses model download {model}",
    )


def _session_type_check(session: str, known: bool) -> _Check:
    """The desktop session row; an unknown one says what that means and what to do."""
    if known:
        return ("Session type", "OK", session)
    return (
        "Session type",
        "WARN",
        f"{session} — neither DISPLAY nor WAYLAND_DISPLAY is set. Run `yazses doctor` "
        "from a terminal inside your desktop session, not over SSH or from a service.",
    )


def _model_cache_check(hf_cache: Path) -> _Check:
    """The model cache row; a missing folder says how it gets created."""
    if hf_cache.exists():
        return ("Model cache", "OK", str(hf_cache))
    return (
        "Model cache",
        "WARN",
        f"{hf_cache} — not created yet; the first `yazses model download` (or the first "
        "`yazses start`) creates it.",
    )


def _autostart_check(platform) -> _Check | None:
    """Answer the question nobody thinks to ask until after a reboot: does it come back?

    Every other check here says whether YazSes works *now*. This one says whether it will
    be running the next time you sit down, which is the difference between a daemon and a
    program you must remember to launch. It is reported as a FAIL rather than a warning
    because "I have to run `yazses start` every morning" is the symptom people live with
    for months without realising it is fixable.

    It also has to be honest about the *other* half of "does it come back": what
    happens when the daemon crashes mid-session. systemd (``Restart=on-failure``)
    and launchd (``KeepAlive``) supervise it themselves; the Windows autostart is
    an ``HKCU\\Run`` value that fires once at login and never again, so there
    recovery comes from the tray poller instead — which means it is only covered
    while the tray is running. Reporting a bare "yes" on Windows implied a
    supervision that does not exist.
    """
    lifecycle = getattr(platform, "lifecycle", None)
    if lifecycle is None or not hasattr(lifecycle, "is_autostart_installed"):
        return None
    mechanism = {
        "linux": "systemd user service is enabled; it also restarts a crashed daemon",
        "darwin": "launchd agent is loaded; it also restarts a crashed daemon",
        "win32": (
            "HKCU\\Run entry — that covers login only. Windows has no service "
            "supervising the daemon, so a crash is recovered by the tray; keep the "
            "tray running (`yazses tray`) for that safety net"
        ),
    }.get(sys.platform)
    if mechanism is None:  # a platform with autostart we have nothing accurate to say about
        return None
    try:
        if lifecycle.is_autostart_installed():
            return ("Starts at login", "OK", f"yes — {mechanism}")
    except Exception as exc:  # noqa: BLE001 — never let a probe break doctor
        return ("Starts at login", "WARN", f"could not be determined ({exc})")
    paths = getattr(platform, "paths", None)
    if paths is not None:
        from yazses.system.autostart_choice import opted_out

        if opted_out(paths.data_dir):
            # The user's decision, not a fault: a FAIL here would sit in every doctor
            # run, forever, and teach them to skim past the FAIL lines that matter.
            return (
                "Starts at login", "SKIP",
                "off — you turned it off (`yazses autostart disable`). "
                "To turn it back on: `yazses autostart enable`",
            )
    return (
        "Starts at login", "FAIL",
        "no — YazSes will NOT come back after a reboot. Fix: `yazses autostart enable`",
    )


def _speech_language_checks(cfg) -> list[_Check]:
    """One row: speech language, engine, model, multilingual capability, verdict (#515).

    Shown for every config, English included, because "can this model hear my
    language?" is a question the default install answers too (base.en: English only).
    The verdict is `language/capability.py::check`, the cited table the engine
    factory refuses on, so this row and the daemon cannot disagree. Pure config
    inspection: no model import, no cache probe.
    """
    try:
        from yazses.language import derive_status

        status = derive_status(cfg)
    except Exception as exc:  # noqa: BLE001 — doctor must survive anything
        return [("Speech language", "WARN", f"could not be checked ({exc})")]
    speech = status.speech_language or "auto-detect"
    model = status.effective_model or status.model
    if status.multilingual is None:
        capability = "language coverage unknown (custom checkpoint)"
    elif status.multilingual:
        capability = "multilingual"
    else:
        capability = "English-only"
    head = f"{speech} — {status.engine} / {model} ({capability})"
    if status.language_support == "unsupported":
        return [(
            "Speech language", "FAIL",
            f"{head} — NOT SUPPORTED, dictation is refused: {status.support_reason}",
        )]
    if status.language_support == "unknown":
        return [("Speech language", "WARN", f"{head} — unverified: {status.support_reason}")]
    return [("Speech language", "OK", f"{head} — supported")]


def _file_language_checks(cfg) -> list[_Check]:
    """Warn when dictation is not English but files and meetings still decode as English.

    ``[recimport] language`` and ``[meeting] language`` default to ``"en"`` and are
    authoritative for ``yazses transcribe`` and Meeting Mode: they do not inherit
    ``[stt] language``. A Persian user who set only ``[stt]`` therefore gets Persian
    speech decoded as English, with a multilingual model and no error. Silent when the
    two agree, so an English install sees nothing.
    """
    try:
        from yazses.language.capability import normalise_language

        dictation = normalise_language(getattr(getattr(cfg, "stt", None), "language", "en"))
        if dictation in ("", "en"):
            return []
        stale = []
        for table in ("recimport", "meeting"):
            section = getattr(cfg, table, None)
            if section is not None and normalise_language(getattr(section, "language", "en")) == "en":
                stale.append(f"[{table}] language")
    except Exception as exc:  # noqa: BLE001 — doctor must survive anything
        return [("File transcription language", "WARN", f"could not be checked ({exc})")]
    if not stale:
        return []
    return [(
        "File transcription language", "WARN",
        f"dictation is {dictation!r} but {' and '.join(stale)} is still 'en' (the default), so "
        f"`yazses transcribe` / Meeting Mode decode speech as English. Set "
        f"{' and '.join(stale)} = \"{dictation}\" (or \"\" to auto-detect)",
    )]


def _language_profile_checks(cfg) -> list[_Check]:
    """Report Mandarin profile coherence and language-specific degradations.

    This stays lightweight: profile derivation and import-spec probes only.
    Model cache availability already has its own doctor row.
    """

    from yazses.language import derive_status
    from yazses.system.deps import missing_modules

    status = derive_status(cfg)
    speech = status.speech_language

    if speech not in {"en", "zh"} and not status.output_script:
        return []

    if not status.coherent:
        if speech == "zh" and status.output_script == "traditional":
            fix = "yazses language set zh-TW"
        elif speech == "zh" and status.output_script == "simplified":
            fix = "yazses language set zh-CN"
        elif speech == "en":
            fix = "yazses language set en"
        else:
            fix = "yazses language status"
        return [(
            "Language profile",
            "FAIL",
            "; ".join(status.problems) + f". Fix: `{fix}`",
        )]

    out: list[_Check] = []
    if speech == "en":
        out.append((
            "Language profile",
            "OK",
            "en — English speech; Han-script normalisation off",
        ))
        out.extend(_command_grammar_checks(status))
        return out

    if not status.output_script:
        out.append((
            "Language profile",
            "WARN",
            "Mandarin speech is configured but output script is not pinned. "
            "Choose `yazses language set zh-CN` or `yazses language set zh-TW`.",
        ))
        return out

    profile = status.profile_match or "Mandarin"
    model_note = "custom model" if status.custom_model else "profile model"
    out.append((
        "Language profile",
        "OK",
        f"{profile} — Mandarin speech, {status.output_script} output, {model_note}",
    ))

    if missing_modules(("opencc",)):
        out.append((
            "Chinese script",
            "WARN",
            f"{status.output_script} output is requested but OpenCC is missing, so "
            "recognized Han is left in the model\'s original script. Fix: "
            f"`yazses language set {profile}`",
        ))
    else:
        out.append((
            "Chinese script",
            "OK",
            f"OpenCC available — {status.output_script} output can be enforced",
        ))

    out.extend(_command_grammar_checks(status, report_ok=True))
    return out


def _command_grammar_checks(status, *, report_ok: bool = False) -> list[_Check]:
    """The Tier-1 grammar the daemon will select, from the same resolver it calls.

    A row for the default English install appears only when something is off, so the
    shipped `doctor` output is unchanged; a Mandarin profile always gets one, because
    "which commands do I say?" is the question that profile raises.
    """

    if not status.commands_enabled:
        return []
    if status.warnings:
        return [("Command grammar", "WARN", "; ".join(status.warnings))]
    if not status.command_grammar_available:
        return [(
            "Command grammar",
            "WARN",
            f"no Tier-1 grammar is registered for {status.command_language or '<auto>'!r}; "
            "spoken commands fall through to dictation",
        )]
    if not report_ok:
        return []
    pinned = "pinned" if status.command_language_pinned else "auto from speech"
    detail = (
        "Mandarin Tier-1 grammar (edit/navigation subset)"
        if status.command_language == "zh"
        else "English Tier-1 grammar"
    )
    return [("Command grammar", "OK", f"{status.command_language} ({pinned}) — {detail}")]

def _config_validity(config_file: Path) -> list[_Check]:
    """Report values the loader had to repair or fall back on.

    These never stop the daemon — that is the point — which is exactly why they need a
    place to be seen. A repaired value means the file says one thing and YazSes is doing
    another, and a defaulted value means a setting the user believes is applied is not.
    Both drift silently until something feels wrong and nobody can say when it started.
    """
    if not config_file.exists():
        return []
    try:
        from yazses.config import load_config_checked

        problems = load_config_checked(config_file).problems
    except Exception as exc:  # noqa: BLE001 — doctor must survive anything
        return [("Config validity", "WARN", f"could not be checked ({exc})")]
    if not problems:
        return [("Config validity", "OK", "every setting is a usable value")]

    out: list[_Check] = []
    defaulted = [p for p in problems if not p.repaired]
    refused = [p for p in defaulted if getattr(p, "refused", False)]
    status = "FAIL" if defaulted else "WARN"
    refused_text = f", {len(refused)} refused" if refused else ""
    out.append((
        "Config validity", status,
        f"{len(problems)} problem(s): {len(problems) - len(defaulted)} repaired, "
        f"{len(defaulted) - len(refused)} using defaults{refused_text} — fix them in "
        f"{config_file}",
    ))
    for problem in problems:
        if getattr(problem, "refused", False):
            verb = "refused"
        else:
            verb = "repaired" if problem.repaired else "using default"
        out.append((f"  └ {verb}", "WARN" if problem.repaired else "FAIL", str(problem)))
    return out


def _llm_endpoint_check(cfg) -> list[_Check]:
    """Report where dictation cleanup would send transcribed text.

    Cleanup's Ollama backend is the only path that puts *text* on a socket, and
    the endpoint is a hand-edited string. A log line at daemon start is easy to
    miss; someone auditing an offline install runs `doctor`, so the answer to
    "does anything leave this machine" belongs here in one line.

    Silent when cleanup is off, which is the default — doctor should not grow a
    row per dormant feature.
    """
    disfluency = getattr(getattr(cfg, "filters", None), "disfluency", None)
    if disfluency is None or not getattr(disfluency, "llm_enabled", False):
        return []
    if getattr(disfluency, "llm_model", ""):
        return [("LLM cleanup", "OK", "local GGUF model — no network call")]

    from yazses.postprocess.llm_cleanup import is_loopback_endpoint

    endpoint = getattr(disfluency, "llm_endpoint", "")
    if not endpoint:
        return [("LLM cleanup", "WARN", "enabled but no model or endpoint configured")]
    if is_loopback_endpoint(endpoint):
        return [("LLM cleanup", "OK", f"{endpoint} (loopback — stays on this machine)")]
    if getattr(disfluency, "llm_allow_remote_endpoint", False):
        return [(
            "LLM cleanup", "WARN",
            f"{endpoint} is REMOTE and llm_allow_remote_endpoint = true — "
            "transcribed text is being sent off this machine",
        )]
    return [(
        "LLM cleanup", "WARN",
        f"disabled: {endpoint} is not loopback. Point it at localhost, or set "
        "llm_allow_remote_endpoint = true to send dictated text off this machine.",
    )]


def _corpus_redaction_check(cfg) -> list[_Check]:
    """`[learning] redact_patterns` scrubs the text. The clip keeps the sound.

    The two settings sit one field apart in the same section and nothing compared them.
    `CorpusStore.redact` runs at `_enc`, the one place text becomes a stored blob, so every
    transcript column is covered — and `capture_audio` (default **true**) writes the source
    audio beside it. Someone who added a pattern to keep a card number out of the corpus
    still has themselves reading it aloud in `clips/<id>.wav.enc`.

    Nothing here is broken: no redaction can reach into a waveform, and the clip is what
    `yazses tune --retranscribe` needs to produce ground truth at all. The defect is that
    the promise and its limit were never stated in the same place, and this is the surface
    someone checks when they want to know what is stored.

    Silent unless both learning is on and a pattern is actually set, so doctor does not
    grow a row for a dormant feature or for someone who never asked for redaction.
    """
    learning = getattr(cfg, "learning", None)
    if learning is None or not getattr(learning, "enabled", False):
        return []
    patterns = [p for p in getattr(learning, "redact_patterns", []) or [] if str(p).strip()]
    if not patterns:
        return []
    n = len(patterns)
    word = "pattern" if n == 1 else "patterns"
    if not getattr(learning, "capture_audio", True):
        return [(
            "Corpus redaction", "OK",
            f"{n} {word}; audio is not captured, so nothing holds what they scrub",
        )]
    return [(
        "Corpus redaction", "WARN",
        f"{n} {word} scrub the stored text, but capture_audio = true keeps the recording "
        "of you saying it. Set [learning] capture_audio = false if the words matter as "
        "much as the transcript.",
    )]


def _polyglot_check(cfg) -> _Check | None:
    """One WARN row while `[polyglot] enabled = true`, saying nothing reads it; else ``None``.

    This row used to fire only when `adapter_path` was empty, telling the user to set
    it -- which implied that setting it would turn code-switch routing on. Nothing
    routes with or without an adapter: no decode path produces the per-span language
    IDs the ADR-v2-008 router needs, so `polyglot` is registered as not wired. The row
    therefore fires on `enabled` alone and names the one useful action.
    """
    try:
        if not bool(cfg.polyglot.enabled):
            return None
    except AttributeError:
        return None
    return (
        "Polyglot Switch [polyglot]", "WARN",
        "on, but not wired in this build — every burst is decoded by the [stt] model "
        "and pair/adapter_path are not used. Clear it:\n    yazses features disable polyglot",
    )


def _hotwords_optin_check(cfg) -> _Check | None:
    """Why a `[hotwords] enabled = true` this config carries is not active, or ``None``.

    First-run setup in v2.11.0-dev.9 through v2.13.0 seeded that line into every new
    config while hotwords was unwired. Now that it is wired it runs only with the opt-in
    `yazses features enable hotwords` writes, so for those configs the file says `true`
    and the feature is off. SKIP, not WARN: nothing is broken and nothing needs fixing
    unless the user wants it, so it must not turn the verdict into "optional warnings".
    Silent for every other config.
    """
    from yazses.system.features import inactive_reason

    reason = inactive_reason("hotwords", cfg)
    if not reason:
        return None
    return ("Hotwords", "SKIP", f"{reason} Turn it on:\n    yazses features enable hotwords")


def _voiceguard_check(cfg, data_dir: Path) -> _Check | None:
    """Whether an enabled Voice Guard can judge anything, or ``None`` while it is off.

    WARN when it cannot -- no voiceprint enrolled, `[voiceprint]` off, or fail-closed with
    no anti-spoof model -- because the daemon then lets every burst through rather than
    refusing them all, and that must not happen without a line saying so. Reads only
    whether the encrypted voiceprint file exists; it decrypts and loads nothing.
    """
    if not getattr(getattr(cfg, "voiceguard", None), "enabled", False):
        return None
    from yazses.voiceguard.admission import inactive_reason

    reason = inactive_reason(
        cfg, embedder_ready=None, enrolled=(data_dir / "voiceprint.enc").exists()
    )
    if reason is not None:
        return ("Voice Guard", "WARN", f"enabled but inactive: {reason}.")
    return ("Voice Guard", "OK", (
        f"on -- refuses a burst whose voiceprint similarity is under "
        f"{cfg.voiceguard.match_threshold:.2f}. Speaker match only: no anti-spoof model "
        "ships yet, so a recording of your voice is admitted. A voiceprint file is "
        "present; doctor does not decrypt it, and the daemon log warns once if it cannot "
        "load it or score a burst with it (the guard then lets bursts through). The "
        "threshold is tuned on synthetic signals only"
    ))


#: ``[biosignal] source`` scheme -> (importable module, YazSes extra, what to call it).
_BIOSIGNAL_SCHEME_DEPS: dict[str, tuple[str, str, str]] = {
    "lsl": ("pylsl", "lsl", "a Lab Streaming Layer stream"),
    "thinkgear": ("serial", "emg", "a NeuroSky ThinkGear headset"),
    "bitalino": ("serial", "emg", "a BITalino board"),
    "myo": ("bleak", "ble", "a Myo armband"),
}


#: A Windows serial port name as configs write it: ``COM3``, ``com12``, or the device
#: namespace form ``\\.\COM3`` (one or two leading backslashes, any case).
_COM_PORT_RE = re.compile(r"^(?:\\{1,2}\.\\)?com\d+$", re.IGNORECASE)


def serial_port_status(port: str) -> tuple[str, str]:
    """``(status, detail)`` for a configured serial port, without opening it.

    A POSIX device path (``/dev/ttyUSB0``) is checked for existence, as before. A Windows
    COM name is not a file, so a file lookup is the wrong question: ``Path("COM3").exists()``
    is False on a correct Windows config. Its presence cannot be checked that way, so it is
    SKIP ("will be tried at start"), never OK and never FAIL. Pure: no platform branch and
    no pyserial import.
    """
    text = port.strip()
    if _COM_PORT_RE.match(text):
        return ("SKIP", f"{text} cannot be checked this way (a Windows COM port is not a "
                        "file); it will be tried when YazSes starts")
    found = Path(text).exists()
    return ("OK" if found else "FAIL", f"{text} {'accessible' if found else 'not found'}")


#: A port that is a path to a file: POSIX absolute (``/dev/rfcomm0``) or a Windows drive path
#: (``C:\\dev\\x``, ``C:/dev/x``). Anything else (``COM3``, ``\\\\.\\COM3``) is a name the OS
#: resolves, which a file lookup cannot answer.
_PORT_PATH_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/])")


def port_is_a_path(port: str) -> bool:
    """True when *port* names a file whose existence can be checked (not a COM name)."""
    return bool(_PORT_PATH_RE.match((port or "").strip()))


def _spec_port(scheme: str, spec: str) -> str:
    """The serial port a ``thinkgear:`` or ``bitalino:`` spec names, as the source parses it.

    The parsers split the port from its ``key=value`` options at the last colon, so a Windows
    drive path (``thinkgear:C:\\dev\\x``) keeps its drive letter. Splitting at the first colon
    here read that port as ``C`` and skipped the existence check. Falls back to the text after
    the scheme when the spec does not parse (the row reports the parse error separately).
    """
    try:
        if scheme == "thinkgear":
            from yazses.biosignal.thinkgear import parse_thinkgear_spec

            return str(parse_thinkgear_spec(spec).get("port", "")).strip()
        if scheme == "bitalino":
            from yazses.biosignal.bitalino import parse_bitalino_spec

            return str(parse_bitalino_spec(spec).get("port", "")).strip()
    except ValueError:
        pass
    return spec.partition(":")[2].partition(":")[0].strip()


def _emg_port_check(port: str) -> _Check | None:
    """The ``[emg] device_port`` row, or None when no port is configured."""
    if not (port or "").strip():
        return None
    status, detail = serial_port_status(port)
    return ("EMG serial port", status, detail)


def _biosignal_check(
    cfg, data_dir: Path, *, brainflow_present: bool | None = None, now=None
) -> _Check:
    """The biosignal switch row: off, or what stops an enabled one from working.

    ``[biosignal] enabled = false`` is the normal state and reports ``SKIP`` -- "off" is not
    a problem. Enabled, it checks without opening anything: the ``source`` spec parses (the
    same grammar the daemon uses), a ``file:`` recording exists, BrainFlow is importable for
    a ``brainflow:`` source, a board that needs a serial port was given one that exists, and
    the saved calibration profile exists, is not stale and was made for this board. A
    missing or old calibration is WARN, not FAIL: the blink switch needs none, and the
    squeeze switch stays off (it never guesses) until `yazses biosignal calibrate` has run.
    Every problem line names its fix in plain words.
    """
    bio = getattr(cfg, "biosignal", None)
    if not getattr(bio, "enabled", False):
        return ("Biosignal switch", "SKIP",
                "off ([biosignal] enabled = false). Experimental: an electrode board as a switch. "
                "Try it with no hardware: `yazses biosignal doctor`.")

    fails: list[tuple[str, str]] = []
    warns: list[tuple[str, str]] = []
    spec = str(getattr(bio, "source", "") or "").strip()
    scheme = spec.partition(":")[0].strip().lower()
    if not spec:
        warns.append((
            "enabled, but [biosignal] source is empty, so nothing starts",
            "set source = \"synthetic\" to try it, or \"brainflow:<board id>[:<port>]\" for a "
            "board (`yazses biosignal doctor --boards` lists the ids)"))
    else:
        try:
            if scheme == "file":
                recording = spec.partition(":")[2].strip()
                if not recording:
                    raise ValueError("a file: source needs a path, e.g. file:session.csv")
                if not Path(recording).expanduser().is_file():
                    raise FileNotFoundError(f"recording not found: {recording}")
            from yazses.biosignal.sources import open_source

            if scheme != "file":
                open_source(spec)  # constructs only: starts nothing, opens no hardware
        except (ValueError, OSError) as exc:
            if scheme in ("lsl", "thinkgear", "bitalino", "myo") and "<" in spec:
                # An unfilled template (`myo:<address>`): the placeholder line below names
                # what is missing and gives a real example, which is more use than the
                # parser's "no valid address". Any other bad spec still fails here.
                pass
            else:
                fails.append((
                    f"source {spec!r} is not usable: {exc}",
                    "use \"synthetic\", \"file:<recording>\", \"brainflow:<board id>[:<port>]\", "
                    "\"lsl:<stream>\", \"thinkgear:<port>\", \"bitalino:<port>\" or \"myo:<address>\""))
                scheme = ""

    # The device sources keep their library optional; name the extra that brings it.
    needs = _BIOSIGNAL_SCHEME_DEPS.get(scheme)
    if scheme == "file" and spec.lower().endswith(".xdf"):
        needs = ("pyxdf", "xdf", "an XDF recording")
    if needs is not None and importlib.util.find_spec(needs[0]) is None:
        from yazses.system.remedy import install_hint

        fails.append((f"the source is {needs[2]} but {needs[0]} is not installed",
                      install_hint(needs[1]) or f"install the YazSes `{needs[1]}` extra"))

    if scheme == "brainflow":
        present = (importlib.util.find_spec("brainflow") is not None
                   if brainflow_present is None else brainflow_present)
        if not present:
            from yazses.system.remedy import install_hint

            fails.append(("the source is a BrainFlow board but BrainFlow is not installed",
                          install_hint("emg-band") or "install the YazSes `emg-band` extra"))
        from yazses.biosignal.boards import preset_for

        preset = preset_for(spec)
        port = spec.split(":", 2)[2].strip() if spec.count(":") >= 2 else ""
        if preset is not None and preset.serial_required and not port:
            warns.append((
                f"{preset.name} needs a serial port and the source names none",
                f"write it after the board id, e.g. \"brainflow:{preset.board_id}:/dev/ttyUSB0\" "
                "(on Windows, COM3)"))
        elif port.startswith("/") and not Path(port).exists():
            warns.append((f"serial port {port} is not there",
                          "plug the board or its dongle in; on Linux your user may need to be in "
                          "the `dialout` group"))

    # The device sources that are not BrainFlow boards, and the count-unit armbands: say what
    # the spec does and does not yet carry, per device. Advice only; nothing is opened.
    from yazses.biosignal.boards import preset_for, unit_of

    preset = preset_for(spec) if spec else None
    note_parts: list[str] = []
    if preset is not None and preset.spec_template and scheme != "brainflow":
        if "<" in spec:
            example = (preset.source_spec("/dev/ttyUSB0") if preset.serial_required
                       else preset.spec_template.replace("<address>", "AA:BB:CC:DD:EE:FF"))
            what = {"lsl": "stream name", "myo": "Bluetooth address"}.get(scheme, "serial port")
            warns.append((
                f"the source still holds a placeholder ({spec}): no {what} is set",
                f"write the real value in the spec, e.g. \"{example}\""))
        elif preset.serial_required:
            port = _spec_port(scheme, spec)
            if not port:
                warns.append((
                    f"{preset.name} needs a serial port and the source names none",
                    f"write it after the scheme, e.g. \"{preset.source_spec('/dev/ttyUSB0')}\" "
                    "(on Windows, COM3)"))
            elif port_is_a_path(port) and not Path(port).exists():
                warns.append((f"serial port {port} is not there",
                              "plug the board or its dongle in; on Linux your user may need to "
                              "be in the `dialout` group"))
    if preset is not None and preset.spec_template:
        note_parts.append(f"{preset.name}: {preset.channels_hint}.")
    if unit_of(spec) == "counts":
        note_parts.append("Its values are counts, not microvolts: absolute amplitude checks "
                          "are skipped, so calibrate on the same stream.")
    note = " ".join(note_parts)

    if scheme and scheme != "synthetic":
        from datetime import UTC, datetime

        from yazses.biosignal.calibration import default_profile_path, load_profile
        from yazses.biosignal.cli_impl import calibration_problems, squeeze_expected

        named = str(getattr(bio, "calibration_file", "") or "").strip()
        path = Path(named).expanduser() if named else default_profile_path(data_dir)
        profile = load_profile(path)
        # Only a board known to be EEG-only (a Muse) has no muscle channel to calibrate; a
        # 'mixed' or unlisted board (e.g. brainflow:-1) may well have one, so reason about it.
        wants_squeeze = bool(getattr(bio, "emg", True)) and squeeze_expected(spec)
        if profile is None:
            if wants_squeeze:
                warns.append((
                    f"no calibration profile at {path}: the muscle-squeeze switch stays off "
                    "(it never guesses a threshold)",
                    "run `yazses biosignal calibrate`"))
        else:
            for reason in calibration_problems(profile, spec, now or datetime.now(UTC)):
                warns.append((reason, "run `yazses biosignal calibrate` again"))

    if not fails and not warns:
        return ("Biosignal switch", "OK",
                f"on, source {spec} -- no problems found. {note + ' ' if note else ''}"
                "Nothing was opened; `yazses biosignal doctor` runs a self-check and "
                "`yazses biosignal report` measures your false-positive rate")
    lines = [f"{text}\n    fix: {fix}" for text, fix in fails + warns]
    if note:
        lines.append(note)
    return ("Biosignal switch", "FAIL" if fails else "WARN", "\n  ".join(lines))


def _config_summary(
    cfg, config_file: Path, *, live_hotkey: str = "", platform_default: str = ""
) -> list[_Check]:
    """Surface the active config file, resolved hotkey, and STT prompt status."""
    out: list[_Check] = []
    if config_file.exists():
        out.append(("Config file", "OK", str(config_file)))
    else:
        out.append((
            "Config file", "WARN",
            f"{config_file} (absent — using built-in defaults)",
        ))
    out.extend(_config_validity(config_file))
    out.extend(_speech_language_checks(cfg))
    out.extend(_file_language_checks(cfg))
    out.extend(_language_profile_checks(cfg))
    out.extend(_llm_endpoint_check(cfg))
    out.extend(_corpus_redaction_check(cfg))
    drift = hotkey_drift_note(
        cfg.hotkey.key, live_hotkey or None, default=platform_default or cfg.hotkey.key
    )
    out.append((
        "Hotkey", "WARN" if drift else "OK",
        f"{cfg.hotkey.key} (hold {cfg.hotkey.hold_threshold_ms} ms)"
        + (f" — {drift}" if drift else ""),
    ))
    toggle_note = _toggle_key_check(cfg, platform_default)
    if toggle_note is not None:
        out.append(toggle_note)
    pinned = (getattr(cfg.audio, "device", "") or "").strip()
    if pinned:
        out.append(("Input device", "OK", f"pinned: {pinned!r}"))
    else:
        try:
            from yazses.audio import devices as _devices

            default = _devices.current_default_input_name()
        except Exception:
            default = None
        # `default` names a route, not a microphone, so on a PipeWire desktop the
        # line above is the least useful true thing this command can say -- and this
        # is the surface the documentation points at first. Resolve it when we can:
        # on the machine that prompted this the alias pointed at an internal array at
        # 65% gain while another source sat at 100%, and every dictation for an hour
        # decoded to nothing with no way to see why from inside YazSes.
        behind = ""
        try:
            if _devices.is_routing_alias(default):
                found = _devices.default_source_behind_alias()
                if found:
                    name, vol = found
                    level = "" if vol is None else f" (volume {vol * 100:.0f}%)"
                    behind = f" → {name}{level}"
        except Exception:  # pragma: no cover - best-effort, never breaks doctor
            behind = ""
        if default:
            out.append((
                "Input device", "OK",
                f"OS default: {default}{behind} (pin with `yazses audio use <name>`)",
            ))
        else:
            # This row was hardcoded "OK" and printed "OS default: unknown (pin with
            # `yazses audio use <name>`)". On a machine whose audio stack cannot be
            # reached it therefore sat one line below "[FAIL] Microphone: ... no usable
            # audio system" contradicting it, and offered a command that lists nothing.
            # An unqueryable device is not an OK device; the tag has to say so.
            out.append((
                "Input device", "WARN",
                "could not be queried — the audio system did not answer. The Microphone "
                "row above says why; `yazses audio devices` shows the same error.",
            ))
    guard = getattr(cfg.injection, "target_guard", "off")
    if guard != "off":
        try:
            from yazses.inject.target import AtspiFocusTracker, atspi_bus_reachable

            precise = AtspiFocusTracker.available()
            no_bus = precise and atspi_bus_reachable() is False
        except Exception:
            precise = no_bus = False
        # The remedy is Linux-only, and so is the thing it buys. `AtspiFocusTracker`
        # needs pyatspi and an accessibility bus, so on Windows and macOS precision is
        # not merely absent, it is unreachable -- yet this row told a real Windows host
        # to run `apt install python3-pyatspi gir1.2-atspi-2.0` (seen in the 2026-08-23
        # `yazses doctor` output from that machine). Same rule as the "Input device" row
        # above and as `system/backends.py`: never send the user after a fix that cannot
        # apply here. Off Linux the row says the guard is best-effort and stops there.
        if no_bus:
            detail = f"{guard} (best-effort; no AT-SPI accessibility bus answers)"
        elif precise:
            detail = f"{guard} (AT-SPI precise)"
        elif sys.platform == "linux":
            detail = (
                f"{guard} (best-effort; apt install python3-pyatspi "
                "gir1.2-atspi-2.0 for precision)"
            )
        else:
            detail = f"{guard} (best-effort; AT-SPI precision is Linux-only)"
        out.append(("Text-target guard", "OK", detail))
    if getattr(getattr(cfg, "fieldaware", None), "enabled", False):
        from yazses.inject.target import field_role_blocker

        reason = field_role_blocker()
        out.append((
            "Field-Aware Dictation",
            "WARN" if reason else "OK",
            f"password fields are NOT refused: {reason}" if reason
            else "password fields are refused where the app reports them over AT-SPI",
        ))
    # Every source `core/daemon.py::_effective_initial_prompt` merges, not just the
    # config key -- this row read "app name only" on a machine with 24 words in its
    # personal dictionary, all of them in use on every burst.
    from yazses.stt.vocabulary import builtin_prompt_applies
    from yazses.system.vocabulary import load_vocab, prompt_summary, vocab_path

    words = load_vocab(vocab_path(config_file.parent))
    env_terms = [
        t.strip() for t in os.environ.get("YAZSES_VOCABULARY", "").split(",") if t.strip()
    ]
    mined = bool(
        cfg.personalize.enabled and cfg.personalize.bias_from_corpus and cfg.learning.enabled
    )
    out.append((
        "STT prompt", "OK",
        prompt_summary(
            cfg.stt.initial_prompt, words, env_terms,
            mined=mined, context=bool(cfg.context.enabled),
            screen=bool(cfg.screengrounded.enabled),
            app_name=builtin_prompt_applies(cfg.stt.language),
        ),
    ))
    return out


def _sample_mic(cfg, seconds: float) -> LevelStats:
    """Record a short ambient clip and return its level stats (seam for tests).

    Records from the microphone the daemon gates -- ``[audio] device`` when one is
    pinned, else the OS default -- as ``mic-level``, ``verify`` and the daemon's
    re-calibrate already do. This recorded the OS default unconditionally, so with a
    pinned microphone it compared ``vad_threshold`` against a different microphone's
    room level: a gate sitting under the pinned mic's floor could read ``[OK]``.
    """
    from yazses.system.miclevel import analyze, record

    sr = cfg.audio.sample_rate
    return analyze(record(seconds, sr, device=cfg.audio.device or None), sr)


def _mic_level_check(cfg, seconds: float = 2.0) -> _Check:
    """Passive ambient level vs the VAD gate (no speech needed).

    Warns when the resting room level already meets/exceeds ``vad_threshold`` —
    the gate would then pass noise through as spurious transcripts. A quiet room
    is OK; for speech-level calibration the detail points at ``yazses mic-level``.
    """
    try:
        stats = _sample_mic(cfg, seconds)
    except Exception as exc:
        return ("Mic level", "WARN", f"could not sample microphone ({exc})")
    thr = cfg.accessibility.vad_threshold
    # Compared against the user's gate and nothing else. This was also conditioned on
    # `not stats.is_silent`, and `is_silent` is measured against a FIXED floor
    # (miclevel._MIN_THRESHOLD, 0.002) unrelated to that gate -- so for any threshold
    # below the floor the warning was suppressed across exactly the band where the
    # gate sits under the room's noise, which is the case this check exists for.
    # Measured on a real machine: ambient 0.0010, vad_threshold 0.0005, reported
    # "[OK] ambient 0.0010 under vad_threshold 0.0005".
    #
    # `mean_abs > 0` keeps a dead microphone out of it: nothing captured at all is
    # the Microphone check's business, and with a gate of 0 this would otherwise
    # blame the gate for a mic that recorded nothing.
    if stats.mean_abs > 0 and stats.mean_abs >= thr:
        return (
            "Mic level", "WARN",
            f"ambient {stats.mean_abs:.4f} >= vad_threshold {thr} — the gate sits at "
            "or below the room's noise floor, so silence passes it and is transcribed "
            "as invented words; raise it or run `yazses mic-level --set`",
        )
    return (
        "Mic level", "OK",
        f"ambient {stats.mean_abs:.4f} under vad_threshold {thr} "
        "(speak-test with `yazses mic-level`)",
    )


def _input_group_pending_relogin() -> bool:
    """True when the user is in the `input` group per /etc/group but this session
    predates the change (so keyboard capture fails only because of a stale login).
    Best-effort; never raises."""
    try:
        from yazses.system.setup import input_group_pending_relogin

        return input_group_pending_relogin()
    except Exception:
        return False


def _snap_interface_checks() -> list[_Check]:
    """Report any required snap interface that is definitively disconnected.

    This is the failure this project has been losing users to. Both interfaces
    are manual-connect, a snap cannot connect its own, and the daemon starts
    perfectly without them -- it reports IDLE, the model loads, the hotkey
    backend binds, and then it silently never hears a word or never sees the
    key. To the user that is indistinguishable from the app being broken, and
    the only evidence was a paragraph in the store description.

    Emits nothing outside a snap, and nothing when the state cannot be
    determined: an unrun probe must not report a finding.
    """
    from yazses.system.snap import REQUIRED_INTERFACES, in_snap, interface_connected

    if not in_snap():
        return []
    out: list[_Check] = []
    for plug, why in REQUIRED_INTERFACES:
        state = interface_connected(plug)
        if state is True:
            out.append((f"snap:{plug}", "OK", f"connected — grants {why}"))
        elif state is False:
            out.append((
                f"snap:{plug}", "FAIL",
                f"NOT connected, so YazSes cannot use {why}. Fix with:  "
                f"sudo snap connect $SNAP_INSTANCE_NAME:{plug} && yazses restart",
            ))
        else:
            out.append((
                f"snap:{plug}", "WARN",
                "could not determine (snapctl unavailable) — verify with "
                f"`snap connections yazses | grep {plug}`",
            ))
    return out


def _bundle_cli_check(
    platform_name: str,
    *,
    frozen: bool | None = None,
    executable: str | None = None,
    which: Callable[[str], str | None] | None = None,
) -> _Check | None:
    """macOS app bundle with no `yazses` command: say what to type instead (#562).

    Every other row, and the permission remedies, say `yazses <command>`. A `.dmg`
    install puts no such command on PATH (the Homebrew cask does), so the advice
    could not be typed. Returns ``None`` everywhere else.
    """
    if platform_name != MACOS_PLATFORM_NAME:
        return None
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return None
    if (which or shutil.which)("yazses"):
        return None
    program = shlex.quote(executable or sys.executable)
    return (
        "Command line",
        "OK",
        "this app install puts no `yazses` command on PATH. Where YazSes says "
        f"`yazses <command>`, run: {program} --cli <command>",
    )


def _with_daemon_view(check: _Check, key: str, daemon_info: Mapping[str, object]) -> _Check:
    """A permission row corrected by the running daemon's own answer (macOS, #562).

    Unchanged when the daemon reports no ``permissions`` block: not running, an older
    release, or another OS. The rule is `permission_alerts.reconcile_with_daemon`.
    """
    from yazses.system.permission_alerts import reconcile_with_daemon

    name, status, detail = check
    status, detail = reconcile_with_daemon(
        key,
        status,
        detail,
        daemon_info.get("permissions"),
        daemon_info.get("stale_permissions"),
    )
    return (name, status, detail)


def _keyboard_capture_check(perms, platform_name: str) -> _Check:
    """Report keyboard-capture access with an actionable permission fix."""
    state = perms.check_keyboard_capture()
    if state is PermissionState.OK:
        detail = state.value
    elif state is PermissionState.DENIED and in_strict_snap():
        # Check this BEFORE the `input` group advice below. Under strict
        # confinement snapd blocks the read outright, so the group advice is not
        # merely incomplete — it is impossible, and users followed it in circles
        # (issue #44).
        detail = f"{state.value} — {keyboard_capture_advice()}"
    elif _input_group_pending_relogin():
        # You ARE in the `input` group, but THIS process's session predates the
        # change, so the generic "add yourself to the group" advice is wrong and
        # confusing. Tell the truth: re-login (a running daemon started under
        # `sg input` is unaffected — this only reflects the shell running doctor).
        detail = (
            f"{state.value} — you're in the `input` group, but this session started before "
            "that change. Log out and back in (or reboot). A daemon started with "
            '`sg input -c "yazses restart"` already has access — this line only reflects '
            "the shell running doctor."
        )
    elif platform_name == LINUX_PLATFORM_NAME and state is PermissionState.DENIED:
        detail = (
            f"{state.value} — run:\n"
            "    sudo usermod -aG input $USER\n"
            "Then log out and back in for the change to take effect."
        )
    else:
        detail = f"{state.value} — {perms.how_to_grant()}"
    return ("Keyboard capture", "OK" if state is PermissionState.OK else "FAIL", detail)


def _snap_hotkey_listener_check(
    platform_name: str,
    key_id: str,
    *,
    env: Mapping[str, str] | None = None,
    probe: Callable[[str], bool] | None = None,
) -> _Check | None:
    """Which listener a snap watches the hotkey with; None anywhere else.

    "Keyboard capture: OK" and a hotkey that is dead in half the windows are both
    true while the X11 grab is in use on Wayland, so the listener is its own line.
    Answers for the process running doctor, like the capture check above it.
    """
    environ = os.environ if env is None else env
    if platform_name != LINUX_PLATFORM_NAME or "SNAP" not in environ:
        return None
    from yazses.platform.linux import snap_hotkey_listener

    if snap_hotkey_listener(environ, key_id, probe=probe) == "evdev":
        return ("Hotkey listener", "OK", "reads the keyboard directly, in every window")
    from yazses.gaze.target_semantics import classify_session

    if not classify_session(environ).startswith("wayland"):
        return ("Hotkey listener", "OK", "X11 key grab")
    return (
        "Hotkey listener", "WARN",
        "X11 key grab: on Wayland it sees the key only while an X11 window is "
        f"focused. For every window — {keyboard_capture_advice(environ)}",
    )


def _input_monitoring_check(perms, platform_name: str) -> _Check | None:
    """macOS: the *second* grant a keyboard tap needs, reported on its own row.

    Returns ``None`` off macOS -- no other OS has this service, and an always-OK
    row would be noise on the two platforms where it means nothing.

    Why it is a row at all. `doctor` reported one permission for the hotkey,
    Accessibility, and reported it OK. Since macOS 10.15 an observing
    ``CGEventTap`` needs **Input Monitoring** as well, so a Mac with
    Accessibility granted and Input Monitoring not granted produced a clean
    `doctor` and a completely dead dictation key -- and, because nothing ever
    opened the microphone, no microphone prompt and no YazSes entry in the
    Microphone pane either. Three symptoms, one missing row (#182).

    UNKNOWN is a WARN, not a FAIL. On this service "never asked" and "refused"
    are indistinguishable to a process that has not yet asked, and calling that
    a failure would put a red line in front of every user who has simply not
    held the key yet.
    """
    if platform_name != MACOS_PLATFORM_NAME:
        return None
    check = getattr(perms, "check_input_monitoring", None)
    if check is None:  # a backend that predates this row
        return None
    state = check()
    if state is PermissionState.OK:
        return ("Input monitoring", "OK", state.value)
    advice = getattr(perms, "how_to_grant_input_monitoring", None)
    detail = f"{state.value} — {advice()}" if advice is not None else state.value
    if state is PermissionState.UNKNOWN:
        return ("Input monitoring", "WARN", detail)
    return ("Input monitoring", "FAIL", detail)


def _camera_check(
    perms, cfg, *, profile=None, find_module=None, model_present=None
) -> _Check | None:
    """The camera row — present only when a camera feature is actually on.

    Returns ``None`` on an ordinary install, and that is the feature, not a gap.
    Every camera feature ships ``enabled = False``, so a row here on a machine
    that has never enabled one would be a line about nothing on every `doctor`
    run ever printed — and ADR-v2-021 is explicit that a signal which fires when
    nothing is wrong is a signal people learn to skip. It is also the first
    acceptance criterion of EYE-PERM-001 in its visible form: with camera
    features off, nothing here reaches the OS, so nothing can raise a camera
    permission prompt.

    When a feature *is* on, this is the row that has to tell four different
    failures apart, because they have four different fixes and one of them is
    "you cannot fix this, reinstall YazSes another way":

    * the install format ships no camera runtime and cannot add one (the .dmg,
      the .exe, the MSIX, the snap, the flatpak) — R-21;
    * mediapipe/opencv are simply not installed in a venv that could have them;
    * the machine exposes no camera device;
    * the OS refused, or has not been asked.

    All four are decided in :mod:`yazses.cameraperm`; this function only renders.
    ``UNKNOWN`` states are a WARN and not a FAIL for the reason
    :func:`_input_monitoring_check` gives: "never asked" and "refused" look
    identical from a process that has not asked, and a red line in front of a
    user who has merely not held the key yet is a false alarm.

    The three keyword seams exist so the tests can render every one of those
    outcomes without reading the developer's installed packages or model cache --
    a diagnostic test that consults the host machine passes or fails for reasons
    that have nothing to do with the code, and two tests in this suite have
    already edited the machine they ran on.
    """
    from yazses.cameraperm import CameraBlocker, CameraPermission, resolve

    # `getattr`, because a third-party or older backend may predate `check_camera`
    # -- and then an explicit "cannot tell", NOT `None`. Handing `resolve` a None
    # probe means "use the active platform's backend", which for a backend that
    # merely lacks the method would answer with a *different* object's opinion.
    # A missing method is not permission, and it is not somebody else's permission
    # either.
    probe = getattr(perms, "check_camera", None) or (
        lambda: CameraPermission.NOT_DETERMINED
    )
    remedy = getattr(perms, "how_to_grant_camera", None) or (lambda: "")

    gate = resolve(
        cfg,
        probe=probe,
        remedy=remedy,
        profile=profile,
        find_module=find_module,
        model_present=model_present,
    )
    if gate.blocker is CameraBlocker.FEATURE_OFF:
        return None

    parts = [gate.reason]
    if gate.remedy:
        parts.append(gate.remedy)
    parts.extend(gate.notes)
    detail = "\n".join(parts)

    if gate.allowed:
        return ("Camera", "OK", detail)
    soft = {
        CameraBlocker.PERMISSION_UNKNOWN,
        CameraBlocker.UNSUPPORTED,
        CameraBlocker.NOT_PROBED,
    }
    return ("Camera", "WARN" if gate.blocker in soft else "FAIL", detail)


def _camera_cover_check(
    cfg, platform, camera_row: _Check | None, *, daemon_covered=None, daemon_unreadable=(),
    signal=None, listing=None,
) -> _Check | None:
    """The covered-camera row (#923) — only with `[camera] cover_detection` on.

    Nothing on a default install, and nothing without a camera feature (no camera row).
    It never captures a frame: it asks the running daemon which cameras it released as
    covered, and reads the hardware's privacy signal where the platform has one.

    ``daemon_covered`` and ``daemon_unreadable`` (lists of camera indexes), ``signal``
    (``index -> bool | None``) and ``listing`` (the cameras, for a saved one) are the test
    seams; they are read here in a real run.
    """
    if camera_row is None or not cfg.camera.cover_detection:
        return None
    label = "Camera cover"
    covered, unreadable = (
        _daemon_covered_cameras(platform)
        if daemon_covered is None
        else (list(daemon_covered), list(daemon_unreadable))
    )
    found: list[str] = []
    if unreadable:
        which = ", ".join(str(i) for i in unreadable)
        found.append(
            f"camera {which} looked covered and now cannot be checked: it is not "
            "readable; YazSes keeps it released\n"
            "check that it is plugged in and no other application has it, then run "
            "`yazses camera on`"
        )
    readable = [i for i in covered if i not in unreadable]
    if readable:
        which = ", ".join(str(i) for i in readable)
        found.append(
            f"camera {which} looks covered; YazSes released it\n"
            "uncover it and it comes back by itself, or run `yazses camera on` to check now"
        )
    if found:
        return (label, "WARN", "\n".join(found))
    if signal is None:
        factory = getattr(platform, "camera_cover_factory", None)
        signal = factory().covered if factory is not None else None
    indices = {s.camera_index for s in (cfg.gaze, cfg.facegesture) if s.enabled}
    if cfg.perception.enabled or cfg.headpointer.enabled or cfg.gesture.enabled:
        indices.add(cfg.perception.camera_index)
    # The daemon opens a saved camera where it is now, not at its configured index (#924);
    # the same lookup, on the listing that opens nothing, so the shutter read is that one.
    from yazses.perception.saved import resolve_saved_camera

    saved = resolve_saved_camera(cfg, listing)
    if saved is not None and saved.found and indices:
        indices = {saved.index}
    readings = {} if signal is None else {i: signal(i) for i in sorted(indices)}
    closed = ", ".join(str(i) for i, reading in readings.items() if reading is True)
    if closed:
        return (label, "WARN",
                f"camera {closed}: the privacy shutter or switch reports closed\n"
                "open it; camera features cannot see anything while it is closed")
    if any(reading is False for reading in readings.values()):
        return (label, "OK",
                "detection on; a hardware privacy signal reports open, and black frames "
                "are checked as well")
    return (label, "OK",
            "detection on; no hardware privacy signal here, so a cover is judged from "
            "black frames (thresholds not yet measured across webcams) while a face switch "
            "or the shared camera is reading, or over several key holds on gaze's own "
            "camera")


def _daemon_covered_cameras(platform) -> tuple[list[int], list[int]]:
    """The cameras the running daemon released as covered, and those of them it can no
    longer read. Read-only, never raises."""
    try:
        if not platform.lifecycle.is_running():
            return [], []
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        reply = client.call("camera", action="status")
        return (
            [int(i) for i in reply.get("covered") or []],
            [int(i) for i in reply.get("unreadable") or []],
        )
    except Exception:  # noqa: BLE001 - no answer is "nothing known", never a doctor failure
        return [], []


def _camera_ready(camera_row: _Check | None) -> bool | None:
    """Re-read :func:`_camera_check`'s verdict as a tri-state. Pure.

    Deliberately reading the row rather than calling ``cameraperm.resolve`` a second time.
    On macOS the camera probe is what raises the permission dialog, and asking twice in one
    `doctor` run to answer one question is how a diagnostic ends up prompting a user twice.

    The mapping is the row's own vocabulary: OK means the gate allowed it, FAIL means a
    blocker the user can act on, and WARN is the soft set — permission unknown, not probed,
    unsupported platform — which is *not determined*, not *unavailable*. ``None`` there is
    the whole point: the hands-free rows must not read a "we did not ask" as a yes.
    """
    if camera_row is None:
        return None
    status = camera_row[1]
    if status == "OK":
        return True
    if status == "FAIL":
        return False
    return None


def _headpointer_daemon_view(platform) -> tuple[bool, dict | None]:
    """Is the daemon running, and what does its Head-Pointer say? Read-only, one local call.

    ``(False, None)`` when it is not running -- the honest basis for "daemon not running" in
    the Pointer output row. ``(True, None)`` when it runs and did not answer. The call is the
    same `headpointer status` the CLI makes: it reads state the daemon already holds and
    cannot open a pointer, a camera or a portal dialog.
    """
    try:
        if not platform.lifecycle.is_running():
            return False, None
    except Exception:  # noqa: BLE001 - a lifecycle that cannot answer is "not running"
        return False, None
    try:
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        reply = client.call("headpointer", action="status")
        return True, reply if isinstance(reply, dict) else None
    except Exception:  # noqa: BLE001 - IPC not ready yet is "no answer", not a failure
        return True, None


def _handsfree_live_facts(platform):
    """The running daemon's own hands-free health block, or ``None``. Read-only, one local call.

    `doctor` is a separate process, so on its own it cannot know whether the head tracker is
    waiting, lost or paused, whether the shared camera failed, or what the global gate says --
    it printed "unknown" for all of it while the controls window (which asks the daemon) and
    `yazses status` printed the answer. This is the same `status` call the window makes, with
    ``consume_notifications=False`` so it does not take a toast off the tray's queue. It reads
    state the daemon already holds: no camera, no pointer, no portal dialog.
    """
    try:
        if not platform.lifecycle.is_running():
            return None
        client = platform.ipc_client_factory(platform.paths.ipc_socket)
        reply = client.call("status", consume_notifications=False)
        if not isinstance(reply, dict):
            return None
        from yazses.handsfree.observability import facts_from_payload

        return facts_from_payload(reply.get("handsfree"))
    except Exception:  # noqa: BLE001 - no answer is "not determined", never a doctor failure
        return None


def _handsfree_checks(
    cfg,
    platform,
    camera_row: _Check | None,
    *,
    unwired: frozenset[str] | None = None,
    read_context=None,
    pointer_env=None,
    daemon_view=None,
    live_facts=None,
) -> list[_Check]:
    """Hands-free health rows — camera perception, head, face switch, pointer, safety.

    EYE-OBS-001 (#416). Empty on an ordinary install, and that is the feature rather than a
    gap: every camera capability ships ``enabled = False``, so these rows appear only for
    somebody who asked for one. The same reasoning `_camera_check` gives above, and the
    same acceptance criterion — with camera features off, nothing here reaches the OS.

    What it reports is names, states, ages, counts and capability flags. No gaze
    coordinate, head angle, blendshape score, landmark or window title can reach it,
    because `handsfree/observability.py` has nowhere to put one; that module decides what
    every state means and `handsfree/probe.py` gathers the facts. Both are testable with no
    camera, which is why the two seams below exist — ``unwired`` fixes what this build
    drives, and ``read_context`` the display topology the calibration is judged against.
    """
    from yazses.handsfree.observability import doctor_rows
    from yazses.handsfree.probe import (
        facts_from_config,
        gaze_calibration_facts,
        gaze_destructive_flags,
        gaze_target_facts,
        pointer_facts,
        pointer_route_facts,
        read_pointer_environment,
    )

    facts = facts_from_config(cfg, unwired=unwired)
    if not facts.features_requested and not facts.safety_configured:
        return []
    facts = replace(facts, camera_ready=_camera_ready(camera_row))
    facts = pointer_facts(facts, platform)
    if "headpointer" in facts.features_requested and not facts.pointer_backend:
        # `pointer_env` / `daemon_view` are the test seams; in a real run both are read here.
        # `daemon_view` is ``(running, headpointer_status_reply_or_None)``.
        running, live = daemon_view if daemon_view is not None else _headpointer_daemon_view(platform)
        facts = pointer_route_facts(
            facts,
            pointer_env if pointer_env is not None else read_pointer_environment(cfg),
            daemon_running=running,
            live=live,
        )
    if "gaze" in facts.features_requested:
        validity, reason = gaze_calibration_facts(
            cfg, platform.paths.data_dir, read_context=read_context
        )
        facts = replace(facts, calibration_validity=validity, calibration_reason=reason)
        confirm, refuse = gaze_destructive_flags(cfg)
        facts = gaze_target_facts(
            facts, confirm_destructive=confirm, refuse_destructive_fallback=refuse
        )

    # What only the running daemon can see (consumer states, the shared camera, the gate, the
    # pointer's permission). `live_facts` is the test seam: ``False`` = ask nobody.
    live = _handsfree_live_facts(platform) if live_facts is None else (live_facts or None)
    if live is not None:
        from yazses.handsfree.panel import merge_facts

        facts = merge_facts(facts, live)
    rows = list(doctor_rows(facts))
    # A face switch that cannot let go holds the microphone open. Its own row, WARN, with the
    # numbers: this is a comparison of two saved numbers, so it is as certain as `doctor` gets.
    from yazses.handsfree.probe import face_release_findings

    stuck = [
        ("Face switch release", "WARN", f"{f.message}\n{f.remedy}")
        for f in face_release_findings(cfg, platform.paths.data_dir)
    ]
    if stuck:
        at = next((i + 1 for i, r in enumerate(rows) if r[0] == "Face switch"), len(rows))
        rows[at:at] = stuck
    return rows


def _window_focus_check(is_wayland: bool, is_x11: bool, cfg=None) -> _Check | None:
    """Report whether "focus the browser" can work on this session (#39).

    Wayland deliberately forbids one client focusing another's window and no
    portal exposes it, so this is a permanent property of the session rather
    than something to install. Saying so here is the difference between a user
    concluding YazSes is broken and knowing the platform said no.

    Two conditions, and both must hold. This checked only the first and reported
    ``"focus the browser" works`` off the presence of xdotool alone. That was true
    only while the daemon ran voice focus unconditionally; once `[windowctl] enabled`
    became a real gate, doctor was asserting that a disabled feature works -- and
    doctor is precisely where someone looks after it did not.

    The session limitation is reported first even when the feature is off, because
    enabling it on Wayland would not help and sending someone to run a command that
    cannot work is worse than saying the platform said no.
    """
    if not (is_wayland or is_x11):
        return None
    from yazses.windowctl.focus import wayland_limitation

    if is_wayland:
        return ("Voice window focus", "SKIP", wayland_limitation())
    if cfg is not None and not getattr(getattr(cfg, "windowctl", None), "enabled", False):
        return ("Voice window focus", "SKIP",
                "off — enable with `yazses features enable windowctl`, then `yazses restart`")
    if not shutil.which("xdotool"):
        return ("Voice window focus", "WARN",
                "needs xdotool to enumerate and raise windows — run `yazses setup`")
    return ("Voice window focus", "OK", "xdotool (X11) — \"focus the browser\" works")


def _modality_roles_check(cfg) -> _Check | None:
    """Report which modality owns each role (ADR-v2-011), or nothing when off.

    A role map is exactly the kind of state that is invisible until it
    misbehaves: with `[modality]` on, whether EMG runs in command or dictation
    mode stops being what `[emg] mode` says and starts being what the router
    decided. Printing the resolved map means a user can see that without
    reading config or the log.
    """
    if not getattr(cfg, "modality", None) or not cfg.modality.enabled:
        return None
    from yazses.modality.router import ModalityPolicy, resolve_roles

    available = ["voice", "keyboard"]
    if (cfg.emg.device_port or "").strip():
        available.append("emg")
    if cfg.gaze.enabled:
        available.append("gaze")
    roles = resolve_roles(
        available, ModalityPolicy.from_preset(cfg.modality.preset, cfg.modality.priority)
    )
    if not roles:
        return ("Modality roles", "WARN",
                f"preset {cfg.modality.preset!r} assigned nothing to the available "
                f"modalities ({', '.join(available)})")
    summary = ", ".join(f"{role}→{mod}" for role, mod in sorted(roles.items()))
    return ("Modality roles", "OK", f"preset {cfg.modality.preset}: {summary}")


def _elevation_check(platform_name: str) -> _Check | None:
    """Windows: report elevation and what it means for elevated windows.

    Informational, never a FAIL — running unelevated is the correct default and
    the *more* secure choice. The point is that the consequence is stated rather
    than discovered as "dictation randomly doesn't work in Task Manager".

    ⚠ The name compared here is the one the Windows bundle actually declares —
    ``sys.platform``, i.e. ``"win32"``. It read ``"windows"``, a string no
    backend has ever produced, so this row could not appear on the only OS it
    exists for; the test that covered it invented the same string and stayed
    green. `docs/capability-matrix.md` meanwhile told the reader that
    ``yazses doctor`` reports which elevation case they are in. See
    `tests/test_doctor_platform_names.py`, which fails on any literal compared
    here that no `build_platform()` declares.
    """
    if platform_name != WINDOWS_PLATFORM_NAME:
        return None
    try:
        from yazses.platform.windows.permissions import elevation_detail, is_elevated
    except Exception:  # pragma: no cover - defensive
        return None
    return ("Elevated windows", "OK", elevation_detail(is_elevated()))


def _hotkey_device_check(cfg) -> _Check | None:
    """Report which /dev/input device the hotkey will bind to (Linux/evdev).

    Catches the silent failure where the daemon binds to an injector's virtual
    uinput device (e.g. "ydotoold virtual device") instead of the real keyboard:
    that device only ever carries synthetic events, so holding the hotkey does
    nothing. Returns None off Linux or when evdev is unavailable.
    """
    if sys.platform != "linux":
        return None
    try:
        from yazses.hotkeys.evdev_hold import EvdevHoldListener, _is_virtual_device
        from yazses.platform.linux.hotkey import resolve_key_id
    except Exception:
        return None
    key_id = cfg.hotkey.key if cfg is not None else "space"
    try:
        _, code = resolve_key_id(key_id)
    except Exception:
        return ("Hotkey device", "WARN", f"unknown hotkey {key_id!r}")
    try:
        listener = EvdevHoldListener(200, lambda _l: None, lambda: None, key_code=code)
        devs = listener._find_keyboards()
    except Exception as exc:
        # Permission / no-device issues are already surfaced by "Keyboard capture".
        return ("Hotkey device", "SKIP", f"could not enumerate input devices ({exc})")
    real = [d for d in devs if not _is_virtual_device(d)]
    if not real:
        dev = devs[0]
        return (
            "Hotkey device", "FAIL",
            f"bound to virtual device {dev.name!r} — real keypresses are not seen. "
            "Ensure your keyboard is in /dev/input and you are in the 'input' group.",
        )
    # The listener watches every real keyboard, so the hotkey fires no matter
    # which one you type on. Report them all.
    #
    # `d.path` is narrowed rather than formatted straight: evdev 2.0.0 widened
    # `InputDevice.path` to `str | bytes` (the constructor now takes a path-like), and
    # formatting a `bytes` into an f-string yields `b'/dev/input/event3'`, which reads
    # as corruption in a diagnostic whose whole job is to be believed. `list_devices()`
    # still yields `str`, so this is the union being honest, not a value we have seen.
    return ("Hotkey device", "OK", ", ".join(f"{d.name} ({_path_str(d.path)})" for d in real))


def _path_str(path: "str | bytes") -> str:
    """A device path as text, whichever half of evdev's union it arrives as."""
    return path.decode(errors="replace") if isinstance(path, bytes) else str(path)


def _yazses_paths_on_path() -> list[str]:
    """Distinct resolved paths of `yazses` executables found on PATH (which -a).

    A candidate counts only when the shell could actually run it: a regular file with
    the execute bit, the same test ``shutil.which`` applies. A bare ``exists()`` also
    matched a *directory* named ``yazses`` -- a source checkout under a PATH entry such
    as ``.`` or ``~/src`` -- and a non-executable leftover, so doctor warned about
    "multiple yazses on PATH" when only one could ever run.

    One unreadable PATH entry (an ``EACCES`` from ``stat``, e.g. another user's
    ``bin`` inherited through ``sudo -E``) is skipped instead of raised: this runs
    unguarded inside ``run_doctor``, and on Python < 3.14 ``Path.exists`` re-raises
    ``PermissionError``, which took the whole report down.
    """
    seen: list[str] = []
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d:
            continue
        cand = Path(d) / "yazses"
        try:
            if not (cand.is_file() and os.access(cand, os.X_OK)):
                continue
            real = str(cand.resolve())
        except (OSError, RuntimeError):  # unreadable entry / symlink loop: not runnable
            continue
        if real not in seen:
            seen.append(real)
    return seen


def _systemd_execstart() -> str | None:
    """The ExecStart binary path of the `yazses` user service, or None.

    None when not systemd-managed (no unit / not Linux / systemctl unavailable).
    """
    import re
    import subprocess

    if sys.platform != "linux":
        return None
    try:
        r = subprocess.run(
            ["systemctl", "--user", "show", "yazses", "-p", "ExecStart", "--value"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:
        return None
    out = r.stdout.strip()
    if not out:
        return None
    m = re.search(r"path=([^;\n]+?)\s*(?:;|$)", out)
    return m.group(1) if m else None


def _service_health_checks() -> list[_Check]:
    """Report a failed or crash-looping systemd unit, with the cause and the commands.

    "Starts at login: yes" only says the unit is *enabled*; a unit that systemd has given
    up on is still enabled. This reads the live state and the journal tail, so the row says
    why it is down and what to type — not just that it is. Silent when healthy, when there
    is no systemd user manager, or when the only finding is the missing-ExecStart case
    that `_install_consistency_checks` already reports.
    """
    if sys.platform != "linux":
        return []
    try:
        from yazses.system import servicehealth

        state = servicehealth.collect_service_state()
        if state is None:
            return []
        findings = [
            f for f in servicehealth.classify_service(state, servicehealth.read_distro_family())
            if f.slug not in ("exec-missing", "not-started")
        ]
    except Exception:  # noqa: BLE001 — a probe must never break doctor
        return []
    if not findings:
        return []
    detail = servicehealth.render(findings).replace("  ✗ ", "", 1).lstrip()
    return [("Service health", "FAIL", detail)]


def packs_row(use, scope: str) -> _Check | None:
    """The ``Add-ons`` row (ADR-028, owner answer to question 4). Pure.

    ``use`` is a :class:`yazses.packs.manage.DiskUse`; ``scope`` is the update launcher's
    ``install_scope()`` (``"user"``, ``"machine"`` or ``"unknown"``). Two facts earn a
    row, and both name ``yazses packs remove --all`` with what it frees:

    * add-ons this copy never loads (another build's packs, or the leftovers of an
      unfinished install) — WARN, since that is disk held for nothing;
    * an all-users install while this user has add-ons — OK, a statement: Windows runs an
      all-users uninstaller as the administrator, whose profile is not this user's, so
      the uninstaller cannot remove them (the per-user uninstaller does).

    Nothing at all when neither holds, which is every install without add-ons and every
    install that is not the Windows installer build.
    """
    from yazses.packs.policy import human_bytes

    mine = use.total
    unused = use.unused
    all_users = scope == "machine" and mine > 0
    if unused <= 0 and not all_users:
        return None
    lines: list[str] = []
    if unused > 0:
        frees = f"frees {human_bytes(mine)}"
        if use.this_build:
            frees += (
                f", including this build's {human_bytes(use.this_build)}, which you then "
                "reinstall with `yazses packs install <name>`"
            )
        lines.append(
            f"{human_bytes(unused)} of add-ons are not used by this copy of YazSes (another "
            "build's, or an unfinished install's).\n"
            f"     Free the space:  yazses packs remove --all   ({frees})"
        )
    if all_users:
        lines.append(
            "YazSes is installed for all users, so uninstalling it cannot remove your "
            "add-ons (Windows runs that uninstaller as the administrator).\n"
            "     Before uninstalling, each user who added some runs:  yazses packs "
            f"remove --all   (frees {human_bytes(mine)} for you)"
        )
    return ("Add-ons", "WARN" if unused > 0 else "OK", "\n     ".join(lines))


def _packs_check(platform) -> _Check | None:
    """Gather the facts for :func:`packs_row`. A diagnostic: never raises."""
    try:
        from yazses.packs.context import load_context
        from yazses.packs.layout import PackLayout
        from yazses.packs.manage import disk_use
        from yazses.platform.factory import get_pack_paths

        data_dir = get_pack_paths().data_dir
        # The common case, and every OS but Windows: no pack folder, no row, no work.
        if not PackLayout.under(data_dir).root.is_dir():
            return None
        use = disk_use(load_context(data_dir=data_dir))
        scope = "unknown"
        launcher = getattr(platform, "update_launcher", None)
        if launcher is not None:
            try:
                scope = str(launcher.install_scope())
            except Exception:  # noqa: BLE001 - an unknown scope only drops a sentence
                scope = "unknown"
        return packs_row(use, scope)
    except Exception:  # noqa: BLE001 - a diagnostic must not take doctor down
        return None


def _install_consistency_checks() -> list[_Check]:
    """Catch the deployment traps that make a daemon silently run wrong/old code:
    multiple installs on PATH, and a systemd ExecStart that points at a missing
    or different binary (the `203/EXEC` crash-loop)."""
    if sys.platform != "linux":
        return []
    out: list[_Check] = []

    paths = _yazses_paths_on_path()
    if len(paths) > 1:
        out.append((
            "Install", "WARN",
            "multiple yazses on PATH (" + ", ".join(paths) + ") — keep one "
            "(uninstall the extras) so updates can't leave stale copies behind",
        ))

    exec_path = _systemd_execstart()
    if exec_path is not None:
        if not Path(exec_path).exists():
            out.append((
                "systemd unit", "FAIL",
                f"ExecStart={exec_path} does not exist — the service crash-loops "
                "(status 203/EXEC) and `yazses start`/`restart` start nothing.\n"
                "     Repair it with:  yazses autostart enable   "
                "(rewrites the unit to point at the install you run it from)",
            ))
        else:
            daemon = shutil.which("yazses-daemon")
            if daemon and str(Path(daemon).resolve()) != str(Path(exec_path).resolve()):
                # Both branches used to name the fault and no remedy, on the page
                # someone opens when the daemon is running the wrong build.
                # `install_autostart` already rewrites a stale unit -- via
                # `autostart.needs_rewrite` -- and `yazses autostart enable` is the only
                # command that reaches it. Naming WHICH install it will point at matters
                # here specifically: this warning fires because there are two, and the
                # unit follows whichever one runs the command, not whichever is on PATH.
                out.append((
                    "systemd unit", "WARN",
                    f"ExecStart={exec_path} differs from the yazses-daemon on PATH "
                    f"({daemon}) — the service may run a different or older build.\n"
                    "     Point it at the one you want:  yazses autostart enable   "
                    "(run it from that install)",
                ))
            else:
                out.append(("systemd unit", "OK", f"ExecStart={exec_path}"))
    return out


# ANSI colours for the doctor report. Emitted only to a real terminal so piped
# or redirected output (logs, `yazses doctor | grep`) stays plain text.
_ANSI = {
    "reset": "\033[0m", "bold": "\033[1m", "dim": "\033[2m",
    "red": "\033[31m", "green": "\033[32m", "yellow": "\033[33m",
    "bred": "\033[1;31m", "bgred": "\033[1;97;41m",
}


def _color_enabled() -> bool:
    # streams.stdout_isatty() rather than sys.stdout.isatty(): a windowed
    # PyInstaller build has no console, so sys.stdout is None and the raw call
    # raises AttributeError — turning `doctor` into a crash dialog on Windows.
    return streams.stdout_isatty() and os.environ.get("NO_COLOR") is None


def _c(text: str, *styles: str) -> str:
    if not _color_enabled():
        return text
    return "".join(_ANSI[s] for s in styles) + text + _ANSI["reset"]


def _format_check(name: str, status: str, detail: str) -> str:
    """Render one doctor line, colouring the status tag and — for failures —
    making the fix (and any `sudo …` command in it) stand out in red/bold."""
    tag_style = {
        "OK": ("green",), "FAIL": ("bgred",), "WARN": ("yellow", "bold"),
        "SKIP": ("dim",),
    }.get(status, ("bold",))
    tag = _c(f"[{status}]", *tag_style)
    # Highlight command lines (indented `sudo …`/tool invocations) so the one
    # action a user must take — e.g. `sudo usermod -aG input $USER` — is obvious.
    lines = detail.split("\n")
    styled = []
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith(("sudo ", "sg ", "yazses ")) or " sudo " in ln:
            styled.append(_c(ln, "bred", "bold") if status == "FAIL" else _c(ln, "bold"))
        elif status == "FAIL":
            styled.append(_c(ln, "red"))
        else:
            styled.append(ln)
    detail_out = "\n".join(styled)
    return f"  {tag} {name}: {detail_out}"


def portaudio_advice(platform_name: str) -> str:
    """How to get the PortAudio runtime back, on the OS actually running. Pure.

    This line said `sudo apt install libportaudio2` on every operating system,
    including the two where there is no apt. It is only *true* on Debian-family
    Linux, and there it is the single commonest reason a fresh `pipx`/`uv tool`
    install has no microphone — nothing pulls `libportaudio2` in.

    Elsewhere the cause is different, not just the package manager: the
    `sounddevice` wheels for macOS and Windows **bundle** PortAudio (the module
    falls back to `_sounddevice_data/portaudio-binaries` when the system library
    is absent), so an import failure there means a broken or partial install
    rather than a missing system package. Reinstalling the wheel is the fix that
    matches the cause; Homebrew is offered only as the source-install fallback.
    """
    if platform_name == MACOS_PLATFORM_NAME:
        return (
            "PortAudio could not be loaded, so no audio device can be opened. The "
            "sounddevice wheel bundles it on macOS, so this usually means a partial "
            "install — run: pip install --force-reinstall sounddevice  "
            "(built from source instead? then: brew install portaudio)"
        )
    if platform_name == WINDOWS_PLATFORM_NAME:
        return (
            "PortAudio could not be loaded, so no audio device can be opened. The "
            "sounddevice wheel bundles it on Windows, so this means a broken or "
            "partial install — run: pip install --force-reinstall sounddevice"
        )
    if platform_name.startswith(BSD_PREFIXES):
        return (
            "PortAudio is not installed, so no audio device can be opened — "
            "run: sudo pkg install portaudio  (or build audio/portaudio from ports)"
        )
    return (
        "PortAudio is not installed, so no audio device can be opened — "
        "run: sudo apt install libportaudio2  (pipx/uv installs do not pull it in; "
        "on Fedora it is portaudio, on Arch portaudio)"
    )


def portaudio_init_advice(platform_name: str) -> str:
    """PortAudio loaded and failed to start — what that means, per OS. Pure.

    The counterpart to `portaudio_advice`, and the reason the two exist separately:
    every message there names an install or a reinstall, and none of them can help
    here. `Pa_Initialize()` failing proves the library is present — it is the thing
    that raised — so the fault is the machine's audio system, not the package.

    Found on a Windows Server 2022 box with zero sound devices, where the reinstall
    advice was printed against a flawless install.
    """
    if platform_name == WINDOWS_PLATFORM_NAME:
        return (
            "PortAudio is installed but could not start, so this machine has no usable "
            "audio system — reinstalling will not help. Check that a microphone is "
            "present and enabled in Settings > System > Sound, and that the Windows "
            "Audio service is running (services.msc). Remote/server sessions often "
            "have no audio device at all."
        )
    if platform_name == MACOS_PLATFORM_NAME:
        return (
            "PortAudio is installed but could not start, so this machine has no usable "
            "audio system — reinstalling will not help. Check a microphone is connected "
            "and selected in System Settings > Sound > Input."
        )
    return (
        "PortAudio is installed but could not start, so this machine has no usable "
        "audio system — reinstalling will not help. Check the sound server is running "
        "(`systemctl --user status pipewire pulseaudio`) and that an input device "
        "exists (`arecord -l`). A container needs /dev/snd passed through."
    )


def microphone_detail(
    state: str,
    *,
    snap_pending: bool,
    no_portaudio: bool,
    platform_name: str,
    advice: str = "",
    portaudio_uninitialised: bool = False,
) -> str:
    """What to print beside a failing microphone check. Pure.

    Extracted so the branch can be tested without running the whole doctor, which is
    how this file already treats every other decision it makes.

    The ordering matters. Inside the snap, PortAudio ships with the package, so an
    un-connected `audio-record` interface is the cause and must win. Then a PortAudio
    runtime that cannot load, because `check_microphone` reports the same `UNKNOWN`
    for that as for a machine with no input hardware and the two need opposite
    actions. Only then the OS's own remedy.

    `advice` is `PermissionsBackend.how_to_grant_microphone()`. It arrives as an
    argument rather than being fetched here so the whole decision stays pure and
    testable per-OS from a Linux box — and it exists at all because this row used to
    end at the bare word "denied" on every platform, while Windows kept perfectly
    good microphone advice on a check that always answers OK.

    Naming a package unconditionally would be as wrong as never naming it: a machine
    that has PortAudio and no microphone must not be sent to a package manager. That is
    also why `portaudio_uninitialised` is a *separate* branch rather than folded into
    `no_portaudio`: a library that loaded and failed to start cannot be reinstalled into
    working, and telling someone to try is the same defect one line further on.
    """
    if snap_pending:
        return "not granted — run: sudo snap connect yazses:audio-record"
    if no_portaudio:
        return portaudio_advice(platform_name)
    if portaudio_uninitialised:
        return portaudio_init_advice(platform_name)
    if advice:
        return f"{state} — {advice}"
    return state


def run_doctor(
    check_mic: bool = False, mic_seconds: float = 2.0, *, emit: bool = True
) -> list[_Check]:
    """Run every check, print the report unless *emit* is false, and return the rows."""
    platform = get_platform()
    perms = platform.permissions
    paths = platform.paths

    # Load config once up front so the version/daemon/model/config checks can use
    # it; a malformed config degrades to defaults rather than crashing doctor.
    cfg = None
    try:
        from yazses.config import load_config
        # load_config returns defaults when the path is absent; pass it directly
        # rather than None (None falls back to the default user config path).
        cfg = load_config(paths.config_file)
    except Exception:
        cfg = None

    checks: list[_Check] = []

    # An experimental backend must say so here, not only in the docs. `doctor` is
    # the one place a user checks before trusting the tool, and "it printed OK" on
    # a platform nobody has run is exactly how an overclaim reaches someone.
    if platform.extras.get("experimental"):
        checks.append((
            "Platform",
            "WARN",
            f"{platform.name} — experimental: wired up and unit-tested, but never run "
            f"on real {platform.extras.get('family', 'this')} hardware. Please report "
            f"what happens: https://github.com/MSKazemi/yazses/issues",
        ))
    else:
        checks.append(("Platform", "OK", platform.name))
    checks.append(_version_check())
    # Only ever a row on an Intel Mac, where the dependencies -- not YazSes -- have
    # begun dropping x86_64 wheels, and each one that drops takes a Python version
    # with it. Placed next to Version because it is the same question asked forwards:
    # what am I running, and what will still install tomorrow. Nothing else in the
    # product can raise this, because the failure happens during a *re*-install,
    # after the running copy is gone. See system/intel_macos.py (#264).
    intel_row = ceiling_advice(sys.platform, platform_module.machine(), sys.version_info[:2])
    if intel_row is not None:
        checks.append(intel_row)
    # Sits directly under Version on purpose: "what am I running" and "is there
    # anything newer" are one question to the user, and the second half was
    # unanswerable from anywhere in the product.
    checks.append(_update_check_check(
        bool(getattr(getattr(cfg, "general", None), "update_check", False)),
        managed_by=_update_managed_by(),
    ))
    # macOS .app without a `yazses` command: before the first row that says to run one.
    bundle_cli = _bundle_cli_check(platform.name)
    if bundle_cli is not None:
        checks.append(bundle_cli)
    daemon_row, daemon_info = _daemon_check(platform)
    checks.append(daemon_row)
    autostart = _autostart_check(platform)
    if autostart is not None:
        checks.append(autostart)

    # Install/lifecycle sanity: duplicate installs + a systemd ExecStart that
    # points at a missing/different binary (the silent "restart starts nothing").
    checks.extend(_install_consistency_checks())
    checks.extend(_service_health_checks())
    # Windows installer build only (ADR-028): add-ons this copy never loads, and the
    # all-users uninstall that cannot remove a user's add-ons. No pack folder, no row.
    packs = _packs_check(platform)
    if packs is not None:
        checks.append(packs)

    # Snap interface connections. Before keyboard capture on purpose: a
    # disconnected `raw-input` is the *cause* of the capture failure reported
    # below, and a user reading top-down should meet the cause first.
    checks.extend(_snap_interface_checks())

    # Keyboard capture
    checks.append(_with_daemon_view(
        _keyboard_capture_check(perms, platform.name), "keyboard_capture", daemon_info
    ))
    listener = _snap_hotkey_listener_check(
        platform.name, cfg.hotkey.key if cfg is not None else "auto"
    )
    if listener is not None:
        checks.append(listener)

    # macOS only: the second grant the same hotkey needs. Placed directly after
    # keyboard capture because the two are one question to the user ("does my
    # dictation key work?") that macOS splits into two switches in two panes.
    input_mon = _input_monitoring_check(perms, platform.name)
    if input_mon is not None:
        checks.append(_with_daemon_view(input_mon, "input_monitoring", daemon_info))

    # Windows only: "Keyboard capture: ok" is about installing the hook and says
    # nothing about elevated windows, which UIPI excludes either way. Without
    # this line doctor reads as "input works everywhere" while dictation into an
    # admin window silently goes nowhere.
    elevation = _elevation_check(platform.name)
    if elevation is not None:
        checks.append(elevation)

    # ADR-v2-011 role map, when [modality] is on. Absent otherwise.
    modality = _modality_roles_check(cfg)
    if modality is not None:
        checks.append(modality)

    # Which input device the hotkey actually binds to (real keyboard vs a virtual
    # injector device). Surfaces the dead-hotkey failure mode directly.
    hotkey_dev = _hotkey_device_check(cfg)
    if hotkey_dev is not None:
        checks.append(hotkey_dev)

    # Microphone
    mic = perms.check_microphone()
    mic_detail = mic.value
    pa_state = None
    if mic not in (PermissionState.OK, PermissionState.NOT_APPLICABLE):
        from yazses.system.setup import portaudio_state, snap_mic_pending

        # One probe, two facts: importing sounddevice runs Pa_Initialize(), so the
        # exception type is what separates "the library is absent" from "the library
        # started and this machine has no audio system". Calling two booleans would
        # import — and fail — twice.
        pa_state = portaudio_state()
        mic_detail = microphone_detail(
            mic.value,
            snap_pending=snap_mic_pending(),
            no_portaudio=pa_state == "missing",
            portaudio_uninitialised=pa_state == "uninitialised",
            platform_name=platform.name,
            advice=perms.how_to_grant_microphone(),
        )
    mic_row: _Check = (
        "Microphone",
        "OK" if mic in (PermissionState.OK, PermissionState.NOT_APPLICABLE) else "FAIL",
        mic_detail,
    )
    # The daemon answers for the permission only, so it must not overrule a row that is
    # about an audio library that will not load.
    if pa_state not in ("missing", "uninitialised"):
        mic_row = _with_daemon_view(mic_row, "microphone", daemon_info)
    checks.append(mic_row)

    # Opt-in passive mic-level vs VAD threshold (records a short ambient clip).
    if check_mic and cfg is not None:
        checks.append(_mic_level_check(cfg, mic_seconds))

    # Camera — only when a camera feature is enabled. Placed after the microphone
    # because the two read as one question ("what input hardware can YazSes
    # reach?"), and because a camera row is the rarer of the two by design.
    camera = _camera_check(perms, cfg)
    if camera is not None:
        checks.append(camera)
    # A covered camera (#923), under the camera row. Nothing unless detection is on.
    try:
        cover = _camera_cover_check(cfg, platform, camera)
    except Exception:  # pragma: no cover - defensive, like the health rows below
        cover = ("Camera cover", "SKIP", "unknown — the covered-camera probe failed")
    if cover is not None:
        checks.append(cover)
    # OpenCV, beside the camera it serves -- whenever an OpenCV build is installed, not
    # only while a camera feature is on: a half-deleted cv2 is found before the user
    # switches one on and wonders why it crashes.
    opencv = _opencv_check()
    if opencv is not None:
        checks.append(opencv)

    # Hands-free health, directly below the camera row that decides whether any of it can
    # run at all (#416). Nothing on an ordinary install; for somebody who enabled a camera
    # capability, this is where "nothing happens and no surface says why" stops being the
    # failure mode. Defensive because it is a diagnostic: a health probe that turns `doctor`
    # into a traceback removes the one command that was going to explain the problem.
    try:
        checks.extend(_handsfree_checks(cfg, platform, camera))
    except Exception:  # pragma: no cover - defensive
        checks.append(("Hands-free health", "SKIP",
                       "unknown — the hands-free health probe itself failed; please report "
                       "this with the rest of this output"))
    # Implicit refinement's click producer (#607), beside the hands-free rows it feeds.
    # Nothing on a default install; two attribute reads otherwise.
    click_observer = _click_observer_check(cfg, platform, live=daemon_info.get("gaze_refine"))
    if click_observer is not None:
        checks.append(click_observer)

    # Linux-specific injection tools
    if sys.platform == "linux":
        is_wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        is_x11 = bool(os.environ.get("DISPLAY"))
        session = "Wayland" if is_wayland else ("X11" if is_x11 else "unknown")
        session_ok = is_wayland or is_x11
        checks.append(_session_type_check(session, session_ok))

        # Injection backends are informational (only one is needed per session);
        # the actual pass/fail signal is the "Injection" readiness check below.
        checks.append(_tool("xdotool", required=False))
        checks.append(_tool("ydotool", required=False))
        checks.append(_tool("wtype",   required=False))
        checks.append(_tool("xclip",   required=False))
        checks.append(_tool("wl-copy", required=False))

        configured = getattr(getattr(cfg, "injection", None), "backend", "auto")
        consent = getattr(getattr(cfg, "injection", None), "portal_consent", "ask")
        checks.extend(_injection_readiness(is_wayland, is_x11, configured, consent))
        checks.append(_injection_layout_check(cfg))

        # Whether "focus the browser" can work here. Wayland cannot, by design.
        window_focus = _window_focus_check(is_wayland, is_x11, cfg)
        if window_focus is not None:
            checks.append(window_focus)

    # Model cache (Hugging Face)
    # Ask huggingface_hub rather than re-deriving: HF_HUB_CACHE and
    # XDG_CACHE_HOME both override HF_HOME, and a wrong path here sends anyone
    # placing the model by hand to a directory nothing reads.
    from yazses.stt.download import hub_cache_dir

    hf_cache = hub_cache_dir()
    checks.append(_model_cache_check(hf_cache))

    # Whether the decoder can load at all. Deliberately *before* the model row: a
    # model that is merely not downloaded yet is a warning, an engine that will not
    # load is the reason nothing will ever be typed, and the order they are read in is
    # the order they should be fixed in.
    if cfg is not None:
        engine = getattr(cfg.stt, "engine", "")
        checks.append(_stt_engine_check(engine))
        engine_check = _configured_engine_check(engine)
        if engine_check is not None:
            checks.append(engine_check)

    # Configured STT model availability (downloaded vs fetched-on-first-use).
    if cfg is not None:
        checks.append(_model_check(cfg.stt.model, hf_cache))

    # Config dir — create it if absent (first-run scenario)
    if paths.config_dir.exists():
        checks.append(("Config dir", "OK", str(paths.config_dir)))
    else:
        try:
            paths.config_dir.mkdir(parents=True, exist_ok=True)
            checks.append(("Config dir", "OK", f"{paths.config_dir} (created)"))
        except OSError as exc:
            checks.append(("Config dir", "FAIL", f"could not create: {exc}"))

    # Active config file, hotkey, and STT prompt summary.
    if cfg is not None:
        checks.extend(_config_summary(
            cfg,
            paths.config_file,
            live_hotkey=str(daemon_info.get("hotkey") or ""),
            platform_default=getattr(platform, "default_hotkey", ""),
        ))

    # EMG serial port (when configured)
    try:
        if cfg is None:
            raise RuntimeError("config unavailable")
        emg_port = _emg_port_check(cfg.emg.device_port)
        if emg_port is not None:
            checks.append(emg_port)
        if cfg.emg.ble_address:
            # This row used to print a flat OK for the configured address, which was
            # a claim about nothing: `_build_activation_sources` read only
            # `device_port`, so a BLE armband was configured, reported healthy, and
            # never connected. The wiring exists now, and the one thing that can
            # still make it a no-op is a missing `bleak` -- BLEEMGBackend.run()
            # logs and returns in that case, which nobody watching a hotkey would
            # see. An address alone is not a working device, so do not say OK for one.
            from importlib.util import find_spec

            has_bleak = find_spec("bleak") is not None
            if has_bleak:
                ble_detail = cfg.emg.ble_address
            else:
                from yazses.system.remedy import install_hint

                ble_detail = (
                    f"{cfg.emg.ble_address} — bleak is not installed, so nothing will "
                    f"connect. {install_hint('ble')}"
                ).rstrip()
            checks.append((
                "EMG BLE address",
                "OK" if has_bleak else "WARN",
                ble_detail,
            ))
        prosody = _prosody_check(cfg.prosody.enabled)
        if prosody is not None:
            checks.append(prosody)
        dysfluency = _dysfluency_check(cfg.accessibility.dysfluency_friendly)
        if dysfluency is not None:
            checks.append(dysfluency)
        hotwords = _hotwords_optin_check(cfg)
        if hotwords is not None:
            checks.append(hotwords)
        voiceguard = _voiceguard_check(cfg, paths.data_dir)
        if voiceguard is not None:
            checks.append(voiceguard)
        try:
            checks.append(_biosignal_check(cfg, paths.data_dir))
        except Exception as exc:  # a diagnostic must not hide the checks after it
            checks.append(("Biosignal switch", "WARN", f"could not be checked: {exc}"))
        # Every enabled capability whose optional libraries are missing, from the
        # feature registry rather than a hand-kept list. The list this replaced named
        # four features, told end users to run `uv sync --extra …` (a command that
        # only does anything inside a source checkout), and probed `l2cs` for gaze,
        # whose default backend is mediapipe — a WARN on a working install.
        checks.extend(_dormant_feature_checks(cfg))
        # AT-SPI is a system package, not a pip extra, so the registry cannot know it.
        pilot = _extra_check("pilot (AT-SPI)", cfg.pilot.enabled,
                             "pyatspi", "apt install python3-pyatspi gir1.2-atspi-2.0")
        if pilot is not None:
            checks.append(pilot)
        # v2 features gated on config (not a module): report when half-configured.
        if cfg.agent.enabled and not cfg.agent.slm_model_path:
            checks.append(("agent planner", "WARN",
                           "dormant — set [agent] slm_model_path"))
        polyglot = _polyglot_check(cfg)
        if polyglot is not None:
            checks.append(polyglot)
        if cfg.bridge.enabled:
            checks.append(("glasses↔desktop bridge", "OK",
                           f"will listen on port {cfg.bridge.listen_port}"))
    except Exception:
        pass

    if not emit:
        return checks

    print(f"YazSes doctor ({platform.name}):")
    for name, status, detail in checks:
        print(_format_check(name, status, detail))

    # Bottom-line verdict — the one thing a user wants to know: "am I good, and
    # what do I do next?" Summarises the checks above into a single next step.
    print("")
    print(_verdict_line(checks, cfg, platform))

    # Contact footer — where to report a problem doctor surfaced, or ask for a
    # feature. Keep this in step with src/yazses/branding.py.
    from yazses import branding

    print("")
    print("Need help, hit a bug, or want a feature?")
    print(f"  Author: {branding.AUTHOR} <{branding.EMAIL}>")
    print(f"  Issues: {branding.ISSUES}")
    return checks


#: Version of the `yazses doctor --json` object. Raise it when a key is renamed,
#: removed or changes meaning; adding a key does not need it.
JSON_SCHEMA_VERSION = 1


def has_failure(checks: list[_Check]) -> bool:
    """Whether any row is FAIL, which is what `yazses doctor --strict` exits 1 on. Pure."""
    return any(status == "FAIL" for _name, status, _detail in checks)


def json_report(checks: list[_Check], platform_name: str) -> dict[str, object]:
    """The `yazses doctor --json` object. Pure.

    **No row detail, by construction.** A detail is free text built from this machine and
    its config: the config path, microphone names (often named after their owner), a BLE
    address, an endpoint URL, and config values quoted back by `Config validity`.
    `system/report.py` hides several of those from a diagnostic bundle by looking at the
    config *key*, which cannot be done to a finished sentence, and `redact_text` alone
    only covers the home folder and the account name. So only the row name and its status
    leave here. Row names are fixed strings written in this codebase; keep them that way,
    and never interpolate a user's value into one.
    """
    # Imported here: reading it walks the package metadata, and `status` imports this module.
    from yazses import __version__

    statuses = [status for _name, status, _detail in checks]
    counts = {tag.lower(): statuses.count(tag) for tag in ("OK", "WARN", "FAIL", "SKIP")}
    result = "fail" if counts["fail"] else "warn" if counts["warn"] else "ok"
    return {
        "schema_version": JSON_SCHEMA_VERSION,
        "yazses": __version__,
        "platform": platform_name,
        "result": result,
        "counts": counts,
        "checks": [
            {"name": name.strip(), "status": status} for name, status, _detail in checks
        ],
    }


def _verdict_line(checks: list[_Check], cfg, platform) -> str:
    """One-line summary of the doctor run + the concrete next command to run.

    ``✗`` when anything failed, ``▲`` when only optional warnings remain, ``✓``
    when everything passed. Coloured to match the check tags above.
    """
    fails = sum(1 for c in checks if c[1] == "FAIL")
    warns = sum(1 for c in checks if c[1] == "WARN")
    # NOT `tag == "OK"`: a stale daemon is running *and* WARN, and reading the
    # tag told a running daemon to `yazses start`.
    daemon = next((c for c in checks if c[0] == "Daemon"), None)
    running = daemon is not None and daemon[2].startswith(_RUNNING_PREFIX)
    stale = daemon is not None and running and daemon[1] == "WARN"
    # The `Hotkey` row is WARN for exactly one reason -- the running daemon is bound to a
    # different key than the file configures (`hotkey_drift_note`). It matters here and
    # not only there, because this line is the last thing read and the only one acted on:
    # it used to close a run that had just explained the configured key does nothing with
    # "you're all set -- hold <that key> to dictate". Naming the dead key is bad; naming
    # it as the closing instruction, one line below the warning, is worse than silence.
    hotkey_row = next((c for c in checks if c[0] == "Hotkey"), None)
    drifted = hotkey_row is not None and hotkey_row[1] == "WARN"
    # Resolve the hotkey for the "hold X to dictate" hint (sentinels → default).
    key = getattr(getattr(cfg, "hotkey", None), "key", "") or ""
    if key in ("", "auto"):
        key = getattr(platform, "default_hotkey", "your hotkey")
    dictate_hint = "hold %s to dictate" % key
    if fails:
        n = fails
        return _c(
            f"✗ {n} problem{'s' if n != 1 else ''} to fix — see the [FAIL] line"
            f"{'s' if n != 1 else ''} above, fix "
            f"{'them' if n != 1 else 'it'}, then re-run `yazses doctor`.",
            "bred", "bold",
        )
    if not running:
        start_hint = f"run `yazses start`, then {dictate_hint}"
    elif drifted:
        # `dictate_hint` names the configured key, which is correct *after* the restart
        # and only after it -- so the restart has to come first in the sentence.
        start_hint = f"run `yazses restart` to bind the key you configured, then {dictate_hint}"
    elif stale:
        start_hint = f"run `yazses restart` to pick up the upgrade, then {dictate_hint}"
    else:
        start_hint = "you're all set — " + dictate_hint
    if warns:
        n = warns
        # "Good to go (N optional warnings)" is right for a missing AT-SPI package and
        # wrong for this: dictation does nothing at all until the daemon is restarted, so
        # the summary must not file it under optional alongside the cosmetic ones.
        lead = (
            "▲ Dictation will not work until you restart"
            if drifted
            else f"▲ Good to go ({n} optional warning{'s' if n != 1 else ''} above)"
        )
        return _c(f"{lead} — {start_hint}.", "yellow", "bold")
    return _c(f"✓ Everything looks good — {start_hint}.", "green", "bold")
