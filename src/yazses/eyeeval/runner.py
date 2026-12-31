"""Run one eye-control evaluation task locally and write a privacy-safe result.

`schema.py` says what a finished result looks like; `tasks.py` says what the tester was
asked to do. This module is the part in the middle -- it turns a task, a set of trial
outcomes and a `Provenance` into a document that has been validated *before* anything
touches the disk, and into a summary a human can read before deciding to share the file.

Nothing here opens a camera, reads a config file, or transmits anything. The host facts
live in `yazses.eyeeval.provenance`; the caller passes them in. That split is what lets
every rule below be tested with a fake task and a fake machine, which is how the privacy
sweep gets a test that can actually fail.

## Four properties this file exists to hold

**Validation happens before the write, not after it.** `write_result` runs the schema
validator *and* the identifier sweep, and raises without creating the file if either
finds anything. A validator that runs after a save is a report on a leak that already
happened; one that never runs is a promise. `design/eye-control/EVALUATION.md` E3 step 10
is "save privacy-safe result JSON", and the adjective is the whole step.

**Only aggregates reach the document.** A per-trial record supplied by a tester is read,
counted and dropped; no record, and no field of one, is ever copied into the result. So
even a hand-edited outcomes file carrying something it should not cannot put it in the
artifact. The record-key allowlist (`check_records`) refuses an unknown field as well,
which catches the typo that would otherwise become a silent zero, and the few string
fields a record has are closed to the task's own vocabulary (`tasks.record_text_vocabulary`),
so an outcomes file has no free-text field to carry a window title or a spoken sentence.

**A count that was not measured is never zero.** Every metric this module can emit is
either a real count or `{"value": null, "reason": ...}`. A blocked run therefore has no
numbers at all rather than a page of zeros, and a synthetic run reports its timings as
`not_measured` because a run with no camera measured no time. `METRICS.md` "Missing data"
is the rule; this is where it is applied.

**A verdict is about the protocol, not about the person.** `PASS` means every scored
trial the task asks for was recorded and none was invalid. It says nothing about whether
gaze routing was accurate, and it deliberately contains no threshold on any rate: a
threshold would be a promotion gate, and `design/eye-control/EVALUATION.md` sets those
from cross-person evidence, not from one QA run. `EVALUATION.md` "Failure reporting" also
says the tester selects the verdict, so a tester-stated verdict overrides the computed
one and both are recorded.

## Study mode is a fact about the collection, not a label

`study_mode` is supplied by the caller and never inferred. `ADR-v2-150` Rule 2: research
mode needs a named protocol identifier, and the schema refuses a `research` document
without one. The CLI additionally refuses to call a synthetic run `community_qa` or a
human-operated one `ci` -- a class is not a thing a run can talk itself into.
"""

from __future__ import annotations

import json
import re
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from yazses.eyeeval.provenance import LocalIdentifiers, Provenance, as_sections, fingerprint
from yazses.eyeeval.schema import (
    DATA_CLASS_FOR_MODE,
    MISSING_REASONS,
    SCHEMA_VERSION,
    validate_result,
)
from yazses.eyeeval.tasks import (
    FACE_SWITCH_TASK,
    GAZE_TASK,
    HEAD_POINTER_TASK,
    TASK_FEATURES,
    TASK_IDS,
    TASK_OUTCOMES,
    TASK_RECORDS,
    record_text_vocabulary,
)

#: Stamped into `software.generator` so a reader knows which tool wrote the file. Bumped
#: when the *shape* of what this writes changes, independently of `SCHEMA_VERSION`: two
#: runners can implement the same envelope and still disagree about what they put in it.
GENERATOR = "yazses.eyeeval.runner/1.0"

#: `design/eye-control/EVALUATION.md` "Failure reporting". A closed set, in the order a
#: reader should read them: best, degraded, failed, never ran.
VERDICTS = ("PASS", "PARTIAL", "FAIL", "BLOCKED")

#: Outcomes that mean the trial produced no usable observation -- the tracker dropped out
#: or the tester gave up -- as distinct from a trial that produced a *bad* result. The
#: distinction is the one `METRICS.md` insists on for gaze ("fallback is safer than
#: wrong-target and must not be collapsed into one error"), applied to completeness: a
#: wrong target is data, a lost tracker is not.
UNUSABLE_OUTCOMES: dict[str, tuple[str, ...]] = {
    GAZE_TASK: ("invalid_tracking",),
    HEAD_POINTER_TASK: ("tracking_lost", "abandoned"),
    FACE_SWITCH_TASK: (),
}

#: The nominal-success outcome each task's synthetic dry run records. A dry run proves the
#: pipeline -- task -> records -> metrics -> schema -> privacy sweep -> file -- with no
#: camera; it is not a simulation of a person, and it invents no failures, because a
#: fabricated error rate in an artifact labelled with a study mode is exactly the kind of
#: number that gets quoted later.
_SYNTHETIC_OUTCOME: dict[str, str] = {
    GAZE_TASK: "correct",
    HEAD_POINTER_TASK: "hit",
    FACE_SWITCH_TASK: "detected",
}

#: Where a leak would show up as a *value* rather than as a field name. The schema already
#: refuses a key called `hostname`; these catch the same data arriving inside a string on
#: a machine whose identifiers `local_identifiers()` failed to enumerate.
_LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a POSIX home directory", re.compile(r"/home/[A-Za-z0-9_.-]+")),
    ("a macOS home directory", re.compile(r"/Users/[A-Za-z0-9_.-]+")),
    ("a Windows profile directory", re.compile(r"[A-Za-z]:\\+Users\\+[A-Za-z0-9_.-]+")),
    ("an email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}")),
)

#: Shorter than this and a "match" is noise: a two-letter login name occurs inside
#: ordinary words, and a guard that fires on a CPU model teaches people to ignore it
#: (ADR-021). The structural guarantee -- no field exists that could hold an identifier --
#: is the primary defence; this sweep is the second one.
_MIN_IDENTIFIER_LEN = 3

#: Words this package writes into its own documents. A login or hostname found strictly
#: *inside* one of them (`mac` in `machine`) is the tool's word, not a leak. Anywhere else it
#: matches as a substring. A word missing here refuses the write, which is the safe way round.
_TOOL_WORDS = frozenset(
    """
    Apple BLOCKED Debian FAIL Fedora Generation Graphics INCONCLUSIVE Integrated Intel Linux
    Only PARTIAL PASS PySide PySide6 Python Routing Ryzen Ubuntu Windows abandoned absent
    accidental accidental_click_count_total accuracy accurately activation
    activation_latency_ms_p50 activations active active_hold_fraction active_release_fraction
    age_s aggregates aggregates_only anywhere applied arch asks assessed asset asset_version
    attempts backend backlit baseline behaviour below below_threshold_fraction block block_s
    blocked blocked_reason blocks bright build calibration calibration_age_s_p50
    calibration_points camera camera_class camera_index camera_label candidate cannot capture
    capture_mode checks class click code commit committed community community_qa completeness
    completeness_verdict completion completion_rate computed confidence confidence_floor
    confidence_min confidence_samples config config_hash confirm confirm_destructive contacts
    contains contains_personal_identifiers contrib correct correct_target correct_target_rate
    corrections count counted cpu_model cpus cues data data_class deadzone definition deixis
    delta denied dependencies describes destructive detail detected detection detection_rate
    deterministically dictation display display_count displays distance distribution does
    does_not_prove drift drift_blocks duration duration_s during dwell dwell_enabled
    dwell_hold_frames dwell_ms dwell_radius_px enabled enough environment error error_deg_mean
    error_px_max error_px_mean error_px_p50 error_px_p90 error_px_rmse eval every exclusion
    expected explicit external eye_eval_ci eyeeval face face_switch face_switch_blocks
    facegesture fallback fallback_no_route fallback_rate false false_activation
    false_activation_count_total false_activations_per_hour feature field figures fingerprint
    fixtures floor fraction frames freshness freshness_ms from full full_text gain gaze
    gaze_field gaze_field_measurement gaze_routed gaze_routing_4_pane generated generator
    gesture git_commit glasses gnome grid grid3x3 hash head head_pointer
    head_pointer_generated_targets headless headpointer height height_px histogram hits hold
    hold_threshold host_id hour human identifiers idle idle_timeout_s implicit
    implicit_candidate_delta_px imports index indicative installs integrated invalid
    invalid_tracking invalidation jaw_open kernel kind label latency least levels lighting links
    links_version live logical logical_cpus loss lost macOS machine macos match max_hold_s
    max_speed_overall max_speed_x max_speed_y mean means measured measurement media mediapipe
    metrics min_confidence min_hold_frames min_release_frames minimum miss miss_count_total
    missed mode model movement movement_time_ms_p50 name natural needed none normal not_measured
    not_stated not_supported numpy only open opencv optional optional_dependencies os_name
    os_session os_version other overall package packages pane participant participant_id
    participant_stopped perception perception_backend performed permission permission_denied
    personal pilot platform platform_system point pointer points privacy protocol protocol_id
    prove proves provisional python python_version radius ram_gb rate raw_media_retained real
    reason received recenter recenter_count_total record record_kind record_version recorded
    records records_source refractory refractory_frames refuse refuse_destructive_fallback
    release release_threshold release_when_idle replay report reported reports research result
    result_schema_version results retained rmse route route_dictation routed routing
    routing_attempts rows runner running sample samples scale schema schema_version scored
    scored_duration_s scored_trials_expected scored_trials_recorded screen seed serialise
    session session_id session_type settings sha256 software source speed stale start start_s
    stated statements status still stopped study study_mode sufficiency summary supported sweep
    switch synthetic synthetic_replay system target targets task task_seed task_version
    technical technical_invalidation text there this threshold time timeout timestamp topology
    topology_fingerprint topology_validity total trace tracking tracking_loss_ms_total
    tracking_lost tracking_unavailable treat trial trial_time_ms_p50 trials type unavailable
    unknown unverified usability use_active_levels use_baseline valid validate validation
    validation_points validity value verdict verdict_definition verdict_source version viewing
    viewing_distance_cm virtual wanted wayland wayland_gnome wayland_kde wayland_other webcam
    when width width_px windows with wrong wrong_target wrong_target_corrections
    wrong_target_rate x86_64 x_gain y_gain yazses yazses_version zone zone_grid zone_hit_rate
    zone_hits zone_points zones
    """.split()
)


def _in_tool_word(text: str, start: int, end: int) -> bool:
    """Is `text[start:end]` only part of one of `_TOOL_WORDS`?

    Both the identifier (`ram_gb`) and the run of letters (`machine` in `a_machine`) are
    tried. The whole word must be longer than the match: a login that *is* the word matches.
    """
    return any(
        m.start() <= start and end <= m.end() and m.end() - m.start() > end - start and m.group() in _TOOL_WORDS
        for pattern in (r"\w+", r"[^\W\d_]+")
        for m in re.finditer(pattern, text)
    )


def _is_tool_digest(path: str, text: str) -> bool:
    """A hash this tool computed: hex letters spell short names (`ada`, `bee`) by chance."""
    if re.fullmatch(r"sha256:[0-9a-f]{16}", text):
        return True
    return path == "software.git_commit" and re.fullmatch(r"[0-9a-f]{12}", text) is not None


class EyeEvalRunError(RuntimeError):
    """A run could not produce a result, or produced one that must not be written."""


def _missing(reason: str) -> dict[str, Any]:
    """The explicit missing-data marker. Never `0`, never a bare `null`."""
    return {"value": None, "reason": reason}


def _tidy(value: float) -> float | int:
    """A whole number as an `int`. JSON has one number type; a human reading the file does
    not, and `false_activation_count_total: 0.0` reads as a measurement that was rounded."""
    return int(value) if float(value).is_integer() else value


def _median(values: list[float]) -> float | int | None:
    return _tidy(round(float(statistics.median(values)), 1)) if values else None


def _numbers(records: list[dict[str, Any]], key: str) -> list[float]:
    out: list[float] = []
    for record in records:
        value = record.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            out.append(float(value))
    return out


def _median_metric(records: list[dict[str, Any]], key: str) -> Any:
    got = _median(_numbers(records, key))
    return _missing("not_measured") if got is None else got


def _sum_metric(records: list[dict[str, Any]], key: str) -> Any:
    """The total of *key* across records, or a missing marker when no record carries it.

    The marker is the point. Summing an absent field gives `0`, and `0 accidental clicks`
    and `nobody counted accidental clicks` are the two readings a safety number must never
    collapse (`METRICS.md` "Missing data").
    """
    values = _numbers(records, key)
    return _missing("not_measured") if not values else _tidy(round(sum(values), 3))


def _rate(numerator: int, denominator: int) -> Any:
    return _missing("not_measured") if denominator <= 0 else round(numerator / denominator, 4)


def _scored(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Records that carry an outcome. A face-switch block summary carries none."""
    return [r for r in records if isinstance(r, dict) and "outcome" in r]


def _outcome_counts(task_id: str, records: list[dict[str, Any]]) -> dict[str, int]:
    scored = _scored(records)
    return {name: sum(1 for r in scored if r.get("outcome") == name) for name in TASK_OUTCOMES[task_id]}


def _is_whole(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def trial_slots(task: dict[str, Any]) -> dict[tuple[Any, ...], tuple[int, frozenset[int]]]:
    """Every scored trial the task asks for: slot key -> (how many records may fill it, target ids).

    Derived from the task document, never hand-listed, so a task whose trial count changes
    changes its slots with it. A gaze trial is `(trial_index,)`. A head-pointer trial is also
    `(trial_index,)`, but the record carries no block id, so one slot is shared by every
    scored block (capacity = the number of scored blocks) and every block visits the same ring
    position at the same index. A face-switch trial is `(block_id, cue_index)`: only a cued
    block has any, and a `false_activation` record is deliberately not a slot -- there is no
    cue for it to answer.
    """
    task_id = str(task.get("task_id"))
    slots: dict[tuple[Any, ...], tuple[int, frozenset[int]]] = {}
    for block in task.get("blocks", []):
        if not isinstance(block, dict) or block.get("kind") != "scored":
            continue
        if task_id == FACE_SWITCH_TASK:
            for index in range(len(block.get("cue_times_ms", []))):
                slots[(block.get("block_id"), index)] = (1, frozenset())
            continue
        for trial in block.get("trials", []):
            key = (trial.get("trial_index"),)
            target = trial.get("intended_target_id", trial.get("target_id"))
            capacity, targets = slots.get(key, (0, frozenset()))
            slots[key] = (capacity + 1, targets | ({target} if _is_whole(target) else set()))
    return slots


def _record_slot(task_id: str, record: dict[str, Any]) -> tuple[Any, ...] | None:
    """The slot a record claims to fill, or None when it names none."""
    if task_id == FACE_SWITCH_TASK:
        if _is_whole(record.get("cue_index")) and isinstance(record.get("block_id"), str):
            return (record["block_id"], record["cue_index"])
        return None
    return (record["trial_index"],) if _is_whole(record.get("trial_index")) else None


def _claims_a_slot(task_id: str, record: dict[str, Any]) -> bool:
    """False for an outcome that answers no scheduled trial (a face-switch false activation)."""
    return not (task_id == FACE_SWITCH_TASK and record.get("outcome") == "false_activation")


def _identity_problems(task: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    """Records that do not map one-to-one onto the trials the task scheduled.

    Counting records is not counting trials. Forty copies of one gaze trial is forty records
    and one trial, and a run that "recorded" thirty cues for a block that does not exist has
    thirty records and no trial at all; both used to read as a complete run. The slots come
    from the task itself (`trial_slots`), so this cannot drift from the fixture it checks.
    """
    task_id = str(task.get("task_id"))
    slots = trial_slots(task)
    used: Counter[tuple[Any, ...]] = Counter()
    problems: list[str] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict) or "outcome" not in record or not _claims_a_slot(task_id, record):
            continue
        key = _record_slot(task_id, record)
        where = f"records.{index}"
        if key is None:
            need = "block_id and cue_index" if task_id == FACE_SWITCH_TASK else "trial_index"
            problems.append(
                f"{where}: an outcome with no {need} cannot be matched to a trial of this task, "
                f"so it cannot count towards a complete run."
            )
            continue
        if key not in slots:
            problems.append(f"{where}: {key} is not a scored trial of this task.")
            continue
        used[key] += 1
        if used[key] > slots[key][0]:
            problems.append(
                f"{where}: {key} is recorded {used[key]} times but the task schedules it "
                f"{slots[key][0]}. A repeated trial is not another trial."
            )
        target = record.get("intended_target_id", record.get("target_id"))
        if _is_whole(target) and slots[key][1] and target not in slots[key][1]:
            problems.append(
                f"{where}: target {target} does not match the task, which asks for "
                f"{sorted(slots[key][1])} at {key}."
            )
    return problems


#: A hand-edited outcomes file can be wrong in forty places at once; the first few say what
#: kind of wrong, and the rest is noise that buries the line that matters.
MAX_IDENTITY_PROBLEMS = 10


def identity_problems(task: dict[str, Any], records: list[dict[str, Any]]) -> list[str]:
    """`_identity_problems`, capped so one repeated mistake reads as one mistake."""
    found = _identity_problems(task, records)
    if len(found) <= MAX_IDENTITY_PROBLEMS:
        return found
    return found[:MAX_IDENTITY_PROBLEMS] + [
        f"... and {len(found) - MAX_IDENTITY_PROBLEMS} more records that do not match the task."
    ]


def _is_complete(task: dict[str, Any], records: list[dict[str, Any]]) -> bool:
    """Every scheduled trial recorded, and nothing recorded that is not one."""
    if _identity_problems(task, records):
        return False
    task_id = str(task.get("task_id"))
    have = Counter(
        _record_slot(task_id, r)
        for r in records
        if isinstance(r, dict) and "outcome" in r and _claims_a_slot(task_id, r)
    )
    return all(have[key] == capacity for key, (capacity, _targets) in trial_slots(task).items())


def expected_scored_trials(task: dict[str, Any]) -> int:
    """How many scored trials the task asks for, straight out of the fixture."""
    value = task.get("scored_trials")
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def scored_duration_s(task: dict[str, Any]) -> float | None:
    """Total scored wall-clock the task defines, for a per-hour rate. None when it defines none."""
    total = 0.0
    found = False
    for block in task.get("blocks", []):
        if isinstance(block, dict) and block.get("kind") == "scored":
            duration = block.get("duration_s")
            if isinstance(duration, (int, float)) and not isinstance(duration, bool):
                total += float(duration)
                found = True
    return total if found else None


# --- trial records ------------------------------------------------------------------


def synthetic_records(task: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministic no-camera trial records for *task*: every scored trial succeeds.

    The outcome is the only thing filled in. No timing is invented, so every timing metric
    comes out as an explicit `not_measured` marker -- which means the dry run exercises the
    missing-data path as well as the counting path, and a reader of the file can see at a
    glance that nothing was timed.
    """
    task_id = str(task.get("task_id"))
    outcome = _SYNTHETIC_OUTCOME[task_id]
    records: list[dict[str, Any]] = []
    for block in task.get("blocks", []):
        if not isinstance(block, dict) or block.get("kind") != "scored":
            continue
        if task_id == FACE_SWITCH_TASK:
            for cue_index in range(len(block.get("cue_times_ms", []))):
                records.append(
                    {
                        "block_id": block["block_id"],
                        "block_type": block["block_type"],
                        "cue_index": cue_index,
                        "outcome": outcome,
                    }
                )
            records.append(
                {
                    "block_id": block["block_id"],
                    "block_type": block["block_type"],
                    "false_activation_count": 0,
                }
            )
            continue
        for trial in block.get("trials", []):
            record: dict[str, Any] = {"trial_index": trial["trial_index"], "outcome": outcome}
            for key in ("intended_target_id", "target_id"):
                if key in trial:
                    record[key] = trial[key]
            records.append(record)
    return records


def check_records(task: dict[str, Any], records: Any) -> list[str]:
    """Every problem with a supplied outcomes file, most structural first.

    The key allowlist is `tasks.TASK_RECORDS`, which is deliberately narrow: there is no
    field in it that could hold desktop text, a frame or who the tester is. Refusing an
    unknown key is therefore a privacy rule as well as a typo check -- and the typo check
    matters on its own, because `miss_cnt` would otherwise be dropped silently and turn an
    unmeasured count into a zero.
    """
    task_id = str(task.get("task_id"))
    if task_id not in TASK_IDS:
        return [f"<task>: unknown task_id {task_id!r}; expected one of {TASK_IDS}."]
    if not isinstance(records, list):
        return [f"<records>: expected a JSON list of trial records, got {type(records).__name__}."]
    allowed = set(TASK_RECORDS[task_id])
    outcomes = TASK_OUTCOMES[task_id]
    vocabulary = record_text_vocabulary(task)
    block_types = {
        b.get("block_id"): b.get("block_type")
        for b in task.get("blocks", [])
        if isinstance(b, dict) and "block_type" in b
    }
    problems: list[str] = []
    for index, record in enumerate(records):
        if not isinstance(record, dict):
            problems.append(f"records.{index}: expected an object, got {type(record).__name__}.")
            continue
        for key in record:
            if key not in allowed:
                problems.append(
                    f"records.{index}.{key}: not a field this task records. Allowed: "
                    f"{sorted(allowed)}. An unknown field is refused rather than ignored, "
                    f"so a misspelled count cannot become a silent zero."
                )
        if "outcome" in record and record["outcome"] not in outcomes:
            problems.append(
                f"records.{index}.outcome: {record['outcome']!r} is not one of {outcomes}."
            )
        for key in ("block_id", "block_type"):
            if key not in record or key not in allowed:
                continue
            value = record[key]
            if not isinstance(value, str) or value not in vocabulary.get(key, ()):
                # The value is described, never echoed: a free-text field is exactly where
                # a pasted window title or sentence would sit, and a problem list is
                # printed to a terminal and pasted into issues.
                shape = f"{len(value)} characters" if isinstance(value, str) else type(value).__name__
                problems.append(
                    f"records.{index}.{key}: not a value this task defines ({shape}, not "
                    f"shown). Allowed: {list(vocabulary.get(key, ()))}. A text field in a "
                    f"record holds an identifier from the task and nothing typed by a person."
                )
        block_id, block_type = record.get("block_id"), record.get("block_type")
        if (
            isinstance(block_id, str)
            and block_id in block_types
            and block_type in vocabulary.get("block_type", ())
            and block_types[block_id] != block_type
        ):
            problems.append(
                f"records.{index}: block {block_id!r} is a {block_types[block_id]!r} block, "
                f"not {block_type!r}. A false activation is attributed by block type."
            )
        for key, value in record.items():
            # Only the keys the allowlist accepted: an unknown key has already been
            # reported, and saying it is also not a number is a second line about one
            # mistake. A problem list is read to be acted on, not counted.
            if key not in allowed or key in ("block_id", "block_type", "outcome"):
                continue
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                problems.append(f"records.{index}.{key}: expected a number, got {value!r}.")
    return problems + identity_problems(task, records)


# --- metrics ------------------------------------------------------------------------


def tally(task: dict[str, Any], records: list[dict[str, Any]], *, blocked_reason: str | None = None) -> dict[str, Any]:
    """The `metrics` block for one run: real counts, or an explicit marker for each.

    `blocked_reason` produces the same key set with every value a missing marker, derived
    from an empty tally rather than from a second hand-written list -- a hand-written set
    beside a generated one drifts, and the drift is invisible until a metric quietly stops
    being reported.
    """
    task_id = str(task.get("task_id"))
    if blocked_reason is not None:
        return {key: _missing(blocked_reason) for key in tally(task, [])}

    scored = _scored(records)
    counts = _outcome_counts(task_id, records)
    metrics: dict[str, Any] = {}
    if task_id == GAZE_TASK:
        metrics["trials"] = len(scored)
        metrics.update(
            {
                "correct_target": counts["correct"],
                "wrong_target": counts["wrong_target"],
                "fallback_no_route": counts["fallback_no_route"],
                "invalid_tracking": counts["invalid_tracking"],
                "correct_target_rate": _rate(counts["correct"], len(scored)),
                "trial_time_ms_p50": _median_metric(records, "trial_time_ms"),
                "calibration_age_s_p50": _median_metric(records, "calibration_age_s"),
            }
        )
    elif task_id == HEAD_POINTER_TASK:
        durations = [
            r["movement_end_ms"] - r["movement_start_ms"]
            for r in records
            if isinstance(r.get("movement_end_ms"), (int, float))
            and isinstance(r.get("movement_start_ms"), (int, float))
        ]
        metrics["trials"] = len(scored)
        metrics.update(
            {
                "hit": counts["hit"],
                "miss": counts["miss"],
                "abandoned": counts["abandoned"],
                "tracking_lost": counts["tracking_lost"],
                "completion_rate": _rate(counts["hit"], len(scored)),
                "movement_time_ms_p50": (
                    _missing("not_measured") if not durations else _median([float(d) for d in durations])
                ),
                "miss_count_total": _sum_metric(records, "miss_count"),
                "recenter_count_total": _sum_metric(records, "recenter_count"),
                "tracking_loss_ms_total": _sum_metric(records, "tracking_loss_ms"),
                "accidental_click_count_total": _sum_metric(records, "accidental_click_count"),
            }
        )
    elif task_id == FACE_SWITCH_TASK:
        duration = scored_duration_s(task)
        false_total = _sum_metric(records, "false_activation_count")
        per_hour: Any = _missing("not_measured")
        if isinstance(false_total, (int, float)) and duration:
            per_hour = _tidy(round(float(false_total) / (duration / 3600.0), 3))
        metrics["cues"] = len(scored)
        metrics.update(
            {
                "detected": counts["detected"],
                "missed": counts["missed"],
                "false_activation": counts["false_activation"],
                "detection_rate": _rate(counts["detected"], len(scored)),
                "activation_latency_ms_p50": _median_metric(records, "activation_latency_ms"),
                "false_activation_count_total": false_total,
                "scored_duration_s": _tidy(duration) if duration is not None else _missing("not_measured"),
                "false_activations_per_hour": per_hour,
            }
        )
    else:  # pragma: no cover - `check_records` refuses an unknown task first
        raise EyeEvalRunError(f"unknown task_id {task_id!r}; expected one of {TASK_IDS}")
    return metrics


def completeness_verdict(
    task: dict[str, Any],
    records: list[dict[str, Any]],
    *,
    blocked_reason: str | None = None,
) -> str:
    """`PASS`/`PARTIAL`/`FAIL`/`BLOCKED` from how much of the protocol actually ran.

    Deliberately threshold-free. Nothing here reads a rate, so this cannot become an
    accidental promotion gate: `design/eye-control/EVALUATION.md` sets those from
    cross-person evidence, and one QA run is not that.
    """
    if blocked_reason is not None:
        return "BLOCKED"
    task_id = str(task.get("task_id"))
    scored = _scored(records)
    if not scored:
        return "FAIL"
    unusable = sum(1 for r in scored if r.get("outcome") in UNUSABLE_OUTCOMES[task_id])
    if unusable == len(scored):
        return "FAIL"
    if unusable or not _is_complete(task, records):
        return "PARTIAL"
    return "PASS"


# --- the document -------------------------------------------------------------------


def safe_settings(raw: dict[str, Any] | None) -> dict[str, Any]:
    """The subset of a feature's settings that is safe to publish, by *value shape*.

    `METRICS.md` asks for "a config hash plus a whitelist of relevant non-sensitive
    feature settings" and says not to dump the whole config. Filtering by shape rather
    than by a list of key names is what keeps this honest as the config grows: a number or
    a flag cannot carry a path, a name or a sentence, and a string is kept only when it
    looks like an enum member. That is what drops `model_path`, which on a real install is
    an absolute path under the user's home directory -- the one setting in these sections
    that would leak, admitted by the rule rather than remembered by a maintainer.
    """
    out: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if isinstance(value, bool) or isinstance(value, (int, float)):
            out[str(key)] = value
        elif isinstance(value, str) and re.fullmatch(r"[a-z0-9_]{1,32}", value):
            out[str(key)] = value
    return out


def build_result(
    *,
    task: dict[str, Any],
    records: list[dict[str, Any]],
    provenance: Provenance,
    study_mode: str,
    timestamp: str,
    camera_class: str,
    capture_mode: str,
    records_source: str,
    perception_backend: str = "none",
    settings: dict[str, Any] | None = None,
    protocol_id: str | None = None,
    blocked_reason: str | None = None,
    verdict: str | None = None,
) -> dict[str, Any]:
    """Assemble one result document. Pure: no clock, no host, no disk, no validation.

    `timestamp` is passed in rather than read here so a golden test has a fixed document
    to compare against; `verdict` overrides the computed one, because `EVALUATION.md` says
    the tester selects it and a tester who watched the run knows something the counts do
    not.
    """
    task_id = str(task.get("task_id"))
    computed = completeness_verdict(task, records, blocked_reason=blocked_reason)
    stated = verdict or computed
    settings_safe = safe_settings(settings)
    sections = as_sections(provenance)
    return {
        "schema_version": SCHEMA_VERSION,
        "study_mode": study_mode,
        "timestamp": timestamp,
        "software": {
            **sections["software"],
            "perception_backend": {"name": perception_backend, "asset_version": None},
            "generator": GENERATOR,
        },
        "machine": sections["machine"],
        "os_session": sections["os_session"],
        "display": sections["display"],
        "camera": {"camera_class": camera_class, "capture_mode": capture_mode},
        "feature": {"name": TASK_FEATURES.get(task_id, task_id)},
        "config": {"config_hash": fingerprint(settings_safe), "settings": settings_safe},
        "protocol": {
            "task": task_id,
            "task_version": task.get("task_version"),
            "task_seed": task.get("seed"),
            "protocol_id": protocol_id,
        },
        "run": {
            "verdict": stated,
            "completeness_verdict": computed,
            "verdict_source": "tester" if verdict else "computed",
            "verdict_definition": (
                "PASS means every scored trial the task asks for was recorded and none was "
                "invalid. It describes the protocol running to completion, not how "
                "accurately the feature performed; no rate threshold is applied anywhere."
            ),
            "records_source": records_source,
            "scored_trials_expected": expected_scored_trials(task),
            "scored_trials_recorded": len(_scored(records)),
            "blocked_reason": blocked_reason,
        },
        "metrics": tally(task, records, blocked_reason=blocked_reason),
        "privacy": {
            "data_class": DATA_CLASS_FOR_MODE.get(study_mode),
            "raw_media_retained": False,
            "contains_personal_identifiers": False,
            "aggregates_only": True,
        },
    }


# --- the privacy sweep --------------------------------------------------------------


def _walk_strings(node: Any, path: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            out.append((f"{path}{key}", str(key)))
            out += _walk_strings(value, f"{path}{key}.")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            out += _walk_strings(value, f"{path}{index}.")
    elif isinstance(node, str):
        out.append((path.rstrip("."), node))
    return out


def privacy_problems(doc: Any, identifiers: LocalIdentifiers | None = None) -> list[str]:
    """Every place a machine or person identifier reached the document, with its path.

    Two layers. The generic patterns catch a home directory or an email address wherever
    it appears, on any machine. The `identifiers` layer catches this particular host's
    name and login, which no pattern could know.

    The identifier comparison is **case-sensitive**, on purpose. A default cloud or
    container image gives the login name and the distribution the same word -- `ubuntu`,
    `fedora`, `debian` -- and `os_name` legitimately contains the capitalised form. A
    case-insensitive compare would therefore fire on every result produced on such a host,
    and a guard that fires on a correct document is one people learn to pass `--force` to
    (ADR-021). The lowercase form of the same name almost always arrives inside a path,
    which the `/home/<name>` pattern catches regardless of case handling.

    A login or hostname is matched as a substring, so `evelyn_laptop` and `evelynpc` are
    both found. The exceptions are this tool's own words and digests (`_TOOL_WORDS`): without
    them a login `mac` or `tim` is found inside `machine` or `timestamp` and every result on
    that account is refused. The home directory has no exception.

    Key names are swept too -- a key *named* after the login would leak just as well as a
    value -- but the `FORBIDDEN_FIELD_TOKENS` rule is not repeated here:
    `schema.forbidden_field_problems` already owns it, and reporting one finding under two
    spellings makes a problem list harder to act on rather than more complete.
    """
    problems: list[str] = []
    ids = identifiers or LocalIdentifiers()
    needles: list[tuple[str, str, bool]] = []  # value, label, tool words excepted
    if len(ids.hostname) >= _MIN_IDENTIFIER_LEN:
        needles.append((ids.hostname, "this machine's hostname", True))
    for name in ids.usernames:
        if len(name) >= _MIN_IDENTIFIER_LEN:
            needles.append((name, "this account's login name", True))
    for home in ids.home_paths:
        if len(home) >= _MIN_IDENTIFIER_LEN:
            needles.append((home, "this account's home directory", False))

    for path, text in _walk_strings(doc, ""):
        for label, pattern in _LEAK_PATTERNS:
            match = pattern.search(text)
            if match:
                problems.append(
                    f"{path}: contains {label} ({match.group(0)!r}). "
                    f"`design/eye-control/DATA_SHARING.md` lists it under 'never required "
                    f"in a public issue'; remove the value, do not rename the field."
                )
        # The one string this module itself writes. `yazses.eyeeval.runner/1.0` contains
        # the word `runner`, which is the login name of every GitHub-hosted CI job, so the
        # substring match refused every result there -- a guard firing on a correct
        # document (ADR-021). Exempting the *exact constant* costs nothing: a leak planted
        # anywhere else, or in an altered generator value, still matches below.
        if path == "software.generator" and text == GENERATOR:
            continue
        for needle, label, excepted in needles:
            # A lookahead, so overlapping occurrences are each judged.
            found = (m.start() for m in re.finditer(f"(?={re.escape(needle)})", text))
            if excepted:
                if _is_tool_digest(path, text):
                    continue
                found = (i for i in found if not _in_tool_word(text, i, i + len(needle)))
            if next(found, None) is not None:
                problems.append(
                    f"{path}: contains {label}. A result is shared in a public issue and "
                    f"public content persists in mirrors and archives, so the value must "
                    f"not be in the file in the first place (ADR-v2-150 Rule 4)."
                )
    return problems


# --- output -------------------------------------------------------------------------


def dump_result(doc: dict[str, Any]) -> str:
    """The canonical on-disk form: 2-space JSON, ASCII, one trailing newline."""
    # allow_nan=False: `validate_result` already refuses a non-finite metric, and this makes
    # the writer refuse it too, so a NaN can never reach disk as the non-JSON token `NaN`.
    return json.dumps(doc, indent=2, ensure_ascii=True, allow_nan=False) + "\n"


def write_result(doc: dict[str, Any], path: Path, *, identifiers: LocalIdentifiers | None = None) -> Path:
    """Validate, then write. Raises `EyeEvalRunError` and writes nothing if anything fails.

    The order is the feature. A validator that runs after the write is a description of a
    file that already exists on disk and may already have been attached to an issue.
    """
    problems = validate_result(doc) + privacy_problems(doc, identifiers)
    if problems:
        raise EyeEvalRunError(
            f"refusing to write {len(problems)} problem(s) to {path}:\n  - "
            + "\n  - ".join(problems)
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    # Bytes, not `write_text`: in text mode Windows turns every "\n" into "\r\n", so the
    # same result would be a different file on each leg of the CI matrix (and `dump_result`
    # promises "one trailing newline", not "whatever this OS calls one").
    path.write_bytes(dump_result(doc).encode("utf-8"))
    return path


def summarize(doc: dict[str, Any]) -> str:
    """The human-readable summary printed after a run: verdict plus the key counts."""
    run = doc.get("run", {})
    protocol = doc.get("protocol", {})
    metrics = doc.get("metrics", {})
    mode = str(doc.get("study_mode"))
    lines = [
        f"{protocol.get('task')}  (task version {protocol.get('task_version')})",
        f"  verdict      : {run.get('verdict')}"
        + (f"   [tester-stated; computed {run.get('completeness_verdict')}]"
           if run.get("verdict_source") == "tester" else "   [protocol completeness]"),
    ]
    if run.get("blocked_reason"):
        lines.append(f"  blocked      : {run['blocked_reason']}")
    lines += [
        f"  study mode   : {mode}  (data class {doc.get('privacy', {}).get('data_class')}"
        + ("; not research evidence)" if mode != "research" else ")"),
        f"  scored trials: {run.get('scored_trials_recorded')} recorded of "
        f"{run.get('scored_trials_expected')} asked for  ({run.get('records_source')})",
    ]
    counted = [f"{k}={v}" for k, v in metrics.items() if not isinstance(v, dict)]
    unmeasured = [k for k, v in metrics.items() if isinstance(v, dict)]
    if counted:
        lines.append("  counts       : " + ", ".join(counted))
    if unmeasured:
        lines.append("  not measured : " + ", ".join(unmeasured))
    lines.append(
        "  PASS means the protocol ran to completion, not that the feature was accurate."
    )
    return "\n".join(lines)


def describe_missing_reasons() -> str:
    """The `--blocked` vocabulary, for a CLI error message that names the real options."""
    return ", ".join(MISSING_REASONS)
