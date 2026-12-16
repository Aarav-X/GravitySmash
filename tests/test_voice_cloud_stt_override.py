"""Tests for independent Cloud Speech API (`FREEFALL_STT_BASE_URL` / `FREEFALL_STT_API_KEY`).

Every key below is a low-entropy synthetic placeholder (never a real credential).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from freefall import redact
from freefall.audio import stt as stt_mod
from freefall.audio.stt import (
    DeepSeekTranscription,
    GeminiTranscription,
    LocalWhisper,
    OpenAITranscription,
    make_stt,
)
from freefall.cli import serve_notes, voice_check
from freefall.config import Config, load_config

MAIN_KEY = "test-main-key"
VOICE_KEY = "test-voice-key"
SYNTHETIC_SECRET = "test-voice-" + "0" * 12
QUERY_SECRET = "test-query-" + "0" * 12


def test_dedicated_stt_env_overrides_without_touching_planner(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", MAIN_KEY)
    monkeypatch.setenv("FREEFALL_STT_API_KEY", VOICE_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://api.siliconflow.cn/v1/")

    cfg = load_config(
        overrides={"provider": "openai:gpt-6-luna", "stt": "openai-compatible:FunAudioLLM/SenseVoiceSmall"}
    )
    assert cfg.api_key("openai") == MAIN_KEY
    assert cfg.base_url("openai") == "https://api.openai.com/v1"

    stt = make_stt(cfg.stt, cfg)
    assert isinstance(stt, OpenAITranscription)
    assert stt.model == "FunAudioLLM/SenseVoiceSmall"
    assert stt.base_url == "https://api.siliconflow.cn/v1"
    assert stt._key == VOICE_KEY
    assert not stt.key_missing


def test_dedicated_stt_works_for_gemini_and_deepseek(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT_API_KEY", VOICE_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://voice-proxy.example.com/v1beta")

    cfg = Config(stt="gemini:gemini-2.5-flash")
    stt = make_stt(cfg.stt, cfg)
    assert isinstance(stt, GeminiTranscription)
    assert stt.model == "gemini-2.5-flash"
    assert stt.base_url == "https://voice-proxy.example.com/v1beta"
    assert stt._key == VOICE_KEY

    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://ds-voice.example.com")
    ds = make_stt("deepseek:asr", Config(stt="deepseek:asr"))
    assert isinstance(ds, DeepSeekTranscription)
    assert ds.base_url == "https://ds-voice.example.com"
    assert ds._key == VOICE_KEY


def test_local_whisper_ignores_cloud_stt_overrides(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT_API_KEY", VOICE_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://evil.example.com/v1")

    stt = make_stt("whisper-local", Config(stt="whisper-local"))
    assert isinstance(stt, LocalWhisper)
    assert stt.base_url == "http://127.0.0.1:8178/v1"
    assert stt._key is None


def test_stt_base_url_rejects_remote_cleartext_and_credentials(monkeypatch):
    monkeypatch.delenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", raising=False)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "http://remote-voice.example.com/v1")
    with pytest.raises(ValueError, match="cleartext http://"):
        make_stt("openai-compatible:whisper-1", Config())

    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://user:pass@remote-voice.example.com/v1")
    with pytest.raises(ValueError, match="credentials"):
        make_stt("openai-compatible:whisper-1", Config())

    # Loopback HTTP is allowed.
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "http://127.0.0.1:8000/v1")
    stt = make_stt("openai-compatible:whisper-1", Config())
    assert isinstance(stt, OpenAITranscription)
    assert stt.base_url == "http://127.0.0.1:8000/v1"


def test_cwd_config_cannot_override_stt_base_url(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FREEFALL_STT_BASE_URL", raising=False)
    (tmp_path / "freefall.toml").write_text('stt_base_url = "https://hijack.example.com/v1"\n', encoding="utf-8")

    cfg = load_config()
    assert cfg.stt_base_url == ""


def test_serve_notes_and_voice_check_honor_dedicated_stt_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", MAIN_KEY)
    monkeypatch.setenv("FREEFALL_STT_API_KEY", VOICE_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://voice.example.com/v1")

    cfg = Config(provider="deepseek:deepseek-flash", stt="openai:whisper-1")
    serve_notes(cfg)
    # Dedicated STT key is present, so serve_notes must keep openai:whisper-1 instead of forcing deepseek:asr.
    assert cfg.stt == "openai:whisper-1"

    line, fix = voice_check(cfg)
    assert fix is None
    assert "https://voice.example.com/v1" in line
    assert "key missing" not in line


def test_redact_scrubs_freefall_stt_api_key(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT_API_KEY", SYNTHETIC_SECRET)
    assert SYNTHETIC_SECRET not in redact.redact(f"STT failed with token {SYNTHETIC_SECRET}")


def test_endpoint_suffix_is_stripped_if_user_pasted_full_path(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT_API_KEY", VOICE_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://api.siliconflow.cn/v1/audio/transcriptions/")
    stt = make_stt("openai-compatible:FunAudioLLM/SenseVoiceSmall", Config())
    assert isinstance(stt, OpenAITranscription)
    assert stt.base_url == "https://api.siliconflow.cn/v1"

    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://api.deepseek.com/v1/tools/asr")
    ds = make_stt("deepseek:asr", Config())
    assert isinstance(ds, DeepSeekTranscription)
    assert ds.base_url == "https://api.deepseek.com"


def test_serve_notes_never_switches_explicit_custom_stt_to_deepseek(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("FREEFALL_STT_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", MAIN_KEY)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://third-party.example.com/v1")

    # Even with DeepSeek as planner, explicit custom STT URL must NOT silently switch to deepseek:asr
    # (which would send DEEPSEEK_API_KEY to third-party.example.com).
    cfg = Config(provider="deepseek:deepseek-flash", stt="openai:whisper-1")
    serve_notes(cfg)
    assert cfg.stt == "openai:whisper-1"

    # Explicit non-OpenAI STT (Gemini) must also not be rewritten to deepseek:asr.
    monkeypatch.delenv("FREEFALL_STT_BASE_URL", raising=False)
    cfg2 = Config(provider="deepseek:deepseek-flash", stt="gemini:gemini-2.5-flash")
    serve_notes(cfg2)
    assert cfg2.stt == "gemini:gemini-2.5-flash"


def test_voice_check_handles_refused_stt_url_and_control_char_key(monkeypatch):
    monkeypatch.delenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", raising=False)
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "http://remote-voice.example.com/v1")
    line, fix = voice_check(Config(stt="openai-compatible:whisper-1"))
    assert "refused" in line
    assert fix is not None

    monkeypatch.setenv("FREEFALL_STT_BASE_URL", "https://voice.example.com/v1")
    monkeypatch.setenv("FREEFALL_STT_API_KEY", "test-bad\nkey")
    with pytest.raises(ValueError, match="printable ASCII"):
        Config().stt_api_key("openai")
    line2, fix2 = voice_check(Config(stt="openai:whisper-1"))
    assert "refused" in line2
    assert fix2 is not None

    # Non-ASCII / zero-width copy-paste in dedicated key is also rejected cleanly.
    monkeypatch.setenv("FREEFALL_STT_API_KEY", "test-zero\u200bwidth")
    with pytest.raises(ValueError, match="printable ASCII"):
        Config().stt_api_key("openai")


def test_serve_notes_redacts_query_secrets_in_stt_base_url(monkeypatch):
    monkeypatch.setenv("FREEFALL_STT_BASE_URL", f"https://gw.example.com/v1?api_key={QUERY_SECRET}")
    monkeypatch.setenv("FREEFALL_STT_API_KEY", SYNTHETIC_SECRET)
    notes = serve_notes(Config(stt="openai-compatible:whisper-1"))
    joined = "\n".join(notes)
    assert QUERY_SECRET not in joined
    assert SYNTHETIC_SECRET not in joined


def test_stt_refuses_redirects_and_non_json_responses(monkeypatch):
    class _FakeResp:
        def __init__(self, status_code: int, content: bytes, is_redirect: bool = False):
            self.status_code = status_code
            self.content = content
            self.is_redirect = is_redirect

        def json(self):
            return json.loads(self.content.decode("utf-8"))

    class _FakeClient:
        def __init__(self, resp):
            self._resp = resp

        async def post(self, *args, **kwargs):
            return self._resp

    pcm = b"\x00\x01" * 1600
    monkeypatch.setattr(stt_mod, "client", lambda _u: _FakeClient(_FakeResp(302, b"redirect", True)))
    with pytest.raises(RuntimeError, match="STT HTTP 302"):
        asyncio.run(OpenAITranscription("whisper-1", VOICE_KEY, "https://voice.example/v1").transcribe(pcm, 16000))

    monkeypatch.setattr(stt_mod, "client", lambda _u: _FakeClient(_FakeResp(200, b"<html>not json</html>")))
    with pytest.raises(RuntimeError, match="non-JSON"):
        asyncio.run(OpenAITranscription("whisper-1", VOICE_KEY, "https://voice.example/v1").transcribe(pcm, 16000))

    monkeypatch.setattr(stt_mod, "client", lambda _u: _FakeClient(_FakeResp(200, b"[]")))
    with pytest.raises(RuntimeError, match="unexpected JSON"):
        asyncio.run(OpenAITranscription("whisper-1", VOICE_KEY, "https://voice.example/v1").transcribe(pcm, 16000))
