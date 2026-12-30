"""Text tripwires for two Android build protections; this suite cannot run Gradle."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ANDROID = Path(__file__).resolve().parent.parent / "android"


@pytest.mark.parametrize("group", ["com.google.android.gms", "com.google.firebase"])
def test_the_whole_google_group_is_a_banned_dependency(group: str) -> None:
    text = (ANDROID / "gradle/privacy.gradle.kts").read_text(encoding="utf-8")
    banned = text.split("val bannedArtefacts = listOf(", 1)[1].split("\n)", 1)[0]
    assert f'"{group}"' in banned


def test_the_wrapper_pins_the_distribution_checksum() -> None:
    text = (ANDROID / "gradle/wrapper/gradle-wrapper.properties").read_text(encoding="utf-8")
    assert re.search(r"^distributionSha256Sum=[0-9a-f]{64}$", text, re.MULTILINE)
