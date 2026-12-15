"""Windows has no Background mode; a missing key is a structured error."""

import asyncio
import sys

import pytest

from test_firstrun import _session

from freefall.config import Config
from freefall.server.dispatch import MissingKey
from freefall.winapp.session_client import WinAppConfig, available_modes


def test_windows_has_no_background_mode(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert "background" not in available_modes()
    cfg = WinAppConfig(mode="background")
    assert cfg.mode == "dry-run" and "background" not in cfg.modes
    monkeypatch.setattr(sys, "platform", "darwin")
    assert "background" in available_modes()


def test_missing_key_is_a_structured_error(monkeypatch):
    for n in ("OPENROUTER_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(n, raising=False)

    async def run():
        async with _session(Config(provider="groq:some-model", decider="local"), "dry-run") as (_, s):
            with pytest.raises(MissingKey) as e:
                await s.call("run_task", text="write a long poem about my cat")
            assert "GROQ_API_KEY" in str(e.value)
            assert s.job is None

    asyncio.run(run())
