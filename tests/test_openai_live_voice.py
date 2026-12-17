"""Check the OpenAI session created by a real live.start message, offline."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from freefall.config import Config
from freefall.server.session import Session


@pytest.mark.parametrize(("data", "mode"), [({}, "text"), ({"speak": True}, "audio"), ({"speak": "yes"}, "text")])
def test_openai_live_reply_mode(monkeypatch, data, mode):
    monkeypatch.setenv("OPENAI_API_KEY", "offline")
    socket = AsyncMock()
    socket.recv.side_effect = asyncio.Event().wait
    connection = AsyncMock()
    connection.__aenter__.return_value = socket
    monkeypatch.setattr("freefall.live.openai.connect", Mock(return_value=connection))

    async def run():
        cfg = Config(
            provider="fake:scripted", decider="local", grounder="", live_provider="openai-realtime:gpt-realtime-2.1"
        )
        session = Session(cfg, ws=AsyncMock())
        try:
            await session.receive(json.dumps({"type": "live.start", "data": data}))
            update = json.loads(socket.send.await_args_list[0].args[0])
            assert update["type"] == "session.update"
            assert update["session"]["output_modalities"] == [mode]
        finally:
            await session.close()

    asyncio.run(run())


@pytest.mark.parametrize("speak", [False, True])
def test_qwen_uses_the_same_voice_opt_in(monkeypatch, speak):
    from freefall.live import make_backend

    monkeypatch.setenv("DASHSCOPE_API_KEY", "offline")
    backend = make_backend("qwen:fixture", Config(), speak=speak)
    assert ("audio" in backend.session_update("fixture", [])["session"]["modalities"]) == speak
