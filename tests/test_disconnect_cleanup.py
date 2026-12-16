import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from websockets.exceptions import ConnectionClosedOK

from freefall.config import Config
from freefall.server import session as session_mod
from freefall.server.session import HEADER, Session


def test_closing_a_disconnected_session_releases_resources_without_sending():
    async def run():
        socket = SimpleNamespace(send=AsyncMock(side_effect=ConnectionClosedOK(None, None)))
        session = Session(Config(), socket)
        session.warming = asyncio.create_task(asyncio.Event().wait())
        live = SimpleNamespace(close=AsyncMock(), cancel_tools=Mock(), backend=SimpleNamespace(name="fake"))
        session.live = live
        session.capture = SimpleNamespace(stop=Mock())
        session.telemetry = SimpleNamespace(close=Mock())

        await session.close()

        assert session.warming.cancelled()
        live.close.assert_awaited_once()
        session.capture.stop.assert_called_once()
        session.telemetry.close.assert_called_once()
        socket.send.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("in_flight", [False, True], ids=["queued", "transcribing"])
def test_close_stops_speech_before_waiting_for_provider_warmup(monkeypatch, in_flight):
    async def run():
        warming = asyncio.Event()
        listening = asyncio.Event()
        result_ready = asyncio.Event()

        async def warm():
            warming.set()
            await asyncio.Future()

        async def transcribe(pcm, rate):
            listening.set()
            await result_ready.wait()
            return "scroll down"

        monkeypatch.setattr(session_mod, "WARM_VENDORS", {"fake"})
        monkeypatch.setattr(session_mod, "get_provider", lambda *_: SimpleNamespace(warm=warm))
        monkeypatch.setattr(session_mod, "make_stt", lambda *_: SimpleNamespace(transcribe=transcribe))
        session = Session(Config(provider="fake", decider="fake", stt="fake"), ws=AsyncMock())
        await session.create({})
        await warming.wait()
        await session.receive(HEADER.pack(2, 0, 1) + b"\x00\x20" * 2400)
        await session.receive(json.dumps({"type": "input.audio.end", "data": {}}))
        if in_flight:
            await listening.wait()

        # The speech task is ready to run at the next yield, just as the client disconnects.
        result_ready.set()
        await session.close()

        assert listening.is_set() == in_flight
        assert session.job is None
        assert session.transcription.cancelled()
        assert session.warming.cancelled()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_cleanup_finishes_even_when_the_backend_close_fails():
    async def run():
        session = Session(Config())
        session.live = SimpleNamespace(
            close=AsyncMock(side_effect=RuntimeError("close failed")),
            cancel_tools=Mock(),
        )
        session.capture = SimpleNamespace(stop=Mock())
        session.telemetry = SimpleNamespace(close=Mock())

        with pytest.raises(RuntimeError, match="close failed"):
            await session.close()

        session.capture.stop.assert_called_once()
        session.telemetry.close.assert_called_once()

    asyncio.run(run())
