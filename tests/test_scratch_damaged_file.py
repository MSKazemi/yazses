"""A damaged scratch file must not stop notes being read, added or cleared."""
import pytest

from yazses.recall.scratch import ScratchPad


@pytest.mark.parametrize("bad", [b"5\n", b"\xff\n", b'{"ts": 1, "te'])
def test_damaged_line_does_not_block_add_list_clear(tmp_path, bad):
    path = tmp_path / "scratch.jsonl"
    path.write_bytes(b'{"ts": 1, "text": "old"}\n' + bad)
    pad = ScratchPad(path)
    pad.add("new", 2.0)
    assert [n.text for n in pad.list()] == ["old", "new"]
    assert pad.clear() == 2
    assert not path.exists()
