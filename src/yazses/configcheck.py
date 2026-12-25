"""Type-checking and repair for config files, biased toward staying up.

A dictation daemon is only useful if it is running when you reach for the key, so the
rule here is: **a config file must never be able to stop YazSes from starting.** Python
dataclasses enforce nothing at runtime, so before this existed a single mistyped value
sailed through ``load_config`` and detonated later, deep in the pipeline, with a message
that named neither the file nor the key — one quoted number turned every dictation burst
into ``ufunc 'less' did not contain a loop ...`` and the daemon looked perfectly healthy
while transcribing nothing (issue #52). A typo'd *key* was worse still: an unexpected
keyword argument aborted the whole load, so one bad character meant no daemon at all.

Both are now non-fatal. Values that can be repaired are repaired, values that cannot fall
back to their default, unknown keys are dropped, and every one of those decisions is
recorded as a :class:`ConfigProblem` so the daemon can log it, ``doctor`` can show it, and
the user can be told exactly which line to fix. Degrading loudly beats failing silently,
and both beat not starting.

Generic over dataclasses on purpose: it reads the annotations, so new config sections are
covered the day they are added, with nothing to remember.
"""
from __future__ import annotations

import dataclasses
import math
import re
import types
import typing
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

__all__ = ["ConfigProblem", "build_section", "coerce_value", "language_pairing_problems"]

_TRUE = {"true", "yes", "on", "1"}
_FALSE = {"false", "no", "off", "0"}


@dataclass(frozen=True)
class ConfigProblem:
    """One thing wrong in the config file, and what was done about it."""

    section: str
    key: str
    detail: str
    repaired: bool  # True = value salvaged; False = default used, or key dropped
    #: The value was kept as written, but what it asks for is refused at runtime
    #: (#515: a language the engine/model cannot transcribe). `repaired` is False:
    #: the setting the user believes is applied is not, which is a FAIL in doctor.
    refused: bool = False

    def __str__(self) -> str:
        if not self.section:
            # A problem with the file as a whole ("could not be read ...") belongs to no
            # section; printing the empty `[]` read as a section named nothing.
            return f"{self.key}: {self.detail}" if self.key else self.detail
        where = f"[{self.section}] {self.key}" if self.key else f"[{self.section}]"
        return f"{where}: {self.detail}"


def _unwrap_optional(tp):
    """Return (inner_type, allows_none) for ``X | None``; otherwise (tp, False)."""
    origin = typing.get_origin(tp)
    if origin is typing.Union or origin is types.UnionType:
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        allows_none = len(args) != len(typing.get_args(tp))
        if len(args) == 1:
            return args[0], allows_none
        return None, allows_none  # a genuine multi-type union: accept as-is
    return tp, False


def coerce_value(value, tp):
    """Coerce ``value`` to ``tp``. Returns ``(ok, coerced_or_None, note)``.

    ``note`` describes a repair that succeeded, so the caller can report a config that
    works but should still be corrected at the source.
    """
    inner, allows_none = _unwrap_optional(tp)
    if value is None:
        return (True, None, None) if allows_none else (False, None, "is empty")
    if inner is None:  # union we don't reason about — take it as given
        return True, value, None

    origin = typing.get_origin(inner)
    if origin in (list, set, tuple):
        if not isinstance(value, (list, tuple)):
            return False, None, f"should be a list, got {_name(value)}"
        (elem_tp,) = typing.get_args(inner) or (str,)
        out = []
        for item in value:
            ok, coerced, _ = coerce_value(item, elem_tp)
            if not ok:
                return False, None, f"contains a value that is not {_type_name(elem_tp)}"
            out.append(coerced)
        return True, origin(out), None
    if origin is dict:
        if not isinstance(value, dict):
            return False, None, f"should be a table, got {_name(value)}"
        return True, value, None

    # bool BEFORE int: bool is a subclass of int, and `enabled = 1` must not silently
    # become True-by-accident in a way that hides a real mistake in the file.
    if inner is bool:
        if isinstance(value, bool):
            return True, value, None
        if isinstance(value, str):
            low = value.strip().lower()
            if low in _TRUE:
                return True, True, f'should be a bare true, not the string "{value}"'
            if low in _FALSE:
                return True, False, f'should be a bare false, not the string "{value}"'
        return False, None, f"should be true or false, got {_name(value)}"
    if inner is int:
        if isinstance(value, bool):
            return False, None, "should be a number, got true/false"
        if isinstance(value, int):
            return True, value, None
        if isinstance(value, float) and value.is_integer():
            return True, int(value), "should be a whole number"
        if isinstance(value, str):
            try:
                number = int(value.strip())
            except ValueError:
                pass
            else:
                if -(2**63) <= number < 2**63:  # the range a bare TOML integer has
                    return True, number, f'should be a bare number, not "{value}"'
                return False, None, "is too large a number"
        return False, None, f"should be a whole number, got {_name(value)}"
    if inner is float:
        if isinstance(value, bool):
            return False, None, "should be a number, got true/false"
        note = None
        if isinstance(value, (int, float)):
            out = float(value)
        elif isinstance(value, str):
            try:
                out = float(value.strip())
                note = f'should be a bare number, not "{value}"'
            except ValueError:
                return False, None, f"should be a number, got {_name(value)}"
        else:
            return False, None, f"should be a number, got {_name(value)}"
        # `nan` and `inf` are floats, so a type check waves them through -- and this
        # module's whole promise is that a bad config yields a working daemon and a
        # ConfigProblem, never a silent oddity. The one that bites is
        # `[accessibility] vad_threshold`: the silence gate is `mean(|audio|) <
        # threshold`, so `inf` discards every burst and dictation types nothing at
        # all, while `nan` makes the comparison false forever and the gate stops
        # gating. Both used to load cleanly with `doctor` reporting no problem.
        if not math.isfinite(out):
            return False, None, f"must be an ordinary number, got {value}"
        return True, out, note
    if inner is str:
        if isinstance(value, str):
            return True, value, None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            # `tomlio` reads an integer outside 64 bits as `inf`, which is not its text.
            if not math.isfinite(value):
                return False, None, "should be text, not an infinite or oversized number"
            return True, str(value), f'should be quoted text, e.g. "{value}"'
        return False, None, f"should be text, got {_name(value)}"

    if dataclasses.is_dataclass(inner):
        return True, value, None  # handled by build_section's recursion
    return True, value, None


def _default_of(field):
    """The field's shipped default, or ``None`` if it only has a factory."""
    if field.default is not dataclasses.MISSING:
        return field.default
    return None


def negative_is_impossible(field) -> bool:
    """Does a negative value make this setting meaningless? Derived, not listed.

    Every numeric setting in YazSes is one of two things. Most are magnitudes -- a
    duration, a size, a count, an RMS threshold -- where a negative is not a wrong
    value but an impossible one. A few are genuinely signed: `[hallucination]
    logprob_threshold`, `[reask] threshold` and `[whispermode] tilt_min` are all
    log-probabilities or signed measures and ship negative defaults.

    Rather than hand-maintaining a list of which is which -- a list that would be
    correct on the day it was written and wrong after the next feature -- the shipped
    default decides: a setting whose own default is >= 0 is a magnitude. A new signed
    setting brings its own permission with it.

    This matters because `configcheck` validated *types* only, and `doctor` reports its
    result as **"Config validity: every setting has the expected type"**. A negative
    `vad_threshold` is type-correct and catastrophic: `is_silent` is
    ``mean(abs(audio)) < threshold``, which against a negative threshold is never true,
    so nothing is ever discarded as silence and every burst -- including the ones where
    nobody spoke -- reaches the model to hallucinate on. The user is told their config
    is valid.
    """
    default = _default_of(field)
    if isinstance(default, bool) or not isinstance(default, (int, float)):
        return False
    return default >= 0


def out_of_bounds(field, value) -> str | None:
    """Why ``value`` is outside the bounds the field declares, or None. Pure.

    Bounds live in the dataclass field's ``metadata`` -- ``min_exclusive``, ``min`` and ``max`` -- beside
    the default they constrain, not in a list here. ``negative_is_impossible`` cannot say "zero is
    impossible" because for most magnitudes zero is a real value; a field that needs the stricter
    rule says so itself, and a new such field cannot be forgotten by this module.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    meta = field.metadata
    low = meta.get("min_exclusive")
    if low is not None and not value > low:
        return f"must be greater than {low} (got {value})"
    floor = meta.get("min")
    if floor is not None and value < floor:
        return f"is too small (got {value}; the least it can be is {floor})"
    high = meta.get("max")
    if high is not None and value > high:
        return f"is too large (got {value}; the most it can be is {high})"
    return None


def _face_gestures() -> tuple[str, ...]:
    """The face-gesture switch's supported gestures, read from their definition.

    Read rather than restated, so this file cannot fall behind it -- and read on the
    first lookup of ``facegesture.gesture`` rather than at import. `configcheck` is
    imported by `yazses.config`, which every daemon start and most CLI commands load,
    and importing `yazses.facegesture` here made every one of them pay for a feature
    that is off by default (tests/test_base_weight_budget.py).
    """
    from yazses.facegesture.detector import gesture_names

    return gesture_names()


class _ClosedSets(Mapping[str, tuple[str, ...]]):
    """`_ENUMS`: a read-only mapping whose few feature-owned sets resolve on first use.

    A value in *table* is either the tuple itself or a zero-argument function that
    returns it. A function is called the first time its key is read and its result
    kept, so every lookup -- `[]`, `get`, `in`, iteration, `values()`, `items()` --
    sees the same tuples a plain dict built eagerly would have held. Only reading the
    *value* of a deferred key imports anything: `in`, `len` and iterating the keys do
    not, and a config that never sets `[facegesture] gesture` never reads it.
    """

    def __init__(
        self, table: dict[str, tuple[str, ...] | Callable[[], tuple[str, ...]]]
    ) -> None:
        self._table = table

    def __getitem__(self, key: str) -> tuple[str, ...]:
        value = self._table[key]
        if callable(value):
            # Pure and idempotent, so two threads racing here store equal tuples.
            value = self._table[key] = tuple(value())
        return value

    def __iter__(self) -> Iterator[str]:
        return iter(self._table)

    def __len__(self) -> int:
        return len(self._table)

    def __contains__(self, key: object) -> bool:
        return key in self._table

    def is_deferred(self, key: str) -> bool:
        """Whether *key*'s set has not been resolved yet. For the tests."""
        return callable(self._table.get(key))

#: Settings whose documented values are a closed set, keyed by ``section.key``.
#:
#: Type coercion accepts any string for a `str` field, so a typo was stored verbatim,
#: reported nothing, and `yazses doctor` said "Config validity: every setting is a usable
#: value". What happened next depended on the key and was invisible either way:
#:
#:   [injection] backend = "clipbaord"   -> no branch matches, the auto path runs, and
#:                                          the user believes they forced the clipboard
#:   [injection] target_guard = "of"     -> the daemon tests `!= "off"`, so the guard
#:                                          stays ON for someone switching it off
#:
#: The second is the one that decided this was worth fixing: a misspelled "off" leaves a
#: feature enabled, which is the opposite of what was asked and produces no error.
#:
#: Only closed sets belong here. `[stt] compute_type` is a property of the CPU,
#: `[stt] language` is open, and a model name is whatever is downloadable -- guessing at
#: those would reject valid configs, which is worse than accepting an invalid one.
#:
#: This list used to name eight further closed sets as deliberately absent, on the
#: grounds that each "already fails safe and says so". Three of the eight
#: (`[gaze] backend`, `[stt] engine`, `[voiceprint] backend`) have since been added to
#: the table and the note was never corrected; of the remaining five, only three ever
#: had the property asserted anywhere, and reading the other two found the claim false:
#:
#: * `[emg] mode` did the opposite of failing safe -- see its entry below. It is now
#:   enforced.
#: * `[gaze] zones` and `[polyglot] lid` are not fail-safe either; they are **inert**.
#:   Nothing in `src/` reads either one, so there is no consumer to fail safely. They
#:   belong with `commands.lsp_editor`, and `scripts/config_status.py` now reports them
#:   (an import path spelling the field name -- `from yazses.gaze.zones import ...` --
#:   had hidden both from its detector since it was written).
#:
#: What is left is genuinely fail-safe and genuinely excluded: `[cocktail] mode` and
#: `[meeting] vad_backend`. An unrecognised value there disables the gate or falls back
#: to the always-available implementation -- the opposite of `target_guard`, where a
#: misspelling turned a guard ON. `tests/test_config_enums_are_validated.py` pins that
#: behaviour, so if one of them starts falling back to something ENABLED, the exclusion
#: stops being justified and a test says so. The lesson for the next exclusion: "it
#: fails safe" is a claim about a consumer, and it is only worth what a test of that
#: consumer is worth -- three of these five were asserted by nothing at all.
#: Settings whose value must come from a closed set.
#:
#: `doctor` reports this table's verdict as **"Config validity: every setting is a usable
#: value"**, and for a long time the table held two entries while `config.py` documented
#: twenty-three more closed sets in trailing `# a | b | c` comments -- none of them
#: checked. A typo in one of those was accepted in silence, and what happened next was
#: decided by whichever consumer eventually read it. Measured, three different answers:
#:
#: * `recimport.render.render_transcript` **raises** `ValueError`, so a meeting's
#:   post-pass fails outright (the canonical `transcript.json` is written first and the
#:   recording is retained, so nothing is lost -- but the meeting cannot finalize until
#:   the config is corrected);
#: * `gaze/factory.py` and `voiceprint/factory.py` log one line and **disable the
#:   feature**, which is the insidious one: the message goes to a daemon log nobody
#:   reads, `yazses features` still shows the capability as ON, and it simply never runs;
#: * `stt/factory.py` falls back to the default and says so, naming the valid values --
#:   the behaviour the other two should have had.
#:
#: Entries are added only once the consumer has been read and the set confirmed against
#: it, because validating against a *wrong* list rejects a working config, which is worse
#: than the silence being fixed. `commands.lsp_editor` is the worked example of why:
#: nothing in `src/` consumes it, and its comment (`auto | neovim | vscode`) and the
#: architecture reference (`neovim` | `none`) disagree, so there is no set to enforce.
#: `tests/test_config_enums_are_complete.py` holds the remainder in view.
def _injection_backend_values() -> tuple[str, ...]:
    """Legal `[injection] backend` values, from the backend table itself.

    Imported lazily and defensively: `configcheck` is on the startup path and must
    never be the reason a daemon fails to load a config. If the registry cannot be
    imported, fall back to the historical set rather than validating against an
    empty one, which would reject every value the user has.
    """
    try:
        from yazses.inject.registry import config_values

        return config_values()
    except Exception:  # pragma: no cover - a broken import must not gate config
        return ("type", "ydotool", "clipboard", "wtype", "portal", "unicode")


_ENUMS: Mapping[str, tuple[str, ...]] = _ClosedSets({
    "commands.language": ("auto", "en", "zh"),
    # Held equal to `hotkeys/toggle.MODES` by tests/test_toggle_dictation.py (#869).
    "hotkey.mode": ("hold", "toggle"),
    # DERIVED from `inject/registry.BACKENDS`, not hand-written. The hand-written
    # version is what silently reverted a documented `backend = "ydotool"` to
    # `auto`: the value existed in the docs and in `get_injector`, and only this
    # list disagreed. Deriving it means a backend cannot exist and be
    # un-configurable, and the settings combo -- which reads `enum_values` -- gets
    # the same set for free.
    "injection.backend": ("auto", *_injection_backend_values()),
    "injection.portal_consent": ("ask", "allow", "deny"),
    "injection.target_guard": ("clipboard", "warn", "off"),
    # Held equal to `recimport.render.VALID_FORMATS` by the test -- that constant is the
    # authority, and this is the pair whose consumer raises.
    "recimport.output_format": ("txt", "md", "srt", "vtt", "json"),
    # Held equal to the themes the window offers by that module's own tests.
    "window.theme": ("violet-dark", "violet-light", "system"),
    "meeting.output_format": ("txt", "md", "srt", "vtt", "json"),
    # `none` is not a branch in either factory; it falls through to the same "unknown ->
    # disabled" path, which is what it means. Kept because both are documented values.
    "gaze.backend": ("mediapipe", "l2cs", "none"),
    "voiceprint.backend": ("ecapa", "resemblyzer"),
    # `""` is accepted by `build_engine` as "use the default" and must stay valid.
    "stt.engine": ("", "faster-whisper", "parakeet", "moonshine"),
    # The `target_guard = "of"` shape again, on the input path this time, and this one
    # was listed above as fail-safe until its consumer was read. `_build_activation_sources`
    # took command mode on an exact "command" and let every other value fall through to
    # the dictation callbacks -- so `mode = "commmand"` did not disable EMG, it switched
    # it to the *other* mode, and every squeeze typed a transcript into the focused
    # window instead of running a command. `cmdsafety` does not help: it guards the
    # command branch, which is the branch that was no longer being taken. Repaired to
    # the documented default here, and `core/daemon.py` warns if it ever sees another
    # value anyway.
    "emg.mode": ("command", "full_text"),
    # The same pair on the camera activation source. `gesture` is derived from
    # `facegesture.detector.GESTURES` rather than restated: a hand-written copy of a
    # set that already exists is the thing that drifts, and the value names a facial
    # movement the daemon has to be watching for the switch to work at all.
    "facegesture.mode": ("command", "full_text"),
    # Deferred (a function, resolved on first lookup) so that importing this module
    # does not import the face-gesture feature; see `_ClosedSets`.
    "facegesture.gesture": _face_gestures,
    # Five more, each read at its consumer first. They share one shape: the value is
    # compared against a single name and *everything else* takes the other branch, so a
    # typo is not rejected, it silently selects the alternative.
    #
    # `redaction/scrub.py::redact` masks only on an exact `"mask"`; any other value
    # returns the text untouched and reports what it found. So `mode = "msak"` loads
    # clean, `doctor` says every setting is usable, and the card number the user set
    # this key to hide is typed out in full. The most consequential of the five, and
    # the reason the batch was not deferred.
    "redaction.mode": ("mask", "hold"),
    # `denoise/frontend.py` returns the input for `""`/`none`, runs spectral on an
    # exact `"spectral"`, and falls through to **deepfilternet** for anything else --
    # a backend that cannot install here at all (it pins numpy<2.0, #69), so the
    # typo warns once into the daemon log and passes audio through unprocessed.
    "denoise.backend": ("spectral", "deepfilternet", "none"),
    # `meeting/vad.py::build_is_silent` selects Silero on an exact `"silero"` and
    # returns the calibrated gate otherwise -- silently, since falling back to
    # calibrated is also what a missing `silero` extra does.
    "meeting.vad_backend": ("calibrated", "silero"),
    # `tts/factory.py` builds Kokoro on an exact `"kokoro"` and returns
    # `NullTtsBackend` otherwise. Read-back then produces no sound. `melo` and
    # `kitten` are documented but unimplemented, and they take the same branch --
    # which is the point of enforcing: it separates "not written yet" from "misspelt".
    "tts.engine": ("kokoro", "melo", "kitten"),
    # `overlay/position.py::place_fixed` handles `top_center` and `corner` and returns
    # bottom_center for everything else, so a typo moves the overlay somewhere the
    # user did not ask for rather than reporting anything.
    "overlay.position": ("cursor", "bottom_center", "top_center", "corner"),
    # `postprocess/llm_cleanup.py` takes the OpenAI chat-completions path on an exact
    # `"openai"` and the Ollama path otherwise, so `llm_api = "opneai"` would POST an
    # Ollama body to a server that 404s it, and every burst would fall back to raw
    # text with only a debug line to say why. Nested section, so the key is dotted.
    "filters.disfluency.llm_api": ("ollama", "openai"),
})


#: Settings whose entries must be valid regular expressions. Type coercion accepts any
#: string, so `redact_patterns = ["[unclosed"]` was stored, reported nothing, and then
#: raised `re.PatternError` inside `CorpusStore.__init__` -- during daemon startup, which
#: `configcheck` exists to make impossible ("no config file can stop the daemon starting").
#:
#: Reported here, and `learning/capture.py` fails CLOSED on the same input: a redaction
#: pattern the user wrote to scrub secrets must never be silently skipped, so capture is
#: disabled rather than run unredacted.
_REGEX_LISTS: frozenset[str] = frozenset({"learning.redact_patterns"})


def invalid_regexes(section: str, key: str, value) -> list[str]:
    """The entries of ``value`` that are not valid regular expressions. Pure."""
    if f"{section}.{key}" not in _REGEX_LISTS or not isinstance(value, (list, tuple)):
        return []
    bad = []
    for item in value:
        try:
            re.compile(str(item))
        except re.error:
            bad.append(str(item))
    return bad


#: Settings whose value is a spoken stop phrase and must pass `handsfree.stopword.problem`.
#: A one-word phrase would pause the user's input whenever they dictated that word on its own,
#: and a guard that false-fires is a guard people turn off (ADR-021); an unusable phrase falls
#: back to the default, which for this key is OFF, so a bad value can never become a loose one.
_STOP_PHRASES: frozenset[str] = frozenset({"handsfree_safety.stop_phrase"})


def invalid_stop_phrase(section: str, key: str, value) -> str | None:
    """Why ``value`` is not a usable spoken stop phrase for ``section.key``, or None. Pure."""
    if f"{section}.{key}" not in _STOP_PHRASES:
        return None
    from yazses.handsfree.stopword import problem

    return problem(value)


def enum_values(section: str, key: str) -> tuple[str, ...] | None:
    """The closed set of values for ``section.key``, or None if it is not closed.

    Public so the settings window builds its choices from the same table the loader
    validates against -- two lists would disagree the first time one was extended.
    """
    return _ENUMS.get(f"{section}.{key}")


def build_section(cls, raw, section: str, problems: list[ConfigProblem]):
    """Build dataclass ``cls`` from ``raw``, repairing or dropping anything invalid.

    Never raises for bad input. Anything that cannot be honoured falls back to the field's
    default and is appended to ``problems``.
    """
    if not isinstance(raw, dict):
        problems.append(
            ConfigProblem(section, "", f"should be a table, got {_name(raw)}; ignored", False)
        )
        return cls()

    hints = typing.get_type_hints(cls)
    fields = {f.name: f for f in dataclasses.fields(cls)}
    kwargs = {}

    for key, value in raw.items():
        if key not in fields:
            problems.append(
                ConfigProblem(section, str(key), "is not a known setting; ignored", False)
            )
            continue
        tp = hints.get(key, str)
        inner, _ = _unwrap_optional(tp)
        # A sub-table that is not a table is reported and defaulted by the recursion too.
        if dataclasses.is_dataclass(inner):
            kwargs[key] = build_section(inner, value, f"{section}.{key}", problems)
            continue
        ok, coerced, note = coerce_value(value, tp)
        if (
            ok
            and not isinstance(coerced, bool)
            and isinstance(coerced, (int, float))
            and coerced < 0
            and negative_is_impossible(fields[key])
        ):
            ok, note = False, f"cannot be negative (got {coerced})"
        if ok and typing.get_origin(inner) is dict and typing.get_args(inner) == (str, str):
            coerced = _text_table(coerced, section, key, problems)
        if ok and (bound := out_of_bounds(fields[key], coerced)):
            ok, note = False, bound
        if ok and (bad := invalid_regexes(section, key, coerced)):
            problems.append(
                ConfigProblem(
                    section, key,
                    f"is not a valid regular expression: {', '.join(repr(b) for b in bad)}"
                    f"; capture stays off until it is fixed",
                    False,
                )
            )
        if ok and (why := invalid_stop_phrase(section, key, coerced)):
            ok, note = False, why
        allowed = enum_values(section, key)
        if ok and allowed and isinstance(coerced, str):
            if coerced.strip().lower() not in allowed:
                ok = False
                # `""` is a real member of some sets ("use the default"), but naming
                # it in the message renders as a stray leading comma. Say what the
                # empty value *means* instead of printing nothing.
                shown = [v for v in allowed if v] + (
                    ["or leave it empty"] if "" in allowed else []
                )
                note = f"is not one of {', '.join(shown)} (got {coerced!r})"
            else:
                # Consumers compare these exactly, so `mode = "Mask"` must become "mask".
                coerced = coerced.strip().lower()
        if ok:
            if note:
                problems.append(
                    ConfigProblem(section, key, f"{note}; used it anyway", True)
                )
            kwargs[key] = coerced
        else:
            problems.append(
                ConfigProblem(section, key, f"{note}; using the default instead", False)
            )

    try:
        return cls(**kwargs)
    except Exception as exc:  # a default_factory or __post_init__ objected
        problems.append(
            ConfigProblem(section, "", f"could not be applied ({exc}); using defaults", False)
        )
        return cls()


def _text_table(
    table: dict, section: str, key: str, problems: list[ConfigProblem]
) -> dict[str, str]:
    """The entries of a ``dict[str, str]`` setting that are text, reporting the others. Pure.

    Entry by entry, so one bad line does not cost the user the rest of the table. A number
    is taken as text, as for any other text setting.
    """
    out: dict[str, str] = {}
    for name, value in table.items():
        ok, text, note = coerce_value(value, str)
        if ok:
            out[name] = text
        problem = f"{name!r} {note}; {'used it anyway' if ok else 'ignored'}" if note else ""
        if problem:
            problems.append(ConfigProblem(section, key, problem, ok))
    return out


def _name(value) -> str:
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, str):
        return f'the text "{value}"'
    return f"a {type(value).__name__}"


def _type_name(tp) -> str:
    return getattr(tp, "__name__", str(tp))


def language_pairing_problems(config) -> list[ConfigProblem]:
    """Why ``[stt] language`` cannot be transcribed by the configured engine/model. Pure.

    A cross-field check, so it cannot live in :func:`build_section`: ``language`` and
    ``model`` are each valid alone, and only the pair is impossible. The verdict comes
    from `language/capability.py`, the same cited table `stt/factory.py` refuses on, so
    `doctor` and the config log name the line the daemon will refuse — before the
    user dictates Persian and gets English. Nothing is rewritten: silently swapping
    ``base.en`` for a 460 MB multilingual model is a download the user did not ask
    for. Only a *cited* incompatibility is reported; a custom checkpoint is not.

    ``[latency] light_model`` is checked too when the governor is on: it is built
    through the same factory, which refuses it, so under load the governor keeps the
    base model — correct, but the user should know the setting is inert.
    """
    try:
        from yazses.language.capability import check, resolve_engine
    except Exception:  # pragma: no cover - a check must never stop the daemon starting
        return []
    stt = getattr(config, "stt", None)
    if stt is None:
        return []
    language = getattr(stt, "language", "en")
    out: list[ConfigProblem] = []
    support = check(getattr(stt, "engine", ""), getattr(stt, "model", ""), language)
    if support.verdict == "unsupported":
        key = "model" if resolve_engine(getattr(stt, "engine", "")) == "faster-whisper" else "engine"
        out.append(ConfigProblem(
            "stt", key,
            f"{support.reason} Dictation is refused until this is fixed; "
            "`yazses language status` shows the pairing",
            repaired=False, refused=True,
        ))
        return out  # the light model cannot matter while the base pairing is refused
    latency = getattr(config, "latency", None)
    if latency is not None and getattr(latency, "enabled", False):
        light = getattr(latency, "light_model", "") or ""
        light_support = check(getattr(stt, "engine", ""), light, language)
        if light and light_support.verdict == "unsupported":
            out.append(ConfigProblem(
                "latency", "light_model",
                f"{light_support.reason} The latency governor will keep using "
                "[stt] model under load instead of switching to it",
                repaired=False, refused=True,
            ))
    return out
