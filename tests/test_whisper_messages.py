"""The local Whisper server runs on the machine hosting the brain."""

import sys
from unittest.mock import AsyncMock

import pytest

from freefall.cli import main, serve_notes, voice_check
from freefall.config import Config


@pytest.mark.parametrize(("platform", "device"), [("win32", "this computer"), ("darwin", "this Mac")])
def test_local_whisper_messages_match_the_host(platform, device, monkeypatch):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", "http://127.0.0.1:8178/v1")
    cfg = Config(provider="fake:demo", decider="local", stt="whisper-local", stt_language="es")
    line, fix = voice_check(cfg, probe=AsyncMock(return_value="answers"))
    assert fix is None and f"audio stays on {device}" in line and "Spanish" in line
    assert any(f"audio stays on {device}" in note for note in serve_notes(cfg))


def test_windows_whisper_setup_and_refusal(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", "http://127.0.0.1:8178/v1")
    cfg = Config(provider="fake:demo", decider="local", stt="whisper-local")
    _, start = voice_check(cfg, probe=AsyncMock(return_value="not running"))
    assert "whisper-server --host 127.0.0.1" in start and "Mac" not in start

    monkeypatch.setenv("FREEFALL_WHISPER_LOCAL_BASE_URL", "http://192.0.2.1:8178/v1")
    line, fix = voice_check(cfg)
    notes = " ".join(serve_notes(cfg))
    assert "REFUSED" in line and "refused" in notes
    assert "127.0.0.1" in fix and "Mac" not in line + fix + notes

    monkeypatch.setattr(Config, "api_key", lambda *_: None)
    _, advice = voice_check(Config(stt="openai:example"))
    assert "--stt whisper-local" in advice and "Mac" not in advice
    with pytest.raises(SystemExit) as exit_info:
        main(["run", "--help"])
    assert exit_info.value.code == 0
    # argparse may wrap the model name at the hyphen.
    help_text = "".join(capsys.readouterr().out.split())
    assert "whisper-local" in help_text and "thiscomputer" in help_text and "thisMac" not in help_text
