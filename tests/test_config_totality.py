"""Random-input findings on the config loader and writers."""
from __future__ import annotations

import pytest

from yazses import tomlio
from yazses.config import load_config_checked
from yazses.system.configedit import set_config_key, set_config_table_array

#: Hex gets past the interpreter's limit on the digits of a decimal integer.
HUGE_HEX = "0x" + "f" * 5000


def _load(tmp_path, text):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return load_config_checked(path)


def test_a_sub_table_that_is_not_a_table_is_defaulted_and_reported(tmp_path):
    loaded = _load(tmp_path, "[filters]\ndisfluency = 5\n")
    assert loaded.config.filters.disfluency.llm_enabled is False
    assert any("filters.disfluency" in str(p) for p in loaded.problems)


def test_an_unrequested_preset_is_not_reported_as_refused(tmp_path):
    loaded = _load(tmp_path, "[cmdsafety]\nenabled = false\n")
    assert loaded.problems == []


@pytest.mark.parametrize(
    "line",
    [
        "[audio]\ndevice_poll_interval_s = 1" + "0" * 400,  # float(): OverflowError
        f"[stt]\nmodel = {HUGE_HEX}0",  # str(): ValueError
        f"[gesture]\nhold_ms = -{10**400}",
        f"[injection]\ntype_delay_ms = {HUGE_HEX}",
        f"[handsfree]\nenabled = true\n[cmdsafety]\nenabled = {HUGE_HEX}",
    ],
)
def test_an_integer_outside_64_bits_does_not_raise(tmp_path, line):
    loaded = _load(tmp_path, line + "\n")
    assert all(str(problem) for problem in loaded.problems)


def test_a_huge_integer_costs_only_its_own_key(tmp_path):
    loaded = _load(tmp_path, f'[audio]\ndevice_poll_interval_s = {HUGE_HEX}\n[stt]\nmodel = "small"\n')
    assert loaded.config.stt.model == "small"
    assert [(p.section, p.key) for p in loaded.problems] == [("audio", "device_poll_interval_s")]


def test_the_largest_toml_integer_is_still_an_integer():
    assert tomlio.loads("x = 9223372036854775807")["x"] == 2**63 - 1


def test_an_enum_written_in_another_case_reaches_the_consumer_as_documented(tmp_path):
    loaded = _load(tmp_path, '[redaction]\nmode = "Mask"\n[injection]\ntarget_guard = " OFF "\n')
    assert loaded.config.redaction.mode == "mask"
    assert loaded.config.injection.target_guard == "off"


@pytest.mark.parametrize("value", ["5", '"x"', "[1]", "true"])
def test_snippet_entries_that_are_not_a_table_fall_back(tmp_path, value):
    loaded = _load(tmp_path, f"[snippets]\nentries = {value}\n")
    assert loaded.config.snippets.entries == {}
    assert loaded.problems


def test_a_text_table_keeps_its_good_entries(tmp_path):
    loaded = _load(tmp_path, '[snippets.entries]\nsig = 5\na.b = "x"\nok = "y"\n')
    assert loaded.config.snippets.entries == {"sig": "5", "ok": "y"}
    assert len(loaded.problems) == 2


def test_the_comment_on_an_edited_line_is_kept(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[hotkey]\nkey = "a#b"  # hold this one\n', encoding="utf-8")
    set_config_key(path, "hotkey", "key", "f9")
    assert path.read_text(encoding="utf-8") == '[hotkey]\nkey = "f9"  # hold this one\n'


@pytest.mark.parametrize(
    "old",
    [
        '[[ facegesture.switches ]]\ngesture = "nod"\n',
        '[["facegesture".switches]]\ngesture = "nod"\n',
        '[[facegesture.switches]]\ngesture = "nod"\nnote = [\n  "a",\n]\n',
    ],
)
def test_replacing_a_table_array_removes_every_old_entry(tmp_path, old):
    path = tmp_path / "config.toml"
    path.write_text(old + '[stt]\nmodel = "x"\n', encoding="utf-8")
    set_config_table_array(path, "facegesture.switches", [[("gesture", "jaw_open")]])
    data = tomlio.read(path)
    assert data["facegesture"]["switches"] == [{"gesture": "jaw_open"}]
    assert data["stt"] == {"model": "x"}


def test_a_header_inside_a_multi_line_string_is_left_alone(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('[x]\nnote = """\n[[facegesture.switches]]\ny = 1\n"""\n', encoding="utf-8")
    set_config_table_array(path, "facegesture.switches", [[("gesture", "jaw_open")]])
    assert tomlio.read(path)["x"]["note"] == "[[facegesture.switches]]\ny = 1\n"
