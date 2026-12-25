from unittest.mock import MagicMock

import pytest

from yazses.config import DisfluencyConfig, ProfilesConfig
from yazses.core.daemon import _TONE_INSTRUCTIONS, Daemon
from yazses.postprocess.profiles import resolve_profile


def test_resolve_profile_match():
    config = ProfilesConfig(app={"*code*": "formal", "*slack*": "casual", "*term*": "verbatim"})

    prof = resolve_profile("VSCode", config)
    assert prof.tone == "formal"

    prof = resolve_profile("slack", config)
    assert prof.tone == "casual"

    prof = resolve_profile("gnome-terminal", config)
    assert prof.tone == "verbatim"


def test_resolve_profile_unknown_app():
    config = ProfilesConfig(app={"*code*": "formal", "*slack*": "casual"})

    prof = resolve_profile("chrome", config)
    assert prof.tone == ""


def test_resolve_profile_empty_config():
    config = ProfilesConfig()

    prof = resolve_profile("chrome", config)
    assert prof.tone == ""


# --- the tone reaches the LLM as an extension, never a replacement ----------------


def _cleaner_daemon(tone: str):
    """A Daemon stub with just enough wiring to observe the prompt `_clean_dictation` builds."""
    daemon = Daemon.__new__(Daemon)
    cleaner = MagicMock()
    cleaner.cleanup.return_value = "out"
    daemon._cleaner = cleaner
    daemon._config = MagicMock()
    daemon._config.filters.disfluency.llm_system_prompt = "BASE RULES."
    Daemon._clean_dictation(daemon, "in", {}, tone)
    return cleaner.cleanup.call_args[0][1]


def test_a_known_tone_extends_the_base_prompt():
    prompt = _cleaner_daemon("casual")
    assert prompt.startswith("BASE RULES.")
    assert _TONE_INSTRUCTIONS["casual"] in prompt


def test_a_non_tone_value_is_used_as_a_complete_custom_prompt():
    """Section 4 of docs/how-to/app-profiles.md — a profile value may *be* the prompt.

    `"*obsidian*" = "Format as a bulleted markdown list..."` is documented to replace
    the system prompt rather than extend it, and nothing pinned that. Replacing is safe
    because `LlmCleaner`'s guards are output-side (`_length_ratio_ok`,
    `_tokens_preserved` compare input to output and never read the prompt), so a custom
    prompt cannot widen what cleanup may do to the user's words.
    """
    custom = "Format as a bulleted markdown list with short actionable items."
    assert _cleaner_daemon(custom) == custom


def test_verbatim_and_default_send_no_custom_prompt():
    assert _cleaner_daemon("verbatim") is None
    assert _cleaner_daemon("default") is None
    assert _cleaner_daemon("") is None


# --- LLM cleanup must not press Return on its own ----------------------------------


@pytest.mark.parametrize(
    ("tone", "base", "said", "model", "typed"),
    [
        # The model added a line: join it, keep the rest of the cleanup.
        ("", None, "run it now", "Run it\nnow.", "Run it now."),
        ("casual", None, "run it now", "Run it\r\n\r\nnow.", "Run it now."),
        ("", "BASE RULES.", "run it now", "Run it\u2028now.", "Run it now."),
        ("", None, "run it now", "Run it\rnow.", "Run it now."),
        ("", None, "run it now\n\n", "Run it\nnow.", "Run it now.\n\n"),
        # The source's own break stays, the added one goes.
        ("", None, "one two\nthree four", "One\ntwo.\nThree\u2029four.",
         "One two.\nThree four."),
        # A prompt that refuses lines does not ask for them.
        ("Tidy this. No line breaks.", None, "milk eggs", "Milk\neggs", "Milk eggs"),
        ("", "Do not add new lines or bullet points.", "milk eggs", "Milk\neggs",
         "Milk eggs"),
        ("Fix it. No paragraphs, lists, or line breaks.", None, "milk eggs", "Milk\neggs",
         "Milk eggs"),
        ("Don't change words, format as a list.", None, "milk eggs", "- milk\n- eggs",
         "- milk\n- eggs"),
        # Lines that were already there (spoken "new line") may stay.
        ("", None, "one\ntwo", "One\nTwo.", "One\nTwo."),
        # The user's own prompt asked for lines.
        ("Format as a bulleted markdown list.", None, "milk eggs", "- milk\n- eggs",
         "- milk\n- eggs"),
        ("", "Put one item per line.", "milk eggs", "milk\neggs", "milk\neggs"),
    ],
)
def test_cleanup_adds_lines_only_when_the_users_prompt_asks(tone, base, said, model, typed):
    daemon = Daemon.__new__(Daemon)
    daemon._cleaner = MagicMock()
    daemon._cleaner.cleanup.return_value = model
    daemon._config = MagicMock()
    daemon._config.filters.disfluency.llm_system_prompt = (
        DisfluencyConfig().llm_system_prompt if base is None else base
    )
    assert Daemon._clean_dictation(daemon, said, {}, tone) == typed
