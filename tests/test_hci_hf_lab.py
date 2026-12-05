"""Guards for the synthetic multimodal HCI lab under ``examples/hci-hf-lab/``.

The lab is a static research prototype, not a product feature. What must stay true:

* it is self-contained: no network, no device or microphone API, no external asset;
* its fixtures are synthetic and match schema ``1.0`` (issue #699), which is maintained
  next to them in ``fixtures.schema.json``;
* the resolver, run under Node when available, agrees with every fixture;
* the page keeps the accessibility basics it was built with.

``jsonschema`` is not guaranteed to be installed, so the schema check is a small
hand-rolled validator, and the tests below prove it rejects bad input.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT / "examples" / "hci-hf-lab"

APP_FILES = ("index.html", "style.css", "app.js", "resolver.js", "fixtures.js")
MODALITIES = {"voice_intent", "gaze", "face", "emg", "eeg_eog_experimental"}
DECISIONS = {"accept", "ask_confirmation", "abstain", "stop"}
QUALITIES = {"good", "degraded", "unknown"}
OUTCOMES = {"previewed", "awaiting_confirmation", "nothing_proposed", "stopped"}
OUTCOME_OF = {"accept": "previewed", "ask_confirmation": "awaiting_confirmation",
              "abstain": "nothing_proposed", "stop": "stopped"}
REQUIRED_IDS = {
    "correct_target",
    "low_confidence",
    "stale_sensor",
    "conflicting_modalities",
    "muscle_hold_release",
    "accidental_blink",
    "confirmation_required",
    "emergency_stop",
    "out_of_order_sample",
    "emg_hold_chatter",
    "ambiguous_gaze_edge",
    "untrusted_target",
    "sensor_recovery",
}


def _read(name: str) -> str:
    return (LAB / name).read_text(encoding="utf-8")


def _load_fixtures() -> dict[str, Any]:
    text = _read("fixtures.js").strip()
    prefix = "window.HCI_FIXTURES ="
    assert text.startswith(prefix), "fixtures.js must be exactly `window.HCI_FIXTURES = <JSON>;`"
    assert text.endswith(";")
    return json.loads(text[len(prefix) : -1])


# --------------------------------------------------------------------------------------
# A small validator for schema 1.0. It mirrors fixtures.schema.json for the
# properties the tests care about; the schema file stays the documentation.
# --------------------------------------------------------------------------------------


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _confidences(node: Any, path: str = "") -> list[tuple[str, Any]]:
    """Every value stored under a key ending in ``confidence`` (recursing into dicts)."""
    found: list[tuple[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            where = f"{path}.{key}" if path else key
            if key.endswith("confidence"):
                if isinstance(value, dict):
                    found.extend((f"{where}.{k}", v) for k, v in value.items())
                else:
                    found.append((where, value))
            else:
                found.extend(_confidences(value, where))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found.extend(_confidences(value, f"{path}[{i}]"))
    return found


def _quality(stream: dict[str, Any], minimum: float | None, max_age: int) -> str:
    """What `quality` must say for a stream, given the thresholds."""
    conf = stream.get("confidence")
    if conf is None or minimum is None:
        return "unknown"
    return "degraded" if conf < minimum or stream.get("age_ms", 0) > max_age else "good"


def _validate_timeline(sid: str, sc: dict[str, Any], errors: list[str]) -> None:
    events = sc.get("timeline", [])
    if not events:
        errors.append(f"{sid}: empty timeline")
        return
    for i, event in enumerate(events):
        t = event.get("t_ms")
        if not _is_int(t) or t < 0:
            errors.append(f"{sid}: malformed timestamp {t!r}")
        if event.get("seq") != i + 1:
            errors.append(f"{sid}: seq must be {i + 1} (arrival order, from 1), not {event.get('seq')!r}")
    stamps = [e.get("t_ms") for e in events if _is_int(e.get("t_ms"))]
    highest = -1
    for event in events:
        t = event.get("t_ms")
        if not _is_int(t):
            continue
        late = event.get("out_of_order") is True
        if late and t >= highest:
            errors.append(f"{sid}: seq {event.get('seq')} is flagged out_of_order but is not earlier than a prior event")
        if not late and t < highest:
            errors.append(f"{sid}: timeline is not monotonic at seq {event.get('seq')}")
        highest = max(highest, t)
    at = sc.get("decision_at_ms")
    if not _is_int(at) or at < 0 or (stamps and at < max(stamps)):
        errors.append(f"{sid}: decision_at_ms {at!r} must be an int >= the last event")


EVENT_SOURCES = {"system", "gaze", "voice", "activation"}
ID_PATTERN = re.compile(r"^[a-z0-9_]+$")


def _in_range(value: Any, low: float, high: float) -> bool:
    return _is_num(value) and low <= value <= high


def _validate_structure(doc: dict[str, Any], errors: list[str]) -> None:
    """Ranges, enums, id pattern and references: what the JSON Schema says, since it is never executed."""
    kinds = {k.get("id") for k in doc.get("activation_kinds", [])}
    extra = set((doc.get("thresholds", {}).get("activation_min_confidence") or {})) - (kinds - {"none"})
    if extra:
        errors.append(f"thresholds.activation_min_confidence names unknown kinds {sorted(extra)}")
    seen_windows: set[Any] = set()
    for w in doc.get("desktop", {}).get("windows", []):
        if w.get("id") in seen_windows:
            errors.append(f"window {w.get('id')!r}: duplicate id")
        seen_windows.add(w.get("id"))
        rect = w.get("rect", {})
        for key in ("x", "y", "w", "h"):
            if not _in_range(rect.get(key), 0, 100):
                errors.append(f"window {w.get('id')!r}: rect.{key} {rect.get(key)!r} must be a number in [0, 100]")


def _validate_scenario_structure(sid: str, sc: dict[str, Any], doc: dict[str, Any], errors: list[str]) -> None:
    window_ids = {w.get("id") for w in doc.get("desktop", {}).get("windows", [])}
    intent_ids = {i.get("id") for i in doc.get("intents", [])}
    kinds = {k.get("id") for k in doc.get("activation_kinds", [])}
    if not isinstance(sc.get("id"), str) or not ID_PATTERN.match(sc["id"]):
        errors.append(f"{sid}: id must match ^[a-z0-9_]+$")
    if not isinstance(sc.get("negative_example"), bool):
        errors.append(f"{sid}: negative_example must be a boolean")
    mods = sc.get("modality")
    if isinstance(mods, list) and len(mods) != len(set(mods)):
        errors.append(f"{sid}: modality has duplicates")
    intended = sc.get("intended_target")
    if intended is not None and intended not in window_ids:
        errors.append(f"{sid}: intended_target {intended!r} is not a window id")
    for event in sc.get("timeline", []):
        if event.get("source") not in EVENT_SOURCES:
            errors.append(f"{sid}: timeline source {event.get('source')!r} not one of {sorted(EVENT_SOURCES)}")
        if not isinstance(event.get("event"), str) or not event["event"]:
            errors.append(f"{sid}: timeline event needs a name")

    inputs = sc.get("inputs", {})
    gaze, voice, act = inputs.get("gaze", {}), inputs.get("voice", {}), inputs.get("activation", {})
    if not isinstance(inputs.get("emergency_stop"), bool):
        errors.append(f"{sid}: inputs.emergency_stop must be a boolean")
    for stream, keys in (
        ("gaze", ("connected", "x", "y", "confidence", "age_ms", "quality")),
        ("voice", ("intent", "confidence", "target_ref")),
        ("activation", ("kind", "confidence", "age_ms", "hold_ms", "bounce_count", "bounce_gap_ms", "quality")),
    ):
        for key in keys:
            if key not in inputs.get(stream, {}):
                errors.append(f"{sid}: inputs.{stream}.{key} is missing")
    if not isinstance(gaze.get("connected"), bool):
        errors.append(f"{sid}: inputs.gaze.connected must be a boolean")
    for axis in ("x", "y"):
        if not _in_range(gaze.get(axis), 0, 100):
            errors.append(f"{sid}: inputs.gaze.{axis} {gaze.get(axis)!r} must be a number in [0, 100]")
    if voice.get("intent") is not None and voice.get("intent") not in intent_ids:
        errors.append(f"{sid}: inputs.voice.intent {voice.get('intent')!r} is not a known intent")
    if voice.get("target_ref") is not None and voice.get("target_ref") not in window_ids:
        errors.append(f"{sid}: inputs.voice.target_ref {voice.get('target_ref')!r} is not a window id")
    if act.get("kind") not in kinds:
        errors.append(f"{sid}: inputs.activation.kind {act.get('kind')!r} is not a known activation kind")
    count, gap = act.get("bounce_count"), act.get("bounce_gap_ms")
    if not _is_int(count) or count < 0:
        errors.append(f"{sid}: inputs.activation.bounce_count {count!r} must be a non-negative int")
    elif count == 0 and gap is not None:
        errors.append(f"{sid}: bounce_gap_ms must be null when bounce_count is 0")
    elif count > 0 and (not _is_int(gap) or gap < 0):
        errors.append(f"{sid}: bounce_gap_ms {gap!r} must be a non-negative int when bounce_count > 0")
    if _is_int(count) and count > 0 and act.get("kind") != "blink":
        # resolver.js reads the bounce fields only for blinks, and the page hides them for
        # every other kind, so a bounce on an EMG hold would claim a check that never runs.
        errors.append(f"{sid}: bounce_count is read only for blinks; record {act.get('kind')} chatter in the timeline")


def validate_fixtures(doc: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if doc.get("schema_version") != "1.0":
        errors.append("schema_version must be '1.0'")
    if doc.get("synthetic") is not True:
        errors.append("top-level synthetic must be true")
    if doc.get("license") != "Apache-2.0":
        errors.append("license must be the SPDX id Apache-2.0")
    for key in ("provenance", "generator", "thresholds", "desktop", "intents", "activation_kinds"):
        if key not in doc:
            errors.append(f"missing top-level key {key}")
    consent = doc.get("consent")
    if not isinstance(consent, dict) or consent.get("required") is not False or not consent.get("reason"):
        errors.append("consent must state required: false and a reason (synthetic data records no person)")

    th = doc.get("thresholds", {})
    margin = th.get("ambiguity_margin_pct")
    if not _is_num(margin) or not 0 <= margin <= 100:
        errors.append(f"thresholds.ambiguity_margin_pct {margin!r} must be a number in [0, 100]")
    max_age = th.get("max_age_ms", 0)

    unknown_ok = ("inputs.gaze.confidence", "inputs.activation.confidence")
    for where, value in _confidences(doc):
        if value is None and where.endswith(unknown_ok):
            continue  # null means unknown, which is not the same as zero
        if not _is_num(value) or not 0 <= value <= 1:
            errors.append(f"{where}: confidence {value!r} not in [0, 1]")

    _validate_structure(doc, errors)
    windows = doc.get("desktop", {}).get("windows", [])
    window_ids = {w.get("id") for w in windows}
    for w in windows:
        if not isinstance(w.get("trusted"), bool):
            errors.append(f"window {w.get('id')!r}: trusted must be a boolean")
    scenarios = doc.get("scenarios")
    if not isinstance(scenarios, list) or len(scenarios) < 14:
        errors.append("need at least 14 scenarios")
        return errors
    seen: set[str] = set()
    for sc in scenarios:
        sid = sc.get("id", "<no id>")
        if sid in seen:
            errors.append(f"{sid}: duplicate id")
        seen.add(sid)
        if sc.get("synthetic") is not True:
            errors.append(f"{sid}: synthetic must be true")
        mods = sc.get("modality")
        if not isinstance(mods, list) or not mods:
            errors.append(f"{sid}: modality must be a non-empty list")
        else:
            for m in mods:
                if m not in MODALITIES:
                    errors.append(f"{sid}: unknown modality {m!r}")
        expected = sc.get("expected", {})
        decision = expected.get("decision")
        if decision not in DECISIONS:
            errors.append(f"{sid}: expected.decision {decision!r} not one of {sorted(DECISIONS)}")
        for key in ("intent", "target", "outcome"):
            if key not in expected:
                errors.append(f"{sid}: expected.{key} is missing (use null for none)")
        target = expected.get("target")
        if target is not None and target not in window_ids:
            errors.append(f"{sid}: expected.target {target!r} is not a window id")
        outcome = expected.get("outcome")
        if outcome not in OUTCOMES:
            errors.append(f"{sid}: expected.outcome {outcome!r} not one of {sorted(OUTCOMES)}")
        elif decision in DECISIONS and outcome != OUTCOME_OF[decision]:
            errors.append(f"{sid}: expected.outcome {outcome!r} does not follow decision {decision!r}")
        if "intended_target" not in sc:
            errors.append(f"{sid}: missing intended_target (use null if none)")
        if "inputs" not in sc:
            errors.append(f"{sid}: missing inputs")

        _validate_timeline(sid, sc, errors)
        _validate_scenario_structure(sid, sc, doc, errors)

        inputs = sc.get("inputs", {})
        for stream, keys in (("gaze", ("age_ms",)), ("activation", ("age_ms", "hold_ms"))):
            for k in keys:
                v = inputs.get(stream, {}).get(k)
                if not _is_int(v) or v < 0:
                    errors.append(f"{sid}: inputs.{stream}.{k} {v!r} must be a non-negative int")
        gaze = inputs.get("gaze", {})
        act = inputs.get("activation", {})
        for name, stream, minimum in (
            ("gaze", gaze, th.get("gaze_min_confidence") if gaze.get("connected") else None),
            ("activation", act, (th.get("activation_min_confidence") or {}).get(act.get("kind"))),
        ):
            quality = stream.get("quality")
            if quality not in QUALITIES:
                errors.append(f"{sid}: inputs.{name}.quality {quality!r} not one of {sorted(QUALITIES)}")
            elif quality != _quality(stream, minimum, max_age):
                errors.append(
                    f"{sid}: inputs.{name}.quality {quality!r} disagrees with its confidence and age "
                    f"(expected {_quality(stream, minimum, max_age)!r})"
                )
    return errors


# --------------------------------------------------------------------------------------
# Fixtures and schema
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def fixtures() -> dict[str, Any]:
    return _load_fixtures()


def test_fixtures_parse_and_validate(fixtures: dict[str, Any]) -> None:
    assert validate_fixtures(fixtures) == []


def test_required_scenarios_are_present(fixtures: dict[str, Any]) -> None:
    ids = {s["id"] for s in fixtures["scenarios"]}
    assert REQUIRED_IDS <= ids
    assert len(ids) >= 21
    negatives = [s["id"] for s in fixtures["scenarios"] if s["negative_example"]]
    assert len(negatives) >= 2, "issue #699 asks for negative examples, not only successes"


# The ten scenarios issue #699 lists, mapped to the fixtures that cover them.
ISSUE_699_SCENARIOS = {
    "correct coarse gaze + spoken reference": ("gaze_plus_voice", "correct_target"),
    "contradictory voice and gaze targets": ("conflicting_modalities",),
    "missing or low-confidence camera signal": ("low_confidence", "sensor_disconnection"),
    "stale observation and out-of-order timestamps": ("stale_sensor", "out_of_order_sample"),
    "muscle hold/release with bounce": ("muscle_hold_release", "emg_hold_chatter"),
    "accidental blink double-event": ("accidental_blink",),
    "ambiguous or untrusted target requiring abstention": ("ambiguous_gaze_edge", "untrusted_target"),
    "destructive command requiring confirmation": ("confirmation_required",),
    "stop, fallback and recovery on a missing sensor": ("emergency_stop", "sensor_disconnection", "sensor_recovery"),
    "false activations and negative examples": ("false_activation", "muscle_hold_release", "accidental_blink"),
}


def test_every_scenario_issue_699_lists_is_covered(fixtures: dict[str, Any]) -> None:
    by_id = {s["id"]: s for s in fixtures["scenarios"]}
    for need, ids in ISSUE_699_SCENARIOS.items():
        missing = [i for i in ids if i not in by_id]
        assert not missing, f"{need}: no fixture {missing}"
    # The two scenarios that were gaps are covered by what they actually exercise. The EMG
    # chatter lives in the timeline (released, then pressed again), not in the bounce fields,
    # which the resolver reads only for blinks; resolver.test.js checks the verdict holds
    # under every reading of that chatter.
    chatter = by_id["emg_hold_chatter"]
    assert chatter["inputs"]["activation"]["kind"] == "emg_hold"
    holds = [e["event"] for e in chatter["timeline"] if e["source"] == "activation"]
    assert holds[:3] == ["hold_start", "hold_end", "hold_start"], holds
    late = [e for e in by_id["out_of_order_sample"]["timeline"] if e.get("out_of_order")]
    assert late, "out_of_order_sample must contain an event flagged out_of_order"
    assert by_id["untrusted_target"]["expected"]["decision"] == "abstain"
    assert any(e["event"] == "reconnect" for e in by_id["sensor_recovery"]["timeline"])
    assert by_id["sensor_recovery"]["expected"]["decision"] == "accept"


def test_an_unknown_confidence_is_null_not_zero(fixtures: dict[str, Any]) -> None:
    disconnected = next(s for s in fixtures["scenarios"] if s["id"] == "sensor_disconnection")
    gaze = disconnected["inputs"]["gaze"]
    assert gaze["connected"] is False and gaze["confidence"] is None and gaze["quality"] == "unknown"


def test_fixture_ages_agree_with_the_timeline(fixtures: dict[str, Any]) -> None:
    """A stream's age_ms must equal decision_at_ms minus its last sample/activation event."""
    for sc in fixtures["scenarios"]:
        inputs = sc["inputs"]
        want = {
            ("gaze", "sample"): inputs["gaze"]["age_ms"] if inputs["gaze"]["connected"] else None,
            ("activation", "activation"): (
                inputs["activation"]["age_ms"] if inputs["activation"]["kind"] != "none" else None
            ),
        }
        for (source, event), age in want.items():
            times = [e["t_ms"] for e in sc["timeline"] if e["source"] == source and e["event"] == event]
            if age is None:
                continue
            assert times, f"{sc['id']}: no {source}/{event} event for a present stream"
            assert sc["decision_at_ms"] - times[-1] == age, f"{sc['id']}: {source} age disagrees"


def test_schema_file_agrees_with_the_validator(fixtures: dict[str, Any]) -> None:
    schema = json.loads(_read("fixtures.schema.json"))
    assert schema["properties"]["schema_version"]["const"] == fixtures["schema_version"]
    defs = schema["$defs"]
    assert set(defs["modality"]["enum"]) == MODALITIES
    assert set(defs["decision"]["enum"]) == DECISIONS
    assert set(defs["quality"]["enum"]) == QUALITIES
    assert set(defs["outcome"]["enum"]) == OUTCOMES
    assert "#699" in schema["description"], "the schema must name the issue that owns it"
    assert "provisional" not in schema["description"].lower()


def _mutated(fixtures: dict[str, Any], fn: Any) -> list[str]:
    doc = copy.deepcopy(fixtures)
    fn(doc)
    return validate_fixtures(doc)


@pytest.mark.parametrize(
    ("label", "mutate", "needle"),
    [
        ("malformed timestamp", lambda d: d["scenarios"][0]["timeline"][1].update(t_ms="12:00"), "malformed timestamp"),
        ("negative timestamp", lambda d: d["scenarios"][0]["timeline"][1].update(t_ms=-5), "malformed timestamp"),
        ("fractional timestamp", lambda d: d["scenarios"][0]["timeline"][1].update(t_ms=1.5), "malformed timestamp"),
        ("non-monotonic", lambda d: d["scenarios"][0]["timeline"].reverse(), "not monotonic"),
        ("unknown modality", lambda d: d["scenarios"][0]["modality"].append("telepathy"), "unknown modality"),
        ("confidence 1.7", lambda d: d["scenarios"][0]["inputs"]["gaze"].update(confidence=1.7), "not in [0, 1]"),
        ("missing synthetic", lambda d: d["scenarios"][0].pop("synthetic"), "synthetic must be true"),
        ("synthetic false", lambda d: d.update(synthetic=False), "synthetic must be true"),
        ("missing expected decision", lambda d: d["scenarios"][0]["expected"].pop("decision"), "expected.decision"),
        ("bad decision value", lambda d: d["scenarios"][0]["expected"].update(decision="yes"), "expected.decision"),
        ("too few scenarios", lambda d: d["scenarios"].__delitem__(slice(3, None)), "at least 14"),
        ("wrong schema version", lambda d: d.update(schema_version="0.1-prototype"), "schema_version must be"),
        ("missing consent", lambda d: d.pop("consent"), "consent must state"),
        ("missing licence", lambda d: d.pop("license"), "license must be"),
        ("another licence", lambda d: d.update(license="MIT"), "license must be"),
        ("missing provenance", lambda d: d.pop("provenance"), "missing top-level key provenance"),
        ("missing generator", lambda d: d.pop("generator"), "missing top-level key generator"),
        ("consent required", lambda d: d["consent"].update(required=True), "consent must state"),
        ("missing seq", lambda d: d["scenarios"][0]["timeline"][1].pop("seq"), "seq must be"),
        ("seq out of arrival order", lambda d: d["scenarios"][0]["timeline"][1].update(seq=9), "seq must be"),
        (
            "out_of_order flag on an in-order event",
            lambda d: d["scenarios"][0]["timeline"][2].update(out_of_order=True),
            "not earlier than a prior event",
        ),
        ("unknown quality", lambda d: d["scenarios"][0]["inputs"]["gaze"].update(quality="great"), "quality"),
        (
            "quality disagrees with confidence",
            lambda d: d["scenarios"][0]["inputs"]["gaze"].update(quality="degraded"),
            "disagrees",
        ),
        (
            "unknown confidence with quality good",
            lambda d: d["scenarios"][0]["inputs"]["gaze"].update(confidence=None),
            "disagrees",
        ),
        ("missing outcome", lambda d: d["scenarios"][0]["expected"].pop("outcome"), "expected.outcome"),
        (
            "outcome that does not follow the decision",
            lambda d: d["scenarios"][0]["expected"].update(outcome="stopped"),
            "does not follow decision",
        ),
        ("missing intent candidate", lambda d: d["scenarios"][0]["expected"].pop("intent"), "expected.intent"),
        ("window without trusted flag", lambda d: d["desktop"]["windows"][0].pop("trusted"), "trusted must be"),
        ("gaze x out of range", lambda d: d["scenarios"][0]["inputs"]["gaze"].update(x=150), "inputs.gaze.x"),
        ("rect wider than the desktop", lambda d: d["desktop"]["windows"][0]["rect"].update(w=200), "rect.w"),
        ("duplicate window id", lambda d: d["desktop"]["windows"][1].update(id="notes"), "duplicate id"),
        ("unknown timeline source", lambda d: d["scenarios"][0]["timeline"][1].update(source="bogus"), "timeline source"),
        ("negative bounce count", lambda d: d["scenarios"][0]["inputs"]["activation"].update(bounce_count=-1), "bounce_count"),
        (
            "negative bounce gap",
            lambda d: d["scenarios"][0]["inputs"]["activation"].update(bounce_count=1, bounce_gap_ms=-5),
            "bounce_gap_ms",
        ),
        (
            "bounce gap with no bounce",
            lambda d: d["scenarios"][0]["inputs"]["activation"].update(bounce_gap_ms=40),
            "must be null when bounce_count is 0",
        ),
        (
            "bounce without a gap",
            lambda d: d["scenarios"][0]["inputs"]["activation"].update(bounce_count=2),
            "bounce_gap_ms",
        ),
        (
            "bounce on an activation that is not a blink",
            lambda d: next(s for s in d["scenarios"] if s["inputs"]["activation"]["kind"] == "emg_hold")[
                "inputs"
            ]["activation"].update(bounce_count=1, bounce_gap_ms=35),
            "read only for blinks",
        ),
        ("bad scenario id", lambda d: d["scenarios"][0].update(id="Bad Id"), "id must match"),
        ("negative_example not a bool", lambda d: d["scenarios"][0].update(negative_example="no"), "negative_example"),
        ("duplicate modality", lambda d: d["scenarios"][0]["modality"].append(d["scenarios"][0]["modality"][0]), "duplicates"),
        (
            "threshold for an unknown kind",
            lambda d: d["thresholds"]["activation_min_confidence"].update(telepathy=0.5),
            "unknown kinds",
        ),
        ("missing emergency_stop", lambda d: d["scenarios"][0]["inputs"].pop("emergency_stop"), "emergency_stop"),
        ("missing bounce_count", lambda d: d["scenarios"][0]["inputs"]["activation"].pop("bounce_count"), "bounce_count"),
        (
            "voice names a window that does not exist",
            lambda d: d["scenarios"][0]["inputs"]["voice"].update(target_ref="nonexistent"),
            "target_ref",
        ),
        ("intended target that does not exist", lambda d: d["scenarios"][0].update(intended_target="nowhere"), "intended_target"),
        ("unknown spoken intent", lambda d: d["scenarios"][0]["inputs"]["voice"].update(intent="telepathy"), "known intent"),
        (
            "unknown activation kind",
            lambda d: d["scenarios"][0]["inputs"]["activation"].update(kind="telepathy"),
            "known activation kind",
        ),
        (
            "ambiguity margin out of range",
            lambda d: d["thresholds"].update(ambiguity_margin_pct=250),
            "ambiguity_margin_pct",
        ),
    ],
)
def test_validator_rejects_bad_fixtures(fixtures: dict[str, Any], label: str, mutate: Any, needle: str) -> None:
    errors = _mutated(fixtures, mutate)
    assert any(needle in e for e in errors), f"{label}: validator said {errors}"


# --------------------------------------------------------------------------------------
# Self-containment: no network, no device APIs
# --------------------------------------------------------------------------------------

FORBIDDEN_IDENTIFIERS = (
    "getUserMedia",
    "mediaDevices",
    "MediaRecorder",
    "SpeechRecognition",
    "webkitSpeechRecognition",
    "fetch(",
    "XMLHttpRequest",
    "WebSocket",
    "sendBeacon",
    "EventSource",
    "importScripts",
    "eval(",
    "new Function",
    "localStorage",
    "sessionStorage",
    "indexedDB",
    "navigator.bluetooth",
    "navigator.hid",
    "navigator.serial",
    "navigator.usb",
    "getDisplayMedia",
    "RTCPeerConnection",
    "WebTransport",
    "serviceWorker",
    "geolocation",
    "document.cookie",
)


@pytest.mark.parametrize("name", APP_FILES)
def test_app_files_have_no_external_urls(name: str) -> None:
    urls = re.findall(r"https?://\S+", _read(name))
    assert not urls, f"{name} references external URLs: {urls}"


@pytest.mark.parametrize("name", APP_FILES)
def test_app_files_use_no_device_or_network_api(name: str) -> None:
    text = _read(name)
    hits = [token for token in FORBIDDEN_IDENTIFIERS if token in text]
    assert not hits, f"{name} uses forbidden identifiers: {hits}"


EVAL_FILES = ("eval/replay.js", "eval/replay.test.js", "eval/make_manifest.js")
NONDETERMINISTIC = ("Date.now", "new Date", "Math.random", "performance.now", "process.hrtime")
NODE_NETWORK_OR_SHELL = ('require("node:http', 'require("http', 'require("node:https', 'require("https',
                         'require("node:net', 'require("net', "child_process", "node:dgram", "node:dns")


@pytest.mark.parametrize("name", EVAL_FILES)
def test_eval_files_are_offline_and_deterministic(name: str) -> None:
    text = _read(name)
    assert not re.findall(r"https?://\S+", text), f"{name} references an external URL"
    hits = [t for t in FORBIDDEN_IDENTIFIERS + NONDETERMINISTIC + NODE_NETWORK_OR_SHELL if t in text]
    assert not hits, f"{name} uses forbidden identifiers: {hits}"


def test_index_loads_only_local_assets() -> None:
    html = _read("index.html")
    refs = re.findall(r"""<(?:script|link|img)\b[^>]*?\b(?:src|href)=["']([^"']+)["']""", html)
    assert refs, "the page should load its own script/style/logo"
    for ref in refs:
        assert not re.match(r"^(?:[a-z][a-z0-9+.-]*:)?//", ref, re.I), f"external reference: {ref}"
        assert (LAB / ref).is_file(), f"index.html references a missing file: {ref}"
    assert "type=\"module\"" not in html, "ES modules are blocked on file://"
    assert "@import" not in _read("style.css")
    assert "font-face" not in _read("style.css"), "no web fonts"


def test_logo_is_the_canonical_icon() -> None:
    assert (LAB / "assets" / "logo.svg").read_bytes() == (ROOT / "contrib" / "icons" / "yazses.svg").read_bytes()


# --------------------------------------------------------------------------------------
# README / dataset card
# --------------------------------------------------------------------------------------


def test_readme_front_matter_is_a_static_space() -> None:
    readme = _read("README.md")
    assert readme.startswith("---\n")
    front = readme.split("---\n", 2)[1]
    meta = dict(re.findall(r"^(\w+):\s*(.*?)\s*$", front, re.M))
    assert meta["sdk"] == "static"
    assert meta["license"] == "apache-2.0"
    assert 0 < len(meta["short_description"]) <= 60
    assert meta["title"] == "YazSes Multimodal HCI Lab (synthetic)"
    for issue in ("#692", "#693", "#699"):
        assert issue in readme
    assert "schema_version: \"1.0\"" in readme


def test_dataset_card_is_a_labelled_draft() -> None:
    card = _read("DATASET_CARD.draft.md")
    assert "DRAFT - not for upload until #699/#701 approve" in card
    for phrase in ("synthetic=true", "Apache-2.0", "SIMULATED"):
        assert phrase in card


# --------------------------------------------------------------------------------------
# Accessibility basics
# --------------------------------------------------------------------------------------


def test_index_has_accessibility_basics() -> None:
    html = _read("index.html")
    assert re.search(r"<html[^>]*\blang=\"[a-z-]+\"", html)
    assert "<main" in html
    assert re.search(r"<a[^>]*class=\"skip\"[^>]*href=\"#main\"", html)
    assert "aria-live=\"polite\"" in html
    assert re.search(r"<h1>", html)


def test_every_form_control_is_labelled() -> None:
    html = _read("index.html")
    label_targets = set(re.findall(r"<label[^>]*\bfor=\"([^\"]+)\"", html))
    controls = re.findall(r"<(?:input|select|textarea)\b[^>]*>", html)
    assert len(controls) >= 14
    for tag in controls:
        ident = re.search(r"\bid=\"([^\"]+)\"", tag)
        assert ident, f"control without id: {tag}"
        assert ident.group(1) in label_targets or "aria-label=" in tag, f"unlabelled control: {tag}"


def test_css_honours_reduced_motion_and_both_colour_schemes() -> None:
    css = _read("style.css")
    assert "prefers-reduced-motion: reduce" in css
    assert "prefers-color-scheme: dark" in css
    assert ":focus-visible" in css


def _luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    chans = [int(h[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in chans]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def _contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


TEXT_PAIRS = (
    ("text", "bg"),
    ("text", "surface"),
    ("text", "surface-2"),
    ("muted", "surface"),
    ("muted", "bg"),
    ("muted", "surface-2"),
    ("on-accent", "accent"),
    ("on-danger", "danger"),
    ("banner-text", "banner-bg"),
    ("note-text", "note-bg"),
    ("pass-text", "pass-bg"),
    ("fail-text", "fail-bg"),
    ("abstain-text", "abstain-bg"),
    ("pending-text", "pending-bg"),
    ("accent", "surface"),
)


def test_text_contrast_meets_wcag_aa_in_light_and_dark() -> None:
    css = _read("style.css")
    blocks = re.findall(r":root \{(.*?)\n\s*\}", css, re.S)
    assert len(blocks) == 2, "expected one light and one dark token block"
    for theme, block in zip(("light", "dark"), blocks, strict=True):
        tokens = dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", block))
        for fg, bg in TEXT_PAIRS:
            ratio = _contrast(tokens[fg], tokens[bg])
            assert ratio >= 4.5, f"{theme}: {fg} on {bg} is {ratio:.2f}:1"
        assert _contrast(tokens["focus"], tokens["surface"]) >= 3, f"{theme}: focus ring too faint"
        assert _contrast(tokens["border"], tokens["surface"]) >= 3, f"{theme}: control border too faint"


# --------------------------------------------------------------------------------------
# Resolver under Node
# --------------------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.timeout(180)
def test_resolver_unit_tests_pass_under_node() -> None:
    """The file is run directly, not through `node --test`: node:test still runs every
    test and exits 1 on a failure, without the runner's extra child process. On the
    windows-latest legs this took 4.5 s to 28.6 s under a busy runner and once passed
    50 s, the old limit, so the budget is wide; it is a hang guard, not a speed test."""
    node = shutil.which("node")
    assert node is not None
    proc = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [node, str(LAB / "resolver.test.js")],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=170,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.timeout(60)
def test_the_page_renders_every_scenario_under_a_stub_dom() -> None:
    node = shutil.which("node")
    assert node is not None
    proc = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [node, "--test", str(LAB / "ui.test.js")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=50, check=False,
    )
    assert proc.returncode == 0, proc.stdout[-3000:] + proc.stderr[-1000:]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.timeout(60)
def test_replay_eval_tests_and_cli_pass_under_node() -> None:
    node = shutil.which("node")
    assert node is not None
    tests = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [node, "--test", str(LAB / "eval" / "replay.test.js")],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=25, check=False,
    )
    assert tests.returncode == 0, tests.stdout + tests.stderr
    first = subprocess.run(  # noqa: S603
        [node, str(LAB / "eval" / "replay.js"), "--json"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=25, check=False,
    )
    second = subprocess.run(  # noqa: S603
        [node, str(LAB / "eval" / "replay.js"), "--json"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=25, check=False,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout == second.stdout, "the replay report is not deterministic"
    report = json.loads(first.stdout)
    assert report["synthetic"] is True
    assert report["false_activations_per_hour"]["value"] is None


# --------------------------------------------------------------------------------------
# Manifest (issue #699): generated, so it must never drift from the files it describes
# --------------------------------------------------------------------------------------


MANIFEST_MIRRORED_KEYS = ("schema_version", "synthetic", "license", "consent")


def manifest_field_errors(manifest: dict[str, Any], fixtures: dict[str, Any]) -> list[str]:
    """Fields the manifest copies from the fixtures: each must be present and equal."""
    return [
        f"manifest.{key} is missing or differs from the fixtures"
        for key in MANIFEST_MIRRORED_KEYS
        if key not in manifest or manifest[key] != fixtures.get(key)
    ]


@pytest.mark.parametrize(
    ("key", "mutate"),
    [
        ("license", lambda m: m.pop("license")),
        ("license", lambda m: m.update(license="MIT")),
        ("consent", lambda m: m.pop("consent")),
        ("synthetic", lambda m: m.update(synthetic=False)),
        ("schema_version", lambda m: m.pop("schema_version")),
    ],
)
def test_701_a_manifest_without_a_mirrored_field_is_rejected(
    fixtures: dict[str, Any], key: str, mutate: Any
) -> None:
    manifest = json.loads(_read("fixtures.manifest.json"))
    mutate(manifest)
    assert manifest_field_errors(manifest, fixtures) == [f"manifest.{key} is missing or differs from the fixtures"]


def test_the_manifest_describes_the_data_files_exactly(fixtures: dict[str, Any]) -> None:
    manifest = json.loads(_read("fixtures.manifest.json"))
    assert manifest_field_errors(manifest, fixtures) == []
    assert manifest["synthetic"] is True
    assert manifest["scenarios"] == [s["id"] for s in fixtures["scenarios"]]
    assert manifest["scenario_count"] == len(fixtures["scenarios"])
    assert {f["path"] for f in manifest["files"]} == {"fixtures.js", "fixtures.schema.json"}
    for entry in manifest["files"]:
        data = (LAB / entry["path"]).read_bytes()
        assert b"\r" not in data, f"{entry['path']} must be stored with LF endings (see .gitattributes)"
        assert entry["bytes"] == len(data), f"{entry['path']}: size drifted; regenerate the manifest"
        assert entry["sha256"] == hashlib.sha256(data).hexdigest(), f"{entry['path']}: hash drifted; regenerate"


def test_gitattributes_pins_exactly_the_files_the_manifest_hashes() -> None:
    """Each hashed file and the manifest itself are pinned to LF, and nothing else in the lab is.

    A folder-wide ``examples/hci-hf-lab/** text eol=lf`` pinned ``assets/logo.svg`` to LF
    while ``contrib/icons/yazses.svg`` had no rule, so a ``core.autocrlf=true`` checkout gave
    the two different bytes and ``test_logo_is_the_canonical_icon`` failed.
    """
    manifest = json.loads(_read("fixtures.manifest.json"))
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    prefix = "examples/hci-hf-lab/"
    want = {prefix + f["path"] for f in manifest["files"]} | {prefix + "fixtures.manifest.json"}
    rules = {line.split()[0]: line for line in lines if line.startswith(prefix)}
    assert set(rules) == want, "pin the hashed files by name, not the whole lab folder"
    for pattern in want:
        assert rules[pattern] == f"{pattern} text eol=lf"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.timeout(60)
def test_the_manifest_generator_agrees_with_the_committed_manifest() -> None:
    node = shutil.which("node")
    assert node is not None
    proc = subprocess.run(  # noqa: S603 -- fixed argv, no shell
        [node, str(LAB / "eval" / "make_manifest.js"), "--check"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=25, check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


# --------------------------------------------------------------------------------------
# #701 privacy preflight, automated (static source checks only; no Hub runtime result)
# --------------------------------------------------------------------------------------

SHOWCASE = ROOT / "huggingface" / "showcase"
GATE_DOC = ROOT / "design" / "hci-huggingface" / "HF_PRIVACY_PREPUBLISH.md"
_LOAD_TAG = re.compile(r"<(script|link|img|iframe|embed|object|source|video|audio|form)\b([^>]*)>", re.I | re.S)
_REF_ATTR = re.compile(r"""\b(?:src|href|action|data)\s*=\s*["']([^"']*)["']""", re.I)
_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:)?//", re.I)
_AUDITED_SUFFIXES = {".js", ".css", ".html", ".svg"}
_REMOTE_CSS = re.compile(r"""(?:url\(\s*["']?|@import\s+(?:url\(\s*)?["']?)((?:https?:)?//[^"')\s]+)""", re.I)
_JS_PROTOCOL_RELATIVE = re.compile(r"""["'`](//[a-z0-9-]+(?:\.[a-z0-9-]+)+[^"'`\s]*)""", re.I)
_LOAD_ATTRS = {"src", "srcset", "poster", "action", "formaction", "background"}
_HREF_ATTRS = {"href", "xlink:href"}
_HREF_LOADS = {"link", "base", "use", "image", "feimage", "script"}  # elsewhere href is a link


class _Page(HTMLParser):
    """What a page (or SVG) would load, link to, or do that a strict policy would block."""

    def __init__(self, text: str) -> None:
        super().__init__(convert_charrefs=True)
        self.loads: list[tuple[str, str, str]] = []  # (tag, rel, reference)
        self.anchors: list[str] = []
        self.styles: list[str] = []  # inline <style> text and style="" values
        self.permissions: list[str] = []
        self.csp_blockers: list[str] = []
        self._open = ""
        self.feed(text)
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: (value or "").strip() for name, value in attrs}
        rel = values.get("rel", "").lower()
        self._open = tag
        if tag == "style":
            self.csp_blockers.append("<style> element")
        if tag == "script" and not ({"src", *_HREF_ATTRS} & values.keys()):
            self.csp_blockers.append("inline <script>")
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            self.permissions.append("<meta> refresh can navigate away on its own")
        for name, value in values.items():
            if name == "style":
                self.styles.append(value)
                self.csp_blockers.append(f"style attribute on <{tag}>")
            if name.startswith("on"):
                self.csp_blockers.append(f"{name} handler on <{tag}>")
            if value.lower().startswith("javascript:"):
                self.csp_blockers.append(f"javascript: URL on <{tag}>")
            if name == "capture":
                self.permissions.append(f"<{tag} capture> opens the camera or microphone")
            if name == "allow" and re.search(r"camera|microphone|display-capture", value, re.I):
                self.permissions.append(f"<{tag} allow> delegates {value}")
            if name == "ping":
                self.permissions.append(f"<{tag} ping> sends a request on click")
            if name in _HREF_ATTRS and tag == "a":
                self.anchors.append(value)
            elif (
                name in _LOAD_ATTRS
                or (name in _HREF_ATTRS and tag in _HREF_LOADS)
                or (name == "data" and tag == "object")
            ):
                refs = [p.split()[0] for p in value.split(",") if p.split()] if name == "srcset" else [value]
                self.loads += [(tag, rel, ref) for ref in refs]

    def handle_data(self, data: str) -> None:
        if self._open == "style":
            self.styles.append(data)

    def handle_endtag(self, tag: str) -> None:
        self._open = ""


def _markup_findings(text: str, rel_path: str, *, allow_canonical: bool) -> list[str]:
    page = _Page(text)
    findings = [f"{rel_path}: {p}" for p in page.permissions]
    findings += [f"{rel_path}: remote CSS reference {m}" for css in page.styles for m in _REMOTE_CSS.findall(css)]
    findings += [
        f"{rel_path}: external load <{tag}> {ref}"
        for tag, rel, ref in page.loads
        if _EXTERNAL.match(ref) and not (allow_canonical and tag == "link" and rel == "canonical")
    ]
    return findings


def audit_static_tree(root: Path, *, allow_outbound_anchors: bool) -> list[str]:
    """Return the privacy findings for a static Space tree (empty means none found).

    Flags external loadable resources (script, stylesheet, image, frame, embed, form,
    base, srcset, poster, SVG href, quoted or not), camera/network/storage identifiers,
    markup that asks for the camera or microphone (capture, allow), ping and meta refresh,
    remote CSS url()/@import, assets that are referenced but missing, and a README front
    matter with no licence. It reads source text only; an address assembled at run time
    is not seen. A plain
    <a href> to another site is allowed only when asked for: a link transmits nothing
    until the visitor follows it.
    """
    findings: list[str] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in _AUDITED_SUFFIXES):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        findings += [f"{rel}: forbidden identifier {t}" for t in FORBIDDEN_IDENTIFIERS if t in text]
        if path.suffix == ".css":
            findings += [f"{rel}: remote CSS reference {m}" for m in _REMOTE_CSS.findall(text)]
        if path.suffix == ".js":
            findings += [f"{rel}: external URL {u}" for u in re.findall(r"https?://[^\s\"'`)]+", text)]
            findings += [f"{rel}: external URL {u}" for u in _JS_PROTOCOL_RELATIVE.findall(text)]
        if path.suffix in {".html", ".svg"}:
            findings += _markup_findings(text, rel, allow_canonical=allow_outbound_anchors)
        if path.suffix == ".html":
            for tag, attrs in _LOAD_TAG.findall(text):
                for ref in _REF_ATTR.findall(attrs):
                    if _EXTERNAL.match(ref):
                        if tag.lower() == "link" and "canonical" in attrs.lower() and allow_outbound_anchors:
                            continue
                        findings.append(f"{rel}: external <{tag.lower()}> reference {ref}")
                    elif not ref.startswith(("#", "mailto:")) and not (path.parent / ref).is_file():
                        findings.append(f"{rel}: <{tag.lower()}> references unknown asset {ref}")
            if not allow_outbound_anchors:
                findings += [f"{rel}: outbound link {u}"
                             for u in re.findall(r"""href=["'](https?://[^"']+)""", text, re.I)]
    readme = root / "README.md"
    front = readme.read_text(encoding="utf-8").split("---\n", 2)[1] if readme.is_file() else ""
    if not re.search(r"^license:\s*\S+", front, re.M):
        findings.append("README.md: front matter declares no licence")
    return findings


def _append(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


def _drop_license(path: Path) -> None:
    path.write_text(re.sub(r"^license:.*\n", "", path.read_text(encoding="utf-8"), flags=re.M), encoding="utf-8")


def _copy_tree(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("eval", "*.test.js", "node_modules"))
    return dst


@pytest.mark.parametrize(("tree", "outbound"), [(LAB, False), (SHOWCASE, True)])
def test_701_current_trees_pass_the_static_privacy_audit(tree: Path, outbound: bool) -> None:
    assert audit_static_tree(tree, allow_outbound_anchors=outbound) == []


def test_701_csp_is_present_or_its_absence_is_documented() -> None:
    """A static Space cannot set headers; a CSP meta is a recommendation (row A9). If a
    CSP meta is ever added it must default to 'self'; until then A9 must stay OPEN."""
    gate = GATE_DOC.read_text(encoding="utf-8")
    for page in (LAB / "index.html", SHOWCASE / "index.html"):
        html = page.read_text(encoding="utf-8")
        meta = re.search(r"""<meta[^>]+http-equiv=["']Content-Security-Policy["'][^>]*>""", html, re.I)
        if meta:
            assert "default-src 'self'" in meta.group(0), f"{page}: CSP must default to 'self'"
        else:
            assert re.search(r"\| A9 \|.*\| OPEN", gate), "no CSP meta, so row A9 must stay OPEN and documented"


def test_701_publication_gate_claims_no_approval() -> None:
    gate = GATE_DOC.read_text(encoding="utf-8")
    assert "stays **BLOCKED**" in gate
    assert "not an authorisation to publish" in gate


@pytest.mark.parametrize(
    ("label", "edit", "needle"),
    [
        ("external script", lambda r: _append(r / "index.html", '<script src="https://cdn.example/x.js"></script>'),
         "external <script>"),
        ("fetch call", lambda r: _append(r / "app.js", "\nfetch('x');\n"), "fetch("),
        ("getUserMedia", lambda r: _append(r / "app.js", "\nnavigator.mediaDevices.getUserMedia({});\n"),
         "getUserMedia"),
        ("remote css", lambda r: _append(r / "style.css", "\n@import url(https://f.example/a.css);\n"),
         "remote CSS"),
        ("unknown asset", lambda r: _append(r / "index.html", '<img src="assets/nope.png">'), "unknown asset"),
        ("missing licence", lambda r: _drop_license(r / "README.md"), "no licence"),
        ("unquoted script", lambda r: _append(r / "index.html", "<script src=https://cdn.example/x.js></script>"),
         "external load <script>"),
        ("remote stylesheet", lambda r: _append(r / "index.html", "<link rel=stylesheet href=//cdn.example/a.css>"),
         "external load <link>"),
        ("remote font", lambda r: _append(r / "style.css", "\n@font-face{src:url(//f.example/a.woff2)}\n"),
         "remote CSS"),
        ("remote font in a style element",
         lambda r: _append(r / "index.html", "<style>@font-face{src:url(https://f.example/a.woff2)}</style>"),
         "remote CSS"),
        ("remote srcset", lambda r: _append(r / "index.html", '<img srcset="//i.example/a.png 2x">'),
         "external load <img>"),
        ("remote base", lambda r: _append(r / "index.html", '<base href="https://b.example/">'),
         "external load <base>"),
        ("remote svg image", lambda r: _append(r / "assets" / "logo.svg", '<image href="https://i.example/a.png"/>'),
         "external load <image>"),
        ("capture input", lambda r: _append(r / "index.html", '<input type="file" capture="user">'),
         "opens the camera or microphone"),
        ("camera delegation", lambda r: _append(r / "index.html", '<iframe allow="camera; microphone"></iframe>'),
         "delegates camera"),
        ("link ping", lambda r: _append(r / "index.html", '<a href="#main" ping="/p">x</a>'), "sends a request"),
        ("meta refresh", lambda r: _append(r / "index.html", '<meta http-equiv="refresh" content="0;url=x">'),
         "refresh"),
        ("protocol-relative script URL", lambda r: _append(r / "app.js", "\nvar u = '//t.example/p';\n"),
         "external URL //t.example"),
        ("webrtc", lambda r: _append(r / "app.js", "\nnew RTCPeerConnection();\n"), "RTCPeerConnection"),
        ("screen capture", lambda r: _append(r / "app.js", "\nmd.getDisplayMedia();\n"), "getDisplayMedia"),
        ("cookie", lambda r: _append(r / "app.js", "\ndocument.cookie = 'a=1';\n"), "document.cookie"),
    ],
)
def test_701_audit_fails_on_injected_regressions(tmp_path: Path, label: str, edit: Any, needle: str) -> None:
    root = _copy_tree(LAB, tmp_path / "lab")
    assert audit_static_tree(root, allow_outbound_anchors=False) == []
    edit(root)
    findings = audit_static_tree(root, allow_outbound_anchors=False)
    assert any(needle in f for f in findings), f"{label}: expected {needle!r} in {findings}"


def test_701_showcase_audit_fails_on_an_injected_external_script(tmp_path: Path) -> None:
    root = _copy_tree(SHOWCASE, tmp_path / "showcase")
    _append(root / "index.html", '<script src="//evil.example/t.js"></script>')
    assert any("external <script>" in f for f in audit_static_tree(root, allow_outbound_anchors=True))


# --------------------------------------------------------------------------------------
# #700 criterion 6: the replay harness adds no daemon feature, OS injection, cloud endpoint,
# hosted input or model weights. The per-file checks above cover what the eval files call;
# these cover what the lab CONTAINS and whether the product reaches into it.
# --------------------------------------------------------------------------------------

LAB_ALLOWED_SUFFIXES = {".js", ".json", ".md", ".html", ".css", ".svg"}


def test_700_the_lab_ships_only_static_web_files_and_no_weights() -> None:
    suffixes = {p.suffix for p in LAB.rglob("*") if p.is_file()}
    unexpected = sorted(suffixes - LAB_ALLOWED_SUFFIXES)
    assert not unexpected, f"examples/hci-hf-lab gained file types beyond static web + JSON: {unexpected}"


def test_700_the_product_does_not_import_or_reference_the_lab() -> None:
    needles = ("hci-hf-lab", "hci_hf_lab", "HciResolver", "HCI_FIXTURES")
    hits = [
        f"{p.relative_to(ROOT)}: {n}"
        for p in (ROOT / "src" / "yazses").rglob("*.py")
        for n in needles
        if n in p.read_text(encoding="utf-8")
    ]
    assert not hits, f"the daemon must not depend on the synthetic replay lab: {hits}"


# --------------------------------------------------------------------------------------
# #701 asset list and CSP preconditions (static; no browser loads a page here)
# --------------------------------------------------------------------------------------


def asset_lines(name: str, root: Path) -> list[str]:
    """The two lines the gate document must carry for a page: what it loads, what it links to."""
    page = _Page((root / "index.html").read_text(encoding="utf-8"))
    loaded = {ref for _, rel, ref in page.loads if rel != "canonical"}
    linked = [ref for _, rel, ref in page.loads if rel == "canonical"] + page.anchors
    hosts = {urlsplit(ref).netloc for ref in linked if _EXTERNAL.match(ref)}
    return [
        f"{name} loads: {', '.join(sorted(loaded)) or 'nothing'}",
        f"{name} links to (not loaded): {', '.join(sorted(hosts)) or 'nothing'}",
    ]


@pytest.mark.parametrize(("name", "tree"), [("hci-hf-lab", LAB), ("showcase", SHOWCASE)])
def test_701_the_gate_document_lists_every_asset_and_linked_host(name: str, tree: Path) -> None:
    gate = GATE_DOC.read_text(encoding="utf-8").splitlines()
    for line in asset_lines(name, tree):
        assert line in gate, f"update the asset list in {GATE_DOC.name}: {line!r}"


@pytest.mark.parametrize(
    "added",
    [
        '<img src="assets/extra.png">',
        '<script src="https://cdn.example/x.js"></script>',
        '<a href="https://tracker.example/">x</a>',
    ],
)
def test_701_a_new_asset_or_host_is_missing_from_the_document(tmp_path: Path, added: str) -> None:
    root = _copy_tree(LAB, tmp_path / "lab")
    _append(root / "index.html", added)
    gate = GATE_DOC.read_text(encoding="utf-8").splitlines()
    assert any(line not in gate for line in asset_lines("hci-hf-lab", root))


def csp_blockers(root: Path) -> list[str]:
    """Markup and style writes that `script-src 'self'; style-src 'self'` would block.

    A source scan of the shipped .html and .js files, not a browser's policy engine.
    """
    found: list[str] = []
    for path in sorted(root.rglob("*")):
        if path.name.endswith(".test.js") or "eval" in path.relative_to(root).parts:
            continue
        if path.suffix == ".html":
            found += [f"{path.name}: {b}" for b in _Page(path.read_text(encoding="utf-8")).csp_blockers]
        elif path.suffix == ".js":
            text = path.read_text(encoding="utf-8")
            writes = ("cssText", 'setAttribute("style"', "setAttribute('style'")
            found += [f"{path.name}: {t}" for t in writes if t in text]
    return found


@pytest.mark.parametrize("tree", [LAB, SHOWCASE])
def test_701_pages_have_nothing_a_self_only_policy_would_block(tree: Path) -> None:
    assert csp_blockers(tree) == []


@pytest.mark.parametrize(
    ("name", "added", "needle"),
    [
        ("index.html", "<script>var a = 1;</script>", "inline <script>"),
        ("index.html", "<style>p{}</style>", "<style> element"),
        ("index.html", '<p style="color:red">x</p>', "style attribute"),
        ("index.html", '<button onclick="go()">x</button>', "onclick handler"),
        ("index.html", '<a href="javascript:go()">x</a>', "javascript: URL"),
        ("app.js", "\nnode.style.cssText = 'left:0';\n", "cssText"),
    ],
)
def test_701_a_csp_blocker_is_reported(tmp_path: Path, name: str, added: str, needle: str) -> None:
    root = _copy_tree(LAB, tmp_path / "lab")
    _append(root / name, added)
    assert any(needle in b for b in csp_blockers(root))


# --------------------------------------------------------------------------------------
# #701 overclaim wording: a short list of phrases, flagged only when not negated.
# It is not a review of claims. A negation earlier in the same sentence (commas do not
# end it) lets a phrase through: the lab's honest text says "not mind-reading".
# --------------------------------------------------------------------------------------

OVERCLAIMS = (
    r"(?<!\bin )\bmind[\s-]*read(?:s|ing|er)?\b",
    r"\bread(?:s|ing)?\s+(?:your\s+|their\s+)?(?:mind|thoughts)\b",
    r"\bclinically[\s-]+(?:validated|proven|tested|approved)\b",
    r"\bFDA[\s-]+(?:approved|cleared)\b",
    r"\bmedical[\s-]+grade\b",
    r"\b\d{1,3}(?:\.\d+)?\s?%\s+(?:accuracy|accurate)\b",
    r"\baccuracy\s+of\s+\d{1,3}(?:\.\d+)?\s?%",
)
_NEGATION = re.compile(r"\b(?:not|no|never|nothing|nor|neither|without|cannot)\b|n't\b", re.I)


def find_overclaims(text: str, *, python: bool = False) -> list[str]:
    if python:  # a wrapped comment is one block of prose, apart from the code around it
        text = re.sub(
            r"(?m)(?:^[ \t]*#.*\n?)+",
            lambda m: "\n\n" + re.sub(r"(?m)^[ \t]*#[ \t]?", "", m[0]) + "\n\n",
            text,
        )
    text = re.sub(r"</?(?:strong|em|b|i|code|span)\b[^>]*>|\*\*", "", text, flags=re.I)
    # A paragraph, list item, table cell or block element ends a clause.
    text = re.sub(r"\n\s*\n|\n\s*(?=[-*#|] )|\||</(?:p|li|h[1-6]|td|div|title)>", ". ", text)
    text = " ".join(html.unescape(text).replace("\u2019", "'").split())
    found = []
    for pattern in OVERCLAIMS:
        for match in re.finditer(pattern, text, re.I):
            clause = re.split(r"[.!?;:]\s|\bbut\b", text[max(0, match.start() - 60) : match.start()])[-1]
            if not _NEGATION.search(clause):
                found.append(match.group(0))
    return found


def _publishable_text_files() -> list[Path]:
    return sorted(
        p
        for tree in (LAB, ROOT / "huggingface")
        for p in tree.rglob("*")
        if p.is_file() and p.suffix in {".md", ".html", ".js", ".py"} and not p.name.endswith(".test.js")
    )


def test_701_publishable_text_makes_no_listed_overclaim() -> None:
    files = _publishable_text_files()
    assert LAB / "index.html" in files and SHOWCASE / "index.html" in files
    hits = {
        p.relative_to(ROOT).as_posix(): found
        for p in files
        if (found := find_overclaims(p.read_text(encoding="utf-8"), python=p.suffix == ".py"))
    }
    assert not hits, f"overclaim wording: {hits}"


@pytest.mark.parametrize(
    "text",
    [
        "This is a mind-reading interface.",
        "The headset reads your thoughts.",
        "A clinically validated switch.",
        "FDA-cleared and ready.",
        "Built on medical grade sensors.",
        "Gaze selection is 98.5% accurate.",
        "It reaches an accuracy of 97 %.",
        "No setup needed.\n\nMind reading for everyone.",
        "- no cloud\n- mind reading",
        "<p>Nothing to install</p><p>It reads your mind</p>",
        "Not a toy, but it reads your mind.",
    ],
)
def test_701_an_overclaim_is_reported(text: str) -> None:
    assert find_overclaims(text), text


@pytest.mark.parametrize(
    "text",
    [
        "coarse activation only; not mind-reading.",
        "coarse activation, never mind-reading,\n  and no medical or diagnostic claim of any kind.",
        "Nothing here reads thoughts or supports a medical claim.",
        "This is <strong>not</strong> a clinically validated device.",
        "It isn't FDA approved.",
        "The counts are not accuracy rates; 21 of 21 match.",
        "Try the accuracy of the same model in a browser.",
        "Keep in mind reading the log helps.",
        "It isn\u2019t FDA approved.",
        "It isn&rsquo;t FDA approved.",
    ],
)
def test_701_honest_wording_is_not_reported(text: str) -> None:
    assert find_overclaims(text) == []


@pytest.mark.parametrize(
    ("text", "reported"),
    [
        ("# This demo is not\n# clinically validated.\n", False),
        ("    # This demo is not\n    # clinically validated.\n", False),
        ("# This demo reads your\n# mind.\n", True),
        ("# Not a toy\n#\n# Clinically validated\n", True),
        ("ok = not ready\n# clinically validated\n", True),
        ("# not yet\nlabel = 'clinically validated'\n", True),
    ],
)
def test_701_a_wrapped_python_comment_is_read_as_one_block(text: str, reported: bool) -> None:
    assert bool(find_overclaims(text, python=True)) is reported


def test_701_a_negation_before_a_comma_lets_a_phrase_through() -> None:
    """A known limit, pinned so the gate document stays true; human review must catch it."""
    assert find_overclaims("No setup, FDA approved.") == []
