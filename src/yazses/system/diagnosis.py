"""Turn a caught failure into something the user can act on.

`stt/errors.py` did this for exactly one failure — a missing speech model — and the
shape was right: *"failures the user can fix, phrased so they can fix them."* This
generalises it to the rest, because every other error in the daemon ends in a log
line and a `last_error` string that only `yazses status` can read.

**The gap this closes is not detection. It is telling anyone.** Measured on the
current build: a microphone that will not open is caught, logged, and written to
`last_error` — and then the daemon sets its state back to `IDLE`, which the tray
paints **idle blue**. A pipeline error does the same. So the user holds the key,
speaks a whole sentence, nothing is typed, and every surface they can see reports a
healthy daemon. The failure was noticed by the program and by nobody else.

Three rules hold this together:

* **Every failure gets a diagnosis, including the ones not listed here.** An
  unrecognised error falls through to a generic one that still names where it
  happened and still offers the report command. A classifier that returns None for
  the unexpected case would go quiet in exactly the situation the user most needs a
  message.
* **A diagnosis is advice, never a decision.** Nothing here changes what the daemon
  does — a wrong guess costs the user a misleading sentence, not a working feature.
  That is the same rule `looks_like_a_blocked_network` already follows.
* **Say the next command, not the category.** "Microphone unavailable" is a label.
  "Another program is using it — close it, or pick a different mic with `yazses
  audio devices`" is something to do.

Pure and dependency-free: no Qt, no notify-send, no config. The caller decides
whether to show it, which is what makes the rate-limit policy below testable
without a clock.
"""

from __future__ import annotations

from dataclasses import dataclass

# How long the same failure stays quiet after it has been reported once. A mic that
# will not open fails on *every* burst, and a user who holds the key five times in
# frustration must not collect five identical toasts — that trains people to dismiss
# YazSes notifications, which costs more than the missing repeats are worth.
REPEAT_SILENCE_S = 300.0


@dataclass(frozen=True)
class Diagnosis:
    """One failure, phrased for the person in front of the screen."""

    #: Stable identifier. Used to rate-limit repeats and, if the user ever chooses
    #: to file a report, to group them. Never shown.
    slug: str
    #: Notification title. Short enough for a toast on every OS.
    title: str
    #: What happened, in the user's terms — not the exception's.
    what: str
    #: The concrete next step. A command, a setting, or a physical action.
    fix: str
    #: A docs page with more, where one exists.
    doc: str | None = None
    #: Whether to offer "Prepare a bug report". True only where YazSes could not
    #: identify the failure: a recognised fault already carries the command that
    #: fixes it, and an issue about a missing ydotool helps nobody — least of all
    #: the person who now has two things to do.
    #:
    #: An explicit field rather than `slug.startswith("unknown-")`, which is what
    #: this used to be. That made the offer a consequence of a *naming convention*:
    #: a future recognised-but-unfixable fault would inherit "no button" silently,
    #: because nobody thought about the question at the moment of writing the rule.
    report_worthy: bool = False

    @property
    def body(self) -> str:
        """The toast body: what happened, then what to do about it."""
        return f"{self.what}\n{self.fix}"


#: Where the failure was caught. Kept coarse — this names the *stage*, and a stage
#: is something a user can reason about ("it never heard me" vs "it heard me and
#: nothing appeared"), unlike a module path.
CAPTURE = "capture"
TRANSCRIBE = "transcribe"
INJECT = "inject"
MEETING = "meeting"
STARTUP = "startup"

# The site sets `use_directory_urls: false`, so every page is `<name>.html`
# and NOT `<name>/`. These strings ship inside the binary, where a 404 is
# discovered by the user and by nobody else — `tests/test_diagnosis.py`
# checks each one against a real file in `docs/`.
_DOCS = "https://mskazemi.com/yazses"

# (slug, markers, title, what, fix, doc). Ordered most specific first; the first
# rule whose markers all appear wins. Markers are matched case-insensitively
# against the exception text *and* its class name, because the useful signal is
# sometimes only in one of them (`PortAudioError` carries a numeric message).
_RULES: tuple[tuple[str, tuple[str, ...], str, str, str, str | None], ...] = (
    (
        # `remote/local_proxy.RemoteInjectionError`. First, so that no word in its
        # message can select advice about the local machine.
        "remote-not-typed",
        ("remoteinjectionerror",),
        "YazSes could not type on the remote machine",
        "The remote session did not confirm the keystrokes.",
        "Look at the remote screen before dictating it again. If the connection is "
        "down, run `yazses remote --stop` and connect again.",
        None,
    ),
    (
        # "Try once more" is the generic decode advice, and for this failure it is advice
        # that cannot work: the next attempt allocates the same model and fails the same
        # way. The fix is a smaller model, which is a setting the project already exposes
        # and documents -- so this is exactly the case the module's own rule is about,
        # "say the next command, not the category".
        #
        # Matched on the class name as well as the text: a bare `MemoryError()` carries no
        # message at all, and `ct2` reports allocation failures with wording of its own.
        "out-of-memory",
        ("memoryerror",),
        "YazSes ran out of memory decoding that",
        "The speech model is too large for the memory available on this machine.",
        "Pick a smaller one — `yazses features` lists the models, and "
        "`[stt] model = \"base.en\"` is the usual step down from `small`/`medium`. "
        "Trying again will fail the same way.",
        f"{_DOCS}/configuration.html",
    ),
    (
        "out-of-memory",
        ("cannot allocate memory",),
        "YazSes ran out of memory decoding that",
        "The speech model is too large for the memory available on this machine.",
        "Pick a smaller one — `yazses features` lists the models, and "
        "`[stt] model = \"base.en\"` is the usual step down from `small`/`medium`. "
        "Trying again will fail the same way.",
        f"{_DOCS}/configuration.html",
    ),
    (
        "mic-busy",
        ("device unavailable",),
        "YazSes could not open your microphone",
        "Another program is using it, or the system took it away.",
        "Close whatever else is recording, then hold the key again. "
        "`yazses audio devices` lists what is available.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "mic-busy",
        ("errno -9985",),  # PortAudio: device unavailable
        "YazSes could not open your microphone",
        "Another program is using it, or the system took it away.",
        "Close whatever else is recording, then hold the key again. "
        "`yazses audio devices` lists what is available.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        # Harvested from a real machine's log rather than imagined: this is the *only*
        # warning a nine-hour session produced, five times, and the classifier written
        # the day before fell through to the generic wording for it. PortAudio index
        # -1 is "the default device", so this is the default failing to resolve — which
        # on PipeWire/ALSA happens while the default is being reconfigured (a Bluetooth
        # headset connecting, a monitor waking). `AudioRecorder.start` retries three
        # times, and on this machine it has always recovered.
        # `-1` specifically, not any index. PortAudio renders the failing device number
        # into the message, so a bare "error querying device" also matched a PINNED mic
        # that had been unplugged -- and answered it with "it retries, this normally
        # passes on its own. If it keeps happening, pin the microphone you want", which
        # the user has already done and which will never pass on its own. A numbered
        # device now falls through to `mic-missing` below, whose advice is to re-pin or
        # clear the pin.
        "mic-default-unresolved",
        ("error querying device -1",),
        "YazSes could not reach your default microphone",
        "The system's default input could not be read — usually because it was being "
        "switched at that moment.",
        "It retries, and this normally passes on its own. If it keeps happening, pin "
        "the microphone you want with `yazses audio use <name>` so a change of default "
        "cannot interrupt dictation.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        # The numbered counterpart of the rule above, and it works because the table is
        # ordered: `-1` matches that one first, and any other index lands here. Same
        # advice as the text form ("invalid device"), because it is the same fault --
        # PortAudio just phrases it by number when the device index is the thing it
        # could not query.
        "mic-missing",
        ("error querying device",),
        "YazSes cannot find the microphone it was told to use",
        "The pinned input device is not on this machine right now — unplugged, "
        "or renamed.",
        "Run `yazses audio use <name>` to pin a different one, or "
        "`yazses audio use \"\"` to follow the system default again.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        # The numeric alias, for the same reason `mic-busy` needed one for -9985: a
        # `PortAudioError` can arrive carrying only the code. -9996 is "Invalid device",
        # read from the installed library. Without this it fell into
        # "audio-backend-missing" and was answered with "install libportaudio2".
        "mic-missing",
        ("-9996",),
        "YazSes cannot find the microphone it was told to use",
        "The pinned input device is not on this machine right now — unplugged, "
        "or renamed.",
        "Run `yazses audio use <name>` to pin a different one, or "
        "`yazses audio use \"\"` to follow the system default again.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        "mic-missing",
        ("invalid device",),
        "YazSes cannot find the microphone it was told to use",
        "The pinned input device is not on this machine right now — unplugged, "
        "or renamed.",
        "Run `yazses audio use <name>` to pin a different one, or "
        "`yazses audio use \"\"` to follow the system default again.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        "mic-missing",
        ("no default input",),
        "YazSes cannot find a microphone",
        "The system reports no default input device.",
        "Plug one in, or select one in your sound settings, then run "
        "`yazses restart`.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    # ---- permission denials -------------------------------------------------
    #
    # These sit above `mic-permission` and the narrowing below exists for one
    # measured reason: `mic-permission`'s marker used to be the bare word
    # "permission", and `diagnose` folds the exception *class name* into the
    # matched text. So every `PermissionError` -- which is how a uinput denial,
    # an evdev denial and a refused portal consent all actually arrive -- matched
    # the microphone rule first and sent the user to the audio privacy pane to
    # fix a *typing* fault. `inject-permission` below was unreachable dead code.
    # Verified against the real classifier, not reasoned about:
    #   PermissionError(13, …, '/dev/uinput')      -> "not allowed to use the microphone"
    #   PermissionError(13, …, '/dev/input/event3')-> "not allowed to use the microphone"
    #   portal "user cancelled the permission dialog" -> same
    # Advice that cannot work is worse than the generic fallback, which at least
    # offers to collect a report.
    (
        # Above `portal-consent-denied`, whose bare "portal" marker would claim both.
        "portal-session-closed",
        ("portalsessionclosed",),
        "YazSes is no longer allowed to type",
        'Your desktop ended the "Remote Desktop" session YazSes types through.',
        "Run `yazses restart` to be able to approve it again.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "portal-session-interrupted",
        ("portalsessioninterrupted",),
        "YazSes stopped typing part-way",
        'The "Remote Desktop" session failed while typing, so only part of the text '
        "may have arrived. It was not typed a second time.",
        "Check the text where you were typing. If typing stays off, run "
        "`yazses restart`.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        # The user declined (or never answered) the desktop's consent dialog. Named
        # here because the wording they saw is "Remote Desktop", and a fix that does
        # not use their words is a fix they cannot follow.
        "portal-consent-denied",
        ("portal",),
        "YazSes was not allowed to type",
        'Your desktop asked to allow "Remote Desktop" — its name for the only '
        "Wayland way to type into another window — and the answer was no.",
        "Run `yazses restart` and approve it (YazSes asks for the keyboard alone: "
        "no screen capture, nothing sent anywhere). To stop being asked at all, run "
        "`yazses setup` — it installs ydotoold and the /dev/uinput rule — then log "
        "out and back in. On Debian 13, enable trixie-backports first: ydotool is "
        "only there.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "inject-permission",
        ("uinput",),
        "YazSes is not allowed to type",
        "Typing into other windows needs access to the input device, and it was "
        "refused.",
        "Run `yazses setup` — it installs ydotoold, adds you to the `input` group "
        "and writes the /dev/uinput udev rule. All three need a log out and back "
        "in before the device is readable. On Debian 13, ydotool is only in "
        "trixie-backports.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "hotkey-permission",
        ("/dev/input",),
        "YazSes cannot see the hold-to-talk key",
        "Reading the keyboard needs access to the input devices, and it was refused "
        "— so the hotkey does nothing and dictation never starts.",
        "Run `yazses setup`, then log out and back in. To test without logging out: "
        '`sg input -c "yazses restart"`.',
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "snap-mic-interface",
        ("audio-record",),
        "YazSes cannot hear you inside the snap",
        "The snap's microphone interface is not connected. A snap cannot connect "
        "its own, so the daemon starts and simply never opens the microphone.",
        "Grant it once:  sudo snap connect yazses:audio-record",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "snap-input-interface",
        ("raw-input",),
        "YazSes cannot see the hold-to-talk key inside the snap",
        "The snap's raw-input interface is not connected. Joining the `input` group "
        "alone cannot grant this inside confinement.",
        "Run `sudo snap connect yazses:raw-input` and `sudo usermod -aG input $USER`, "
        "then log out and back in.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "macos-accessibility",
        ("accessibility",),
        "YazSes is not allowed to type on this Mac",
        "macOS gates keystroke delivery behind Accessibility, and it has not been "
        "granted — so text is transcribed and then goes nowhere.",
        "System Settings → Privacy & Security → Accessibility → enable YazSes, "
        "then run `yazses restart`.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "macos-input-monitoring",
        ("input monitoring",),
        "YazSes cannot see the hold-to-talk key on this Mac",
        "macOS gates reading the keyboard behind Input Monitoring, and it has not "
        "been granted — so the hotkey does nothing at all.",
        "System Settings → Privacy & Security → Input Monitoring → enable YazSes, "
        "then run `yazses restart`.",
        f"{_DOCS}/troubleshooting.html",
    ),
    # Now the microphone rule, which must carry audio evidence of its own rather
    # than claiming every permission failure in the process. Split across several
    # rows because markers are AND-ed, and this is the file's established way of
    # spelling OR (see `mic-busy` and `mic-missing` above).
    (
        "mic-permission",
        ("permission", "mic"),
        "YazSes is not allowed to use the microphone",
        "The operating system refused access to audio input.",
        "Grant microphone permission to YazSes in your system privacy settings, "
        "then run `yazses restart`. `yazses doctor` shows what is missing.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        "mic-permission",
        ("permission", "audio"),
        "YazSes is not allowed to use the microphone",
        "The operating system refused access to audio input.",
        "Grant microphone permission to YazSes in your system privacy settings, "
        "then run `yazses restart`. `yazses doctor` shows what is missing.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        "mic-permission",
        ("permission", "portaudio"),
        "YazSes is not allowed to use the microphone",
        "The operating system refused access to audio input.",
        "Grant microphone permission to YazSes in your system privacy settings, "
        "then run `yazses restart`. `yazses doctor` shows what is missing.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        # `[audio] sample_rate` is a documented, editable key, and a device that does not
        # support the value produces this. Before the rule below was narrowed it landed in
        # "audio-backend-missing" and told the user to `apt install libportaudio2` -- a
        # library that is demonstrably present, because it is the thing that raised.
        "sample-rate-unsupported",
        ("invalid sample rate",),
        "Your microphone does not support the sample rate YazSes asked for",
        "`[audio] sample_rate` is set to a value this device cannot do.",
        "Remove the `sample_rate` line to use the default 16000, which the speech model "
        "expects and YazSes converts to when a device cannot record it. "
        "`yazses audio devices` lists what is available.",
        f"{_DOCS}/configuration.html",
    ),
    (
        # "portaudio" as a marker matched EVERY PortAudio failure, because the library
        # puts its own name in the exception class -- so this rule fired precisely when
        # its own diagnosis was impossible. If PortAudio could not be loaded it could not
        # raise a `PortAudioError`; you would get an `OSError: PortAudio library not
        # found`, which is what sounddevice actually raises and what this now matches.
        #
        # Four codes were landing here with advice that could not help: invalid sample
        # rate (-9997, now its own rule), unanticipated host error (-9999), internal
        # error (-9986) and incompatible stream host API (-9973). Those three fall
        # through to the stage wording, which says less but says nothing false.
        "audio-backend-missing",
        ("portaudio library not found",),
        "YazSes cannot reach your sound system",
        "The audio backend PortAudio could not be loaded.",
        "On Linux install it with `sudo apt install libportaudio2`, then run "
        "`yazses doctor`.",
        f"{_DOCS}/known-good-microphones.html",
    ),
    (
        # `inject/clipboard.PasteUnavailable`: the copy worked, only the keypress did
        # not. Without this the user is told the words are gone while they are one
        # Ctrl+V away.
        "inject-partly-typed-copied",
        ("copiedafterpartialtyping",),
        "Typing failed; your words are on the clipboard",
        "Part of the text may already be typed, so YazSes did not paste it again.",
        "Check where you were typing, delete any partial text, then press Ctrl+V "
        "(Ctrl+Shift+V in a terminal).",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "inject-copied-not-pasted",
        ("pasteunavailable",),
        "Your words are on the clipboard",
        "YazSes could not type your dictation, so it copied it to the clipboard.",
        "Click where you want the text and press Ctrl+V (Ctrl+Shift+V in a terminal).",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "inject-tool-missing",
        ("ydotool",),
        "YazSes transcribed your speech but could not type it",
        "The tool that types text into other windows is missing or not running.",
        # No "the transcript is in the log": at the default log level it is not, by
        # design (ADR-011). That sentence was only ever true because the failing
        # command line quoted the text into a WARNING, which was the leak (SEC-002).
        "Run `yazses doctor` — it names the exact command to install and start "
        "ydotool, then dictate it again.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "inject-tool-missing",
        ("xdotool",),
        "YazSes transcribed your speech but could not type it",
        "The tool that types text into other windows is missing.",
        "Install it (`sudo apt install xdotool`) or switch the injection backend "
        "in Settings. `yazses doctor` checks both.",
        f"{_DOCS}/troubleshooting.html",
    ),
    (
        "disk-full",
        ("no space left",),
        "YazSes ran out of disk space",
        "There is no room left to write audio, the transcript or the log.",
        "Free some space. If the learning corpus is large, "
        "`yazses corpus status` shows its size and can trim it.",
        None,
    ),
    (
        "out-of-memory",
        ("out of memory",),
        "YazSes ran out of memory",
        "The model needs more RAM than is free right now.",
        "Close some applications, or choose a smaller model in Settings "
        "(base.en needs far less than the large checkpoints).",
        None,
    ),
    (
        # `stt/errors.py` now raises a distinct `ComputeTypeUnsupportedError` for this,
        # but `diagnose()` is fed whatever was caught — including the raw ctranslate2
        # ValueError from any loader that does not go through that path. Its message
        # names the model, so without this it landed on `model-missing` below and was
        # answered with "run `yazses doctor` -- it reports whether the model is present
        # and downloadable". The model is present; downloading it again changes nothing.
        #
        # Marker taken from ctranslate2's own wording, stable across the types:
        # "Requested float16 compute type, but the target device or backend do not
        # support efficient float16 computation."
        "compute-type-unsupported",
        ("compute type",),
        "This machine cannot run that compute type",
        "`[stt] compute_type` is set to something your processor does not support. "
        "The speech model itself is present and fine.",
        "Remove the `compute_type` line from `[stt]` in your config.toml to use the "
        "default `int8`, which every CPU supports, then run `yazses restart`.",
        f"{_DOCS}/configuration.html",
    ),
    (
        "model-missing",
        ("model",),
        "YazSes could not load the speech model",
        "The transcription model could not be opened.",
        "Run `yazses doctor` — it reports whether the model is present and "
        "downloadable on this machine.",
        f"{_DOCS}/how-to/air-gapped.html",
    ),
)

# The stage-specific fallbacks, for a failure none of the rules recognise. Still
# actionable, because "something went wrong" is the message this module exists to
# replace.
_GENERIC: dict[str, tuple[str, str, str]] = {
    CAPTURE: (
        "YazSes could not record",
        "Something went wrong while opening or reading the microphone.",
        "Run `yazses doctor` to check your audio setup.",
    ),
    TRANSCRIBE: (
        "YazSes could not transcribe that",
        "The speech model failed while decoding what you said.",
        "Try once more. If it keeps happening, `yazses report` collects the "
        "details — it stays on your machine until you send it.",
    ),
    INJECT: (
        "YazSes could not type that",
        "Your speech was transcribed, but the text could not be delivered to the "
        "focused window.",
        "Run `yazses doctor` to check the injection backend.",
    ),
    MEETING: (
        "YazSes could not run the meeting",
        "Meeting recording could not start or finish.",
        "Run `yazses doctor`, then `yazses meeting status` to see what was kept.",
    ),
    STARTUP: (
        "YazSes could not start properly",
        "Something failed while the daemon was starting.",
        "Run `yazses doctor` — it checks each prerequisite in turn.",
    ),
}

_UNKNOWN = (
    "YazSes hit a problem",
    "An unexpected error stopped that from working.",
    "Run `yazses doctor`. If it looks healthy, `yazses report` collects the "
    "details — it stays on your machine until you choose to send it.",
)


def diagnose(error: BaseException | str, *, where: str = "") -> Diagnosis:
    """Explain *error* in terms the user can act on. Never raises, never returns None.

    *where* is one of the stage constants above and only chooses the fallback
    wording — a recognised failure is recognised wherever it is caught, because the
    same missing ydotool produces the same advice on any code path.

    The class name is folded into the matched text because some libraries put every
    useful word there and nothing in the message: `sounddevice.PortAudioError` can
    arrive carrying only an errno.
    """
    text = str(error or "").lower()
    if isinstance(error, BaseException):
        text = f"{type(error).__name__.lower()} {text}"

    for slug, markers, title, what, fix, doc in _RULES:
        if all(marker in text for marker in markers):
            return Diagnosis(slug=slug, title=title, what=what, fix=fix, doc=doc)

    title, what, fix = _GENERIC.get(where, _UNKNOWN)
    # The stage travels in the slug so repeats are rate-limited per stage: a failing
    # microphone and a failing injector are two problems, and silencing the second
    # because the first was just reported would hide it completely.
    return Diagnosis(
        slug=f"unknown-{where or 'general'}",
        title=title,
        what=what,
        fix=fix,
        report_worthy=True,
    )


def should_notify(
    slug: str,
    now: float,
    last_seen: dict[str, float],
    *,
    silence_s: float = REPEAT_SILENCE_S,
) -> bool:
    """Whether this failure is worth a toast right now. Pure; mutates *last_seen*.

    A broken microphone fails on every burst. Five identical toasts in a minute
    teach the user that YazSes notifications are noise, which costs more than the
    suppressed repeats are worth — and the state is still visible in the tray
    tooltip and `yazses status` throughout.

    Keyed by slug rather than by message text, so the same fault reported with a
    different errno each time is still one fault.
    """
    previous = last_seen.get(slug)
    if previous is not None and (now - previous) < silence_s:
        return False
    last_seen[slug] = now
    return True
