"""Talking under the voice detector's level is named, not met with silence."""

import array
import asyncio
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall import audio, cli
from freefall.audio import EnergyVAD, FaintSpeech
from freefall.config import Config

RATE = 16_000
CHUNK = RATE * 30 // 1000
ROOM_DB = -52.0  # a laptop microphone in an ordinary room


def sound(seconds, talk_db=None, on_s=0.24, off_s=0.12, seed=1):
    """Room noise, with syllable-like bursts at `talk_db` on top."""
    rnd = random.Random(seed)
    room = 32768 * 10 ** (ROOM_DB / 20)
    talk = 0.0 if talk_db is None else 32768 * 10 ** (talk_db / 20)
    period, on = round((on_s + off_s) * RATE), round(on_s * RATE)
    return array.array(
        "h",
        (
            round(rnd.gauss(0, room) + (rnd.gauss(0, talk) if i % period < on else 0))
            for i in range(int(seconds * RATE))
        ),
    ).tobytes()


def chunks(pcm):
    return [pcm[i : i + CHUNK * 2] for i in range(0, len(pcm), CHUNK * 2)]


def test_quiet_talking_is_noticed_although_the_vad_never_opens():
    vad, faint = EnergyVAD(rate=RATE), FaintSpeech()
    pcm = chunks(sound(3) + sound(6, talk_db=-43))  # the VAD learns the room first
    assert not [e for c in pcm for e in vad.feed(c)]
    assert any(faint.feed(c, RATE) for c in pcm)


@pytest.mark.parametrize(
    "pcm",
    [sound(10), sound(10, talk_db=-30, on_s=0.03, off_s=0.1), bytes(RATE * 2 * 10)],
    ids=["room-noise", "key-clicks", "digital-silence"],
)
def test_a_quiet_room_is_not_talking(pcm):
    faint = FaintSpeech()
    assert not any(faint.feed(c, RATE) for c in chunks(pcm))


def test_reset_forgets_what_was_heard_and_empty_chunks_are_ignored():
    faint = FaintSpeech()
    half = chunks(sound(3.5, talk_db=-43))
    assert not any(faint.feed(c, RATE) for c in half)
    faint.reset()
    assert not faint.feed(b"", RATE)
    assert not any(faint.feed(c, RATE) for c in half)


@pytest.mark.parametrize("talk_db, expected", [(-43, 1), (None, 0)], ids=["quiet-talking", "room-noise"])
def test_live_mic_says_once_that_talking_is_too_quiet_and_keeps_listening(monkeypatch, talk_db, expected):
    log, finals = [], []

    async def mic():
        for c in chunks(sound(3) + sound(10, talk_db=talk_db)):
            yield c, RATE
        yield b"\x00\x20" * 4800, RATE  # then the same person speaks up
        yield bytes(16000), RATE
        await asyncio.Future()  # a microphone has no end of file

    async def run():
        transcribe = AsyncMock(return_value="open notes")
        monkeypatch.setattr(audio, "mic_chunks", mic)
        monkeypatch.setattr(audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=transcribe))
        brain = SimpleNamespace(add_utterance=finals.append)
        try:
            args = SimpleNamespace(voice_file=None)
            assert await cli._voice_start(args, Config(stt="fake"), None, brain, log.append) == "open notes"
        finally:
            brain._voice_task.cancel()
            await asyncio.gather(brain._voice_task, return_exceptions=True)
        transcribe.assert_awaited_once()  # the quiet talking was never sent anywhere

    asyncio.run(asyncio.wait_for(run(), 20))
    hints = [line for line in log if "too quiet" in line]
    assert len(hints) == expected
    assert all("Still listening" in line for line in hints)
