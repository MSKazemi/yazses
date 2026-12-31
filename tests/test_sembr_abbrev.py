"""Semantic line breaks must not split a sentence at an abbreviation's full stop."""
from __future__ import annotations

import pytest

from yazses.sembr.breaks import semantic_breaks


@pytest.mark.parametrize("text", [
    "Ask Dr. Smith today.",
    "Mr. and Mrs. Jones came.",
    "Prof. The is on leave.",
    "Meet me at 5 p.m. tomorrow.",
    "Call at 9 a.m. Monday.",
    "Use a tool, e.g. Vim or Emacs.",
    "The last one, i.e. The Big One.",
    "Red vs. Blue was fun.",
    "See No. 5 and Fig. 3 on p. 12 today.",
    "It is due Jan. 5 at noon.",
    "J. K. Rowling wrote it.",
    "The U.S. Army is there.",
    "He works at Acme Inc. in Boston.",
    "We walked down St. James Street.",
    "Apples, pears, etc. are fine.",
    "Smith et al. Found nothing.",
    "(Dr. Smith) agreed.",
    "Ends with Dr.",
])
def test_no_break(text):
    assert semantic_breaks(text) == text


@pytest.mark.parametrize("text, expected", [
    ("Come at 5 p.m. The door is open.", "Come at 5 p.m.\nThe door is open."),
    ("We left at 9 a.m. It rained.", "We left at 9 a.m.\nIt rained."),
    ("It ends at 5 p.m. I'll go.", "It ends at 5 p.m.\nI'll go."),
    ("Bring pens, paper, etc. Then sit.", "Bring pens, paper, etc.\nThen sit."),
    ("I live in the U.S. It is big.", "I live in the U.S.\nIt is big."),
    ("The answer is no. Then we left.", "The answer is no.\nThen we left."),
    ("It took 5 ms. Nobody noticed.", "It took 5 ms.\nNobody noticed."),
    ("So do I. Nobody else does.", "So do I.\nNobody else does."),
    ("Is it 5 p.m.? Yes! Go.", "Is it 5 p.m.?\nYes!\nGo."),
    ("Wait... what.", "Wait...\nwhat."),
    ("Ask Dr. Smith. Then call.", "Ask Dr. Smith.\nThen call."),
    ("Hello world. this is fine.", "Hello world.\nthis is fine."),
])
def test_break(text, expected):
    assert semantic_breaks(text) == expected


@pytest.mark.parametrize("language, text", [
    ("de", "Das ist z.B. Berlin."),
    ("de", "Siehe Nr. 4 bzw. Abb. 2 dort."),
    ("de", "Obst usw. Berlin ist weit."),
    ("de", "Zahlen, z. B. Die Eins."),
    ("fr", "Mme. Durand arrive."),
    ("es", "La Sra. García y el Sr. López."),
    ("es", "Frutas, p. ej. la manzana."),
    ("tr", "Elma, armut vb. Meyveler taze."),
    ("tr", "Doç. Kaya geldi."),
    ("ar", "قال د. أحمد ذلك."),
    ("es-ES", "El Sr. López."),
    ("auto", "Ask Dr. Smith."),
    ("", "Ask Dr. Smith."),
])
def test_language_no_break(language, text):
    assert semantic_breaks(text, language=language) == text


def test_language_break():
    out = semantic_breaks("Obst usw. Dann gehen wir.", language="de")
    assert out == "Obst usw.\nDann gehen wir."


def test_abbreviation_at_a_kept_line_break():
    assert semantic_breaks("Ask Dr.\nSmith. Now.") == "Ask Dr.\nSmith.\nNow."
