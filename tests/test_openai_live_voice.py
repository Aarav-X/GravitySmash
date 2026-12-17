"""Check the OpenAI session created by a real live.start message, offline."""

import asyncio
import base64
import json
import math
import struct
from unittest.mock import AsyncMock, Mock

import pytest

from freefall.config import Config
from freefall.live.openai import OpenAIRealtimeBackend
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


def test_spoken_reply_does_not_interrupt_itself(monkeypatch):
    """Loop a delayed, quieter copy of the first word into the microphone."""

    def pcm(samples):
        return struct.pack(f"<{len(samples)}h", *samples)

    async def run():
        now = Mock(return_value=10.0)
        monkeypatch.setattr("freefall.live.openai.time", Mock(monotonic=now))
        backend = OpenAIRealtimeBackend(api_key="offline", speak=True)
        sent = []
        incoming = asyncio.Queue()

        async def send(data):
            message = json.loads(data)
            if message["type"] == "input_audio_buffer.append":
                sent.append(base64.b64decode(message["audio"]))

        backend._ws = Mock(send=send, recv=incoming.get)
        events = backend.events()
        wave = [int(12000 * math.sin(i * 0.06 + i * i * 0.000018) + 3600 * math.sin(i * 0.19)) for i in range(4800)]
        for chunk in (wave[:2400], wave[2400:]):
            incoming.put_nowait(
                json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(pcm(chunk)).decode()})
            )
            event = await anext(events)
            assert event.kind == "audio_out" and event.audio == pcm(chunk)
        now.return_value = 10.21
        # The echo straddles the boundary between two output packets.
        echo = pcm([x // 5 + i % 23 for i, x in enumerate(wave[1967:2927])])
        await backend.send_audio(echo, 24000)
        assert sent[-1] == bytes(len(echo))
        # Continue streaming the sentence after the echo. No interruption
        # should be emitted by the adapter until the real cancellation below.
        tail = pcm(wave[:960])
        incoming.put_nowait(
            json.dumps({"type": "response.output_audio.delta", "delta": base64.b64encode(tail).decode()})
        )
        assert (await anext(events)).audio == tail
        # A distinct voice while playback is queued still reaches server VAD.
        user = pcm([int(9500 * math.sin(i * 0.087)) + x // 5 for i, x in enumerate(wave[1967:2927])])
        await backend.send_audio(user, 24000)
        assert sent[-1] == user
        incoming.put_nowait(json.dumps({"type": "response.done", "response": {"status": "cancelled"}}))
        assert (await anext(events)).kind == "interrupted"
        await backend.send_audio(echo, 24000)
        assert sent[-1] == echo
        await events.aclose()

    asyncio.run(run())


def test_echo_window_expires_and_cannot_suppress_future_audio():
    from freefall.live.echo import PlaybackMatch

    match = PlaybackMatch()
    chunk = b"\x00\x40\x00\x20" * 480
    echo = b"\x00\x10\x00\x08" * 480
    match.append(chunk, 2.0)
    assert match.filter(echo, 2.1) == bytes(len(echo))
    assert match.filter(echo, 3.0) == echo
    assert match.filter(echo[:8], 3.0) == echo[:8]


def test_escape_cancels_pending_tool_without_prompting_another_reply(monkeypatch):
    from freefall.live.base import LiveEvent

    async def run():
        cfg = Config(
            provider="fake:scripted", decider="local", grounder="", live_provider="openai-realtime:gpt-realtime-2.1"
        )
        session = Session(cfg, ws=AsyncMock())
        socket = AsyncMock()
        socket.recv.side_effect = asyncio.Event().wait
        connection = AsyncMock()
        connection.__aenter__.return_value = socket
        monkeypatch.setattr("freefall.live.openai.connect", Mock(return_value=connection))
        monkeypatch.setenv("OPENAI_API_KEY", "offline")
        started = asyncio.Event()

        async def pending(**kwargs):
            started.set()
            await asyncio.Event().wait()

        try:
            await session.live_start(speak=True)
            agent = session.live
            assert isinstance(agent.backend, OpenAIRealtimeBackend)
            agent.tool_act = pending
            await agent._on_event(LiveEvent("tool_call", call_id="a1", name="act"))
            await asyncio.wait_for(started.wait(), 2)
            await session.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape"}}))
            messages = [json.loads(c.args[0]) for c in socket.send.await_args_list]
            assert session.live is None
            assert [m["type"] for m in messages] == ["session.update", "conversation.item.create"]
            assert json.loads(messages[-1]["item"]["output"])["ok"] is False
        finally:
            await session.close()

    asyncio.run(run())
