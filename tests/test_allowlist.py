import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config, is_spec_allowed, load_config
from freefall.server.session import Session


def test_is_spec_allowed_default_and_prefixes():
    assert is_spec_allowed("ollama:qwen3-vl:8b", "ollama:qwen3-vl:8b", []) is True
    assert is_spec_allowed("openai:gpt-4o", "ollama:qwen3-vl:8b", []) is False
    assert is_spec_allowed("ollama:llava", "fake:demo", ["ollama:", "fake:"]) is True
    assert is_spec_allowed("openai:gpt-4o", "fake:demo", ["ollama:", "fake:"]) is False
    assert is_spec_allowed("openai:gpt-4o", "fake:demo", ["*"]) is True


def test_env_allowlists_and_cwd_untrusted(tmp_path, monkeypatch):
    cwd_toml = tmp_path / "freefall.toml"
    cwd_toml.write_text('allowed_providers = ["*"]\nallowed_deciders = ["*"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    cfg = load_config()
    assert cfg.allowed_providers == []
    assert cfg.allowed_deciders == []

    monkeypatch.setenv("FREEFALL_ALLOWED_PROVIDERS", "ollama:, fake:")
    monkeypatch.setenv("FREEFALL_ALLOWED_DECIDERS", "local")
    cfg = load_config()
    assert is_spec_allowed("ollama:llava", "other", cfg.allowed_providers) is True
    assert is_spec_allowed("fake:demo", "other", cfg.allowed_providers) is True
    assert cfg.allowed_deciders == ["local"]


def test_run_task_rejects_disallowed_provider_and_decider(capsys):
    async def run():
        s = Session(Config(provider="fake:demo", decider="local"))
        s.local = False
        s.mode = "dry-run"
        try:
            with pytest.raises(ValueError, match="allowed_providers"):
                await s.call("run_task", text="hi", provider="openai:gpt-4o")
            assert s.job is None

            with pytest.raises(ValueError, match="allowed_deciders"):
                await s.call("run_task", text="hi", decider="jev")
            assert s.job is None
        finally:
            await s.close()

    asyncio.run(run())
    err = capsys.readouterr().err
    assert "allowed_providers" in err
    assert "allowed_deciders" in err


def test_run_task_allows_matching_prefix():
    async def run():
        s = Session(
            Config(
                provider="fake:demo",
                decider="local",
                allowed_providers=["fake:"],
                allowed_deciders=["local"],
            )
        )
        s.local = False
        s.mode = "dry-run"
        try:
            res = await s.call("run_task", text="hi", provider="fake:demo", decider="local")
            assert "task_id" in res
        finally:
            await s.close()

    asyncio.run(run())


def test_live_start_rejects_disallowed_provider(capsys):
    async def run():
        s = Session(Config(live_provider="fake:live", stt="whisper-local"))
        s.emit = AsyncMock()
        try:
            await s.receive(json.dumps({"type": "live.start", "data": {"provider": "gemini-live:gemini-4-live"}}))
            assert s.live is None
            event = s.emit.await_args
            assert event.args == ("live.state",)
            assert event.kwargs["on"] is False
            assert "allowed_providers" in event.kwargs["error"]
        finally:
            await s.close()

    asyncio.run(run())
    assert "allowed_providers" in capsys.readouterr().err
