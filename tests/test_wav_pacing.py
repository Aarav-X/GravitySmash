import asyncio

import pytest

from freefall.audio.sources import wav_chunks, write_wav


@pytest.mark.parametrize(("rate", "samples", "chunk_ms", "sizes"), [
    (1000, 44, 30, [30, 14]),
    (100, 3, 1, [1, 1, 1]),
])
def test_wav_chunks_pace_the_samples_actually_yielded(tmp_path, monkeypatch, rate, samples, chunk_ms, sizes):
    path = tmp_path / "speech.wav"
    pcm = b"\x00\x20" * samples
    write_wav(path, pcm, rate)
    waits = []

    async def record_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr("freefall.audio.sources.asyncio.sleep", record_sleep)

    async def collect():
        return [chunk async for chunk, hz in wav_chunks(path, chunk_ms=chunk_ms) if hz == rate]

    chunks = asyncio.run(collect())
    assert [len(chunk) // 2 for chunk in chunks] == sizes
    assert b"".join(chunks) == pcm
    assert waits == pytest.approx([size / rate for size in sizes])
