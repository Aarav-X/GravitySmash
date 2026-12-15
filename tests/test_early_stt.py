"""Early transcription (audio/early.py): transcribe in the pause before push
to talk is released, and use it only when nothing was said after the pause."""

import asyncio

import pytest

from freefall.audio.early import EarlyTranscriber, early_enabled
from freefall.audio.voice import VoicePipeline
from freefall.config import Config
from test_server import HEADER, client, send, until

RATE = 24000


def voiced(ms, rate=RATE):
    # A square wave at about -18 dBFS: speech to any energy check.
    return b"\x00\x10\x00\xf0" * (rate * ms // 1000 // 2)


def quiet(ms, rate=RATE):
    return b"\x00\x00" * (rate * ms // 1000)


class CountingSTT:
    name = "fake:counting"

    def __init__(self, text="search for jev", delay=0.0, fail=False):
        self.text, self.delay, self.fail = text, delay, fail
        self.calls: list[int] = []

    async def transcribe(self, pcm, rate):
        self.calls.append(len(pcm))
        await asyncio.sleep(self.delay)
        if self.fail:
            raise RuntimeError("STT HTTP 500")
        return self.text


def feed_all(early, *chunks):
    audio = bytearray()
    for c in chunks:
        # 20 ms pieces, the way a microphone delivers them.
        for i in range(0, len(c), RATE * 2 // 50):
            piece = c[i : i + RATE * 2 // 50]
            audio.extend(piece)
            early.feed(piece, audio)
    return bytes(audio)


def test_pause_then_release_uses_the_early_transcript():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        speech = voiced(600)
        feed_all(early, speech, quiet(400))
        assert early.stats.started == 1
        assert await early.take() == "search for jev"
        # Transcribed once, as soon as the pause was long enough: the speech
        # and the 250 ms of quiet that showed the pause, not the rest.
        assert len(stt.calls) == 1
        assert len(speech) < stt.calls[0] < len(speech) + len(quiet(400))
        assert early.stats.used == 1

    asyncio.run(run())


def test_speaking_again_after_the_pause_discards_the_early_transcript():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, voiced(600), quiet(300), voiced(400))
        assert early.stats.started == 1 and early.stats.discarded == 1
        assert await early.take() is None

    asyncio.run(run())


def test_a_second_pause_starts_a_new_early_run():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, voiced(500), quiet(300))
        await asyncio.sleep(0.01)  # the first run finishes
        feed_all(early, voiced(400), quiet(300))
        assert early.stats.started == 2
        assert await early.take() == "search for jev"

    asyncio.run(run())


def test_silence_alone_never_starts_a_transcription():
    async def run():
        stt = CountingSTT()
        early = EarlyTranscriber(stt, RATE)
        feed_all(early, quiet(2000))
        assert await early.take() is None
        assert stt.calls == []

    asyncio.run(run())


def test_a_failed_early_run_falls_back_to_the_full_transcription():
    async def run():
        early = EarlyTranscriber(CountingSTT(fail=True), RATE)
        feed_all(early, voiced(500), quiet(300))
        assert await early.take() is None

    asyncio.run(run())


def test_no_event_loop_means_no_early_run():
    early = EarlyTranscriber(CountingSTT(), RATE)
    feed_all(early, voiced(500), quiet(300))
    assert early.stats.started == 0


@pytest.mark.parametrize(
    "stt,mode,expected",
    [
        ("openai:gpt-4o-mini-transcribe", "auto", False),
        ("whisper-local", "auto", True),
        ("whisper:small", "auto", True),
        ("openai:gpt-4o-mini-transcribe", "on", True),
        ("whisper-local", "off", False),
    ],
)
def test_auto_is_on_only_when_speech_stays_on_this_computer(stt, mode, expected):
    assert early_enabled(Config(stt=stt, stt_early=mode)) is expected


def test_an_unknown_setting_is_an_error():
    with pytest.raises(ValueError):
        early_enabled(Config(stt_early="sometimes"))


def test_push_to_talk_is_transcribed_once_when_the_release_comes_after_a_pause(monkeypatch):
    stt = CountingSTT(delay=0.05)
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            for chunk in (voiced(600), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await asyncio.sleep(0.1)  # the early run finishes before the keys are released
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")

    asyncio.run(run())
    assert len(stt.calls) == 1, stt.calls


def test_push_to_talk_that_continues_after_a_pause_is_transcribed_in_full(monkeypatch):
    stt = CountingSTT()
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            s.cfg.stt_early = "on"
            seq = 1
            total = 0
            for chunk in (voiced(500), quiet(300), voiced(400)):
                total += len(chunk)
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")
            return total

    total = asyncio.run(run())
    # The early run, then the whole recording.
    assert len(stt.calls) == 2 and stt.calls[-1] == total, stt.calls


def test_early_transcription_is_off_for_cloud_speech_by_default(monkeypatch):
    stt = CountingSTT()
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        async with client() as (ws, s):
            assert s.cfg.stt_early == "auto"  # stt is fake:search, not local
            seq = 1
            for chunk in (voiced(500), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await ws.send(HEADER.pack(2, 0, seq) + chunk[i : i + 960])
                    seq += 1
            await send(ws, "input.audio.end")
            await until(ws, "task.updated", title="search for jev")

    asyncio.run(run())
    assert len(stt.calls) == 1 and stt.calls[0] == len(voiced(500)) + len(quiet(400))


def test_voice_pipeline_transcribes_the_final_during_the_hangover():
    async def run():
        stt = CountingSTT(delay=0.0)
        finals = []
        pipe = VoicePipeline(stt, None, partial_every_s=60, on_final=finals.append, early=True)

        async def chunks():
            for c in (quiet(200, 16000), voiced(700, 16000), quiet(900, 16000)):
                for i in range(0, len(c), 640):
                    yield c[i : i + 640], 16000
                    await asyncio.sleep(0)

        await pipe.run(chunks())
        return stt, finals

    stt, finals = asyncio.run(run())
    assert finals == ["search for jev"]
    # One run, started in the pause before the VAD's 500 ms hangover closed
    # the utterance; the final did not transcribe again.
    assert len(stt.calls) == 1, stt.calls
