"""A model that needs an API key says so up front, as the `missing_key` error."""

import asyncio
from types import SimpleNamespace

import pytest
from test_firstrun import _session

from freefall.config import DEFAULT_KEY_ENVS, Config
from freefall.providers import VENDORS
from freefall.server.dispatch import MissingKey
from freefall.server.session import Session


def test_missing_key_is_raised_before_any_work(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with _session(Config(provider="openai:gpt-4o", decider="local"), "dry-run") as (_, s):
            with pytest.raises(MissingKey) as e:
                await s.call("run_task", text="write a long poem about my cat")
            assert "OPENAI_API_KEY" in str(e.value)
            assert s.job is None

    asyncio.run(run())


def test_a_keyless_provider_is_not_blocked(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with _session(Config(provider="fake:demo", decider="local"), "dry-run") as (_, s):
            s.require_key("fake:demo")  # no key needed: must not raise

    asyncio.run(run())


@pytest.mark.parametrize("vendor", sorted(VENDORS))
def test_every_provider_with_its_key_set_is_not_blocked(monkeypatch, vendor):
    for envs in DEFAULT_KEY_ENVS.values():
        for env in envs:
            monkeypatch.setenv(env, "fixture")
    Session.require_key(SimpleNamespace(cfg=Config()), f"{vendor}:some-model")
