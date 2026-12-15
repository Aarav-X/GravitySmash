from freefall.audio.vad import EnergyVAD


def test_flush_ends_an_utterance_without_carrying_its_audio_to_the_next():
    vad = EnergyVAD(rate=1000, start_ms=30)
    first = b"\x00\x20" * 30
    second = b"\x00\x30" * 10
    start, = vad.feed(first)
    assert start.kind == "start"
    end, = vad.flush()
    assert end.pcm == first

    assert vad.feed(second) == []
    assert vad.feed(second) == []
    start, = vad.feed(second)
    assert start.kind == "start"
    end, = vad.flush()
    assert end.pcm == second * 3
