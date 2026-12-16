import pytest

from freefall.audio.vad import EnergyVAD

SPEECH = b"\x00\x20" * 10


def test_partial_sample_cannot_shift_the_rest_of_the_utterance():
    vad = EnergyVAD(rate=1000, start_ms=10)
    vad.feed(SPEECH)
    with pytest.raises(ValueError, match="whole samples"):
        vad.feed(SPEECH + b"x")
    (end,) = vad.flush()
    assert end.pcm == SPEECH and end.t == 0.01
