"""Mock service ownership and opt-in local installation checks."""

import asyncio
import os
import time
from unittest.mock import Mock

import pytest

from freefall.assistant import services as svc, spark_environment
from freefall.audio.stt import LocalWhisper


def test_launch_only_what_is_missing(monkeypatch):
    available = {svc.SPARK_PORT}
    monkeypatch.setattr(svc, "listening", available.__contains__)
    spawn = Mock(side_effect=lambda *a, **kw: Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(svc.subprocess, "Popen", spawn)
    warm = Mock()
    monkeypatch.setattr(svc, "start_warmup", warm)
    manager = svc.Supervisor()
    manager.tick()
    manager.tick()
    assert spawn.call_count == 1
    assert "/v1/audio/transcriptions" in spawn.call_args.args[0]
    whisper = manager.children[svc.SPEECH_PORT]
    available.clear()
    manager.tick()
    ssh = manager.children[svc.SPARK_PORT]
    assert spawn.call_count == 2
    command = spawn.call_args.args[0]
    assert command[-1] == "spark" and "BatchMode=yes" in command
    assert "127.0.0.1:8002:127.0.0.1:8002" in command
    ssh.poll.return_value = 1
    manager.tick()
    assert spawn.call_count == 2
    manager.retry.clear()
    manager.tick()
    assert spawn.call_count == 3
    replacement = manager.children[svc.SPARK_PORT]
    manager.close()
    ssh.terminate.assert_not_called()
    warm.assert_called_once_with(whisper)
    replacement.terminate.assert_called_once()
    whisper.terminate.assert_called_once()


def test_speech_config():
    assert spark_environment()["FREEFALL_WHISPER_LOCAL_BASE_URL"] == "http://127.0.0.1:18178/v1"


@pytest.mark.skipif(os.environ.get("FREEFALL_CHECK_SERVICES") != "1", reason="Requires local assistant setup")
def test_installed_whisper():
    if svc.listening(svc.SPEECH_PORT):
        pytest.skip("Whisper port already in use")
    proc = svc.launch()
    try:
        for _ in range(100):
            if svc.listening(svc.SPEECH_PORT):
                break
            time.sleep(0.1)
        assert svc.listening(svc.SPEECH_PORT)
        # The real client sends only generated silence. No microphone or screenshots.
        text = asyncio.run(LocalWhisper("", svc.SPEECH_URL, "en").transcribe(bytes(32000), 16000))
        assert isinstance(text, str)
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
    assert not svc.listening(svc.SPEECH_PORT)


def test_cold_start_connection_retry(monkeypatch):
    import httpx

    attempts = []

    def handler(request):
        assert str(request.url) == svc.SPEECH_URL + "/audio/transcriptions"
        attempts.append(request)
        if len(attempts) == 1:
            raise httpx.ConnectError("warming")
        return httpx.Response(200, json={"text": "open Gmail"})

    local = LocalWhisper("", svc.SPEECH_URL)
    monkeypatch.setattr(local, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert asyncio.run(local.transcribe(bytes(32000), 16000)) == "open Gmail"
    assert len(attempts) == 2


def test_warmup_uses_only_synthetic_silence(monkeypatch):
    from unittest.mock import AsyncMock

    transcribe = AsyncMock(return_value="ignore this")
    monkeypatch.setattr(LocalWhisper, "transcribe", transcribe)
    svc.warm_speech(Mock(poll=Mock(return_value=None)))
    transcribe.assert_awaited_once_with(bytes(32000), 16000)
