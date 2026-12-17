"""The missing-key error names a fix the client can actually use.

Settings > Models exists only in the Mac app. The Windows and Linux clients send
`platform` in session.create and print the brain's error as it comes, so for them
the error names the variable to set and says to restart the brain, which reads
keys only when it starts. A client that names no platform (the Mac app) or names
macos keeps the Settings wording. Either way the message leads with
"No key for <provider>." (the Mac overlay shows 40 characters) and never shows a
key's value.
"""

import asyncio
import json
from contextlib import asynccontextmanager

import pytest
from test_firstrun import _clear_keys, _frame, _send
from ws_test_server import socket_dir, ws_connection

from freefall.config import Config
from freefall.server import Hub
from freefall.server.dispatch import MissingKey

SPEECH = b"\x00\x10\x00\xf0" * 80
MAC = "No key for OpenRouter. Add it in Settings > Models, or set OPENROUTER_API_KEY."
NATIVE = "No key for OpenRouter. Set OPENROUTER_API_KEY, then restart the brain."
NO_PLATFORM = object()


@asynccontextmanager
async def _client(cfg, platform):
    """A session like the one a native client opens: `platform` in session.create."""
    hub = Hub(cfg)
    extra = {} if platform is NO_PLATFORM else {"platform": platform}
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await _send(ws, "session.create", mode="dry-run", client="freefall-test/0.1", **extra)
            await ws.send(_frame())
            async with asyncio.timeout(5):
                while not hub.sessions:
                    await asyncio.sleep(0.01)
            yield ws, next(iter(hub.sessions))


async def _next_error(ws):
    async with asyncio.timeout(5):
        while True:
            ev = json.loads(await ws.recv())
            assert ev["type"] != "task.updated", ev  # refused before any task exists
            if ev["type"] == "error":
                return ev["data"]


def _typed(platform, provider="openrouter:google/gemini-3.1-flash-lite"):
    async def run():
        async with _client(Config(provider=provider, decider="local"), platform) as (ws, s):
            await _send(ws, "input.text.append", text="find the cheapest flight to Paris and tell me the price")
            err = await _next_error(ws)
            assert s.job is None and s.tasks.list() == []
            return err

    return asyncio.run(run())


@pytest.mark.parametrize("platform", ["windows", "linux"])
def test_a_native_client_is_told_to_set_the_variable_and_restart(monkeypatch, platform):
    _clear_keys(monkeypatch)
    err = _typed(platform)
    assert err == {"code": "missing_key", "message": NATIVE}
    assert "Settings" not in err["message"]


@pytest.mark.parametrize("platform", [NO_PLATFORM, "macos"], ids=["no-platform", "macos"])
def test_the_mac_app_keeps_its_settings_wording(monkeypatch, platform):
    _clear_keys(monkeypatch)
    assert _typed(platform) == {"code": "missing_key", "message": MAC}


@pytest.mark.parametrize(("platform", "message"), [("windows", NATIVE), ("macos", MAC)], ids=["windows", "macos"])
def test_spoken_request_gets_the_same_words_as_typed(monkeypatch, platform, message):
    """Speech was recognized; only the model's key is missing, as for a typed request."""
    _clear_keys(monkeypatch)

    async def run():
        cfg = Config(provider="openrouter:x/y", decider="local", stt="fake:open the Downloads folder")
        async with _client(cfg, platform) as (ws, s):
            await s.listen(SPEECH)
            err = await _next_error(ws)
            assert s.job is None
            return err

    assert asyncio.run(run()) == {"code": "missing_key", "message": message}
    assert _typed(platform, "openrouter:x/y") == {"code": "missing_key", "message": message}


def test_the_first_overlay_characters_are_the_same_everywhere():
    for platform in (None, "macos", "windows", "linux"):
        assert str(MissingKey("openrouter", "OPENROUTER_API_KEY", platform))[:22] == "No key for OpenRouter."


def test_the_named_variable_is_the_one_the_brain_reads(monkeypatch):
    """Anthropic reads ANTHROPIC_API_KEY first: that is the one to set."""
    _clear_keys(monkeypatch)
    err = _typed("windows", "anthropic:claude-haiku-5-5")
    assert err["message"] == "No key for Anthropic. Set ANTHROPIC_API_KEY, then restart the brain."


def test_a_key_set_after_the_error_is_used_without_naming_its_value(monkeypatch):
    """The fix the message names works: once the variable is set, the same request runs."""
    _clear_keys(monkeypatch)
    secret = "synthetic-test-value-0001"

    async def run():
        async with _client(Config(provider="openrouter:x/y", decider="local"), "windows") as (ws, s):
            with pytest.raises(MissingKey) as exc:
                s.require_key("openrouter:x/y")
            assert secret not in str(exc.value)
            monkeypatch.setenv("OPENROUTER_API_KEY", secret)
            s.require_key("openrouter:x/y")  # set: no longer refused

    asyncio.run(run())


def test_a_keyless_model_is_not_refused_on_windows(monkeypatch):
    _clear_keys(monkeypatch)

    async def run():
        async with _client(Config(provider="ollama:gemma4:e4b", decider="local"), "windows") as (_, s):
            s.require_key("ollama:gemma4:e4b")

    asyncio.run(run())
