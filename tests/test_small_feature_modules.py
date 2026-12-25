"""Defects in the small spoken-feature cores, found by reading them."""
from __future__ import annotations

import runpy
from pathlib import Path

from yazses.cite.library import Entry, format_citation
from yazses.diagramvox.graph import parse_graph_utterance
from yazses.gec.guard import fix_articles
from yazses.markup.render import spoken_to_markup
from yazses.reflow.outline import reflow
from yazses.shellpipe.build import render_pipeline
from yazses.snippets.expand import expand_snippet
from yazses.spelling.nato import spell_parse
from yazses.spokenregex.build import nl_to_regex
from yazses.tablecsv.entry import parse_row, rows_to_delimited


def test_reflow_markers_are_whole_words():
    for said in ("Likewise the tray works", "Errors happen often", "Some people agree",
                 "Umbrellas are useful", "Actions speak loudly"):
        assert reflow(said) == f"- {said}"


def test_reflow_to_download_is_not_an_action_item():
    assert reflow("I want to download it") == "- I want to download it"


def test_spell_keeps_punctuated_words_and_x_ray():
    assert spell_parse("alpha, bravo, charlie") == "abc"
    assert spell_parse("X-ray yankee") == "xy"


def test_regex_with_punctuation_and_numerals():
    assert nl_to_regex("3 digits, dash, four digits") == r"\d{3}-\d{4}"


def test_snippet_trigger_in_any_script():
    assert expand_snippet("insert امضا", {"امضا": "x"}) == "x"
    assert expand_snippet("café", {"café": "y"}) == "y"


def test_diagram_node_ids_and_quoting():
    mermaid = parse_graph_utterance("کار goes to راه").to_mermaid()
    assert "کار[کار] --> راه[راه]" in mermaid
    assert "end_[end]" in parse_graph_utterance("start goes to end").to_mermaid()
    assert r'"say \"hi\""' in parse_graph_utterance('a goes to say "hi"').to_dot()


def test_grep_pattern_keeps_its_case():
    assert render_pipeline(["Grep for ERROR"]) == "grep ERROR"


def test_thousands_separator_is_not_a_split():
    assert spoken_to_markup("bullet list raise 1,000 dollars, ship") == (
        "- raise 1,000 dollars\n- ship"
    )
    assert parse_row("row: Ada, 1,000, and London") == ["Ada", "1,000", "London"]


def test_one_author_with_a_three_word_surname_is_not_et_al():
    entry = Entry(key="k", authors="van der Berg, Jan", year="2020")
    assert "et al." not in format_citation(entry, "apa")


def test_article_fix_leaves_labels_alone():
    for said in ("plan A is ready", "between a and b"):
        assert fix_articles(said) == said
    assert fix_articles("a apple") == "an apple"


def test_faq_plain_text_keeps_underscores_and_drops_fences():
    hook = Path(__file__).resolve().parent.parent / "hooks" / "faq_schema.py"
    plain = runpy.run_path(str(hook))["_to_plain_text"]
    assert plain("Set `max_record_seconds` in _audio_.") == "Set max_record_seconds in audio."
    assert plain("Run:\n\n```sh\nyazses start\n```\n\n**Done**.") == "Run: Done."


def test_reflow_hyphenated_words_and_plural_action_markers():
    assert reflow("Like-minded people agree") == "- Like-minded people agree"
    assert reflow("Action items: send the report") == "- [ ] send the report"
    assert reflow("Here are my todos") == "- [ ] Here are my todos"


def test_snippet_triggers_differing_only_in_vowel_signs():
    entries = {"की": "one", "का": "two"}
    assert expand_snippet("की", entries) == "one"
    assert expand_snippet("का", entries) == "two"


def test_thousands_cell_is_quoted_and_indian_grouping_kept():
    assert rows_to_delimited("Ada, 1,000") == ['Ada,"1,000"']
    assert parse_row("Ada, 1,00,000") == ["Ada", "1,00,000"]
