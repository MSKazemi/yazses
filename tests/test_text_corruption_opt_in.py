"""Ordinary dictated text the opt-in transforms must leave alone."""
import pytest

from yazses.autopair.balance import balance_delimiters
from yazses.compute.evaluate import evaluate
from yazses.diacritize.restore import restore_diacritics
from yazses.gec.guard import fix_articles
from yazses.selfrepair.repair import apply_self_repair


@pytest.mark.parametrize("text", ["24/7", "9/11", "12/25/2026", "50/50", "50%", "+1", "+49",
                                  "+1-800"])
def test_compute_leaves_dictated_values(text):
    assert evaluate(text) is None


@pytest.mark.parametrize("text,answer", [("24 divided by 7", "3.42857"), ("7 / 2", "3.5"),
                                         ("15% of 240", "36"), ("200 * 15%", "30")])
def test_compute_still_computes(text, answer):
    assert evaluate(text) == answer


@pytest.mark.parametrize("text", ["a union", "a eulogy", "a usual day", "an x-ray",
                                  "an f-string", "an hourly rate", "Appendix A explains it",
                                  "the Q&A email", "option a\n\nbanana", "a\tbanana"])
def test_grammar_repair_leaves_correct_text(text):
    assert fix_articles(text) == text


def test_grammar_repair_still_repairs():
    assert fix_articles("A apple and a orange") == "An apple and an orange"


@pytest.mark.parametrize("text", ["let me make that clear", "help us make that happen"])
def test_self_repair_leaves_make_that(text):
    assert apply_self_repair(text) == text


@pytest.mark.parametrize("text", ["see www.cafe.com", "open /home/cafe/menu.txt",
                                  "write to cafe@naive.org", "set cafe_menu"])
def test_diacritics_leave_addresses(text):
    assert restore_diacritics(text) == text


def test_diacritics_still_restore_before_punctuation():
    assert restore_diacritics("to the cafe.") == "to the café."


@pytest.mark.parametrize("text", ['a 27" monitor', 'the 12" pipe (new)', 'he said "5"'])
def test_autopair_leaves_inch_marks(text):
    assert balance_delimiters(text) == text
