"""One truncated clip must not stop the re-transcription of the others."""
import numpy as np

from yazses.learning.analysis import retranscribe
from yazses.learning.capture import open_store


def test_truncated_clip_is_skipped(tmp_path):
    store = open_store(tmp_path)
    try:
        for _ in range(2):
            store.add_event({"raw_text": "a"}, np.zeros(1600, dtype="float32"))
        clip = tmp_path / "clips" / "1.wav.enc"
        clip.write_bytes(clip.read_bytes()[:20])
        assert retranscribe(store, lambda audio, rate: "b") == 1
        assert [e.retx_text for e in store.events()] == ["", "b"]
    finally:
        store.close()
