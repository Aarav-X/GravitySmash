import asyncio
from types import SimpleNamespace

import pytest

from freefall import audio
from freefall.cli import _voice_start


def test_voice_startup_propagates_missing_audio_file(tmp_path):
    async def scenario():
        brain = SimpleNamespace()
        args = SimpleNamespace(voice_file=str(tmp_path / "missing.wav"))
        cfg = SimpleNamespace(stt="fake:fixture", partial_every_s=0.3)
        try:
            with pytest.raises(FileNotFoundError, match="missing.wav"):
                await asyncio.wait_for(_voice_start(args, cfg, None, brain, lambda _: None), 0.5)
        finally:
            await asyncio.gather(brain._voice_task, return_exceptions=True)

    asyncio.run(scenario())


def test_cancelling_voice_startup_stops_the_audio_worker(monkeypatch):
    async def scenario():
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def blocked_file(*args, **kwargs):
            try:
                started.set()
                await asyncio.Future()
                yield b"", 16_000
            finally:
                stopped.set()

        monkeypatch.setattr(audio, "wav_chunks", blocked_file)
        brain = SimpleNamespace()
        args = SimpleNamespace(voice_file="fixture.wav")
        cfg = SimpleNamespace(stt="fake:fixture", partial_every_s=0.3)
        startup = asyncio.create_task(_voice_start(args, cfg, None, brain, lambda _: None))
        try:
            await asyncio.wait_for(started.wait(), 1)
            startup.cancel()
            with pytest.raises(asyncio.CancelledError):
                await startup
            assert stopped.is_set()
        finally:
            brain._voice_task.cancel()
            await asyncio.gather(brain._voice_task, return_exceptions=True)

    asyncio.run(scenario())


def test_voice_file_with_failed_transcription_reports_an_error(tmp_path, monkeypatch):
    """Every final STT attempt failing is an outage to report, not silence."""

    async def scenario():
        path = tmp_path / "voiced.wav"
        # 0.5 s of voiced PCM16 at 16 kHz, then 1 s of silence to close the utterance.
        audio.write_wav(path, b"\x00\x20" * 8000 + b"\x00\x00" * 16000, 16_000)

        class BrokenSTT:
            name = "broken"

            async def transcribe(self, pcm, rate):
                raise RuntimeError("STT HTTP 503: upstream unavailable")

        monkeypatch.setattr(audio, "make_stt", lambda spec, cfg: BrokenSTT())
        brain = SimpleNamespace()
        args = SimpleNamespace(voice_file=str(path))
        cfg = SimpleNamespace(stt="openai:whisper-1", partial_every_s=10.0)
        try:
            with pytest.raises(RuntimeError, match="speech recognition failed") as err:
                await asyncio.wait_for(_voice_start(args, cfg, None, brain, lambda _: None), 10)
            assert "503" not in str(err.value)  # the provider raw error is not shown
        finally:
            await asyncio.gather(brain._voice_task, return_exceptions=True)

    asyncio.run(scenario())
