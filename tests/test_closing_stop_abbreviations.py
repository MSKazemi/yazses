"""Dropping the decoder's closing full stop must not cut an abbreviation short."""
import pytest

from yazses.findreplace.parse import parse_replace_command
from yazses.tablecsv.entry import parse_row


@pytest.mark.parametrize(
    ("command", "replacement"),
    [
        ("replace eg with e.g.", "e.g."),
        ("replace US with U.S.", "U.S."),
        ("replace x with etc.", "etc."),
        ("replace Dr with Dr.", "Dr."),
        ("replace cat with dog.", "dog"),
        ("replace hello with Hello.", "Hello"),
    ],
)
def test_replacement_keeps_only_the_stop_that_belongs_to_it(command, replacement):
    assert parse_replace_command(command).replace == replacement


@pytest.mark.parametrize(
    ("row", "last"),
    [
        ("row: Washington, D.C.", "D.C."),
        ("row: Acme, Inc.", "Inc."),
        ("row: Ada, London.", "London"),
        ("row: Ada, Zinc.", "Zinc"),
    ],
)
def test_last_cell_keeps_an_abbreviation(row, last):
    assert parse_row(row)[-1] == last
