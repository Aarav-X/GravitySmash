"""One act call is a bounded batch of command lines.

`act` is how an MCP caller and the app send command lines straight to the
client. Nothing bounded the batch: a caller could send a hundred thousand lines
and the brain would validate and run every one of them, which is a lot of input
injection for one call and a lot of work for the gate. A batch is now capped, and
a batch that is not a list of strings is refused before anything runs rather
than raising TypeError out of the loop.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import pytest

from freefall.config import Config
from freefall.server import Hub

from test_server import frame, send, until
from ws_test_server import socket_dir, ws_connection


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "macos")


@asynccontextmanager
async def client():
    hub = Hub(Config(provider="fake", decider="local", stt="fake:search"))
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws, "session.create", mode="background", modes=["dry-run", "background"], target_app="FixtureApp"
            )
            await until(ws, "session.created")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


def test_a_batch_over_the_limit_is_refused_before_anything_runs():
    async def run():
        async with client() as (ws, s):
            try:
                await asyncio.wait_for(s.call("act", lines=["press tab"] * 201), timeout=1.0)
            except TimeoutError:
                pytest.fail("the batch was accepted and started running instead of being refused")
            except ValueError as exc:
                assert "at most 200" in str(exc)
            else:
                pytest.fail("the batch was accepted instead of being refused")
            # Nothing reached the client.
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(until(ws, "computer.commands"), timeout=0.2)

    asyncio.run(run())


def test_a_batch_that_is_not_a_list_of_strings_is_refused_cleanly():
    async def run():
        async with client() as (ws, s):
            with pytest.raises(ValueError, match="invalid command batch"):
                await s.call("act", lines=["press tab", 5])
            with pytest.raises(ValueError, match="invalid command batch"):
                await s.call("act", lines="press tab")

    asyncio.run(run())
