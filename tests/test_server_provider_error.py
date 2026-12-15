"""A provider error while handling one event must not end the session.

Issue #119: `live.start` with no Gemini key raised ProviderError from
Session.live_start. Hub.websocket caught only a fixed tuple of exceptions
(ProviderError is a RuntimeError), so it escaped the handler and websockets
closed the whole connection without an error event; the app saw a disconnect.
"""

import asyncio
import json

from ws_test_server import socket_dir, ws_connection

from freefall.config import Config
from freefall.server import Hub


async def send(ws, kind, **data):
    await ws.send(json.dumps({"type": kind, "data": data}))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data


def test_a_provider_error_in_an_event_is_reported_and_the_session_survives(monkeypatch):
    # Do not let a key from the developer's shell turn this into a network test.
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    async def run():
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search"))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await send(ws, "session.create", mode="dry-run", modes=["dry-run"])
                await until(ws, "session.created")
                await send(ws, "live.start")
                data = await until(ws, "error", code="provider")
                assert "Gemini" in data["message"]
                # Neither the connection nor the session is gone.
                await asyncio.wait_for(ws.ping(), 2)
                assert len(hub.sessions) == 1

    asyncio.run(run())
