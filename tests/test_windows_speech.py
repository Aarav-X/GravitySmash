import asyncio

import pytest

from freefall.audio.stt import make_stt, voice_stays_local
from freefall.audio.windows_speech import WindowsSpeech
from freefall.config import Config


def test_windows_dictation_is_local_and_keyless():
    cfg = Config(stt="windows-speech:en-US")
    assert voice_stays_local(cfg)
    recognizer = make_stt(cfg.stt, cfg)
    assert isinstance(recognizer, WindowsSpeech)
    assert recognizer.culture == "en-US"
    assert recognizer.key_missing is False


def test_invalid_or_long_pcm_is_rejected_before_a_process_starts():
    stt = WindowsSpeech()
    for pcm, rate in [(b"x", 16000), (b"xx", 0), (b"xx" * 61, 1)]:
        with pytest.raises(ValueError):
            asyncio.run(stt.transcribe(pcm, rate))
    assert asyncio.run(stt.transcribe(b"", 16000)) == ""


def test_audio_uses_stdin_not_arguments_and_failure_does_not_echo_it(monkeypatch):
    import freefall.audio.windows_speech as mod

    class Process:
        returncode = 0

        async def communicate(self, wav):
            assert wav.startswith(b"RIFF") and b"WAVE" in wav[:16]
            return b"test transcript", b""

    async def create(*args, **kwargs):
        assert args == ("dictation.exe", "en-US")
        assert kwargs["stdin"] == asyncio.subprocess.PIPE
        return Process()

    monkeypatch.setattr(mod, "helper_path", lambda: "dictation.exe")
    monkeypatch.setattr(mod.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(mod.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    assert asyncio.run(WindowsSpeech().transcribe(b"\0\0" * 160, 16000)) == "test transcript"


def test_cancelled_dictation_kills_its_helper(monkeypatch):
    import freefall.audio.windows_speech as mod

    class Process:
        returncode = None
        killed = False

        async def communicate(self, _wav):
            raise asyncio.CancelledError

        def kill(self):
            self.killed = True

        async def wait(self):
            self.returncode = -1

    process = Process()

    async def create(*_args, **_kwargs):
        return process

    monkeypatch.setattr(mod, "helper_path", lambda: "dictation.exe")
    monkeypatch.setattr(mod.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(mod.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(WindowsSpeech().transcribe(b"\0\0" * 160, 16000))
    assert process.killed
