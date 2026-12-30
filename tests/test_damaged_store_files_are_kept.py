"""Writing to a store must not destroy a file that could not be read."""
import pytest

from yazses import cli
from yazses.acronyms import store as acronyms
from yazses.cliphistory import store as cliphistory
from yazses.outline import store as outline
from yazses.outline.tree import OutlineItem
from yazses.srscap import store as srscap
from yazses.srscap.cards import Card
from yazses.wordgoal import store as wordgoal

_WRITES = [
    lambda p: acronyms.add_entry(p, "API", "x"),
    lambda p: cliphistory.add_item(p, "new"),
    lambda p: outline.save_outline(p, {"items": [OutlineItem("new", 0, False)], "cursor": 0}),
    lambda p: srscap.add_card(p, Card(front="f", back="b", cloze="c")),
    lambda p: wordgoal.save_state(p, count=1, goal=2),
]


@pytest.mark.parametrize("write", _WRITES)
def test_unreadable_file_is_copied_before_the_write(tmp_path, write):
    path = tmp_path / "store.json"
    path.write_bytes(b"{broken, but the user's data")
    write(path)
    write(path)
    assert (tmp_path / "store.json.damaged").read_bytes() == b"{broken, but the user's data"
    assert len(list(tmp_path.glob("*.damaged*"))) == 1


def test_byte_order_mark_does_not_lose_entries(tmp_path):
    path = tmp_path / "acronyms.json"
    path.write_bytes(b'\xef\xbb\xbf{"CPU": "y"}')
    assert set(acronyms.add_entry(path, "API", "x")) == {"API", "CPU"}
    assert not list(tmp_path.glob("*.damaged*"))


@pytest.mark.parametrize("op", ["indent", "promote"])
def test_outline_edit_that_adds_nothing_leaves_an_unreadable_file(tmp_path, monkeypatch, op):
    path = tmp_path / "outline.json"
    path.write_bytes(b"{broken")
    monkeypatch.setattr(cli, "_outline_path", lambda: path)
    cli._outline_apply_and_render(op)
    assert path.read_bytes() == b"{broken"
