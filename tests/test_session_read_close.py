"""A control request can outlive the app WebSocket that supplied its screen."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.server.session import Session
from freefall.types import Frame


@pytest.mark.parametrize("op,late_answer", [("observe", False), ("decide", False), ("decide", True)])
def test_disconnect_cancels_pending_screen_reads(monkeypatch, op, late_answer):
    async def run():
        started = asyncio.Event()
        finished = asyncio.Event()

        async def wait(*args, **kwargs):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                if late_answer:
                    return []
                raise
            finally:
                finished.set()

        session = Session(Config(decider="fake"), ws=AsyncMock())
        if op == "observe":
            session.ring.wait_first = wait
        else:
            session.ring.push(Frame(b"jpeg", 64, 40, 0))
            monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: SimpleNamespace(decide=wait))

        args = {"questions": []} if op == "decide" else {}
        pending = asyncio.create_task(session.call(op, **args))
        await started.wait()
        session.ws.send.reset_mock()
        await session.close()

        assert finished.is_set()
        with pytest.raises(ValueError, match="app disconnected"):
            await pending
        session.ws.send.assert_not_awaited()

    asyncio.run(asyncio.wait_for(run(), 3))


def test_answer_completed_before_disconnect_still_reaches_its_caller(monkeypatch):
    async def run():
        session = Session(Config(decider="fake"), ws=AsyncMock())
        session.ring.push(Frame(b"jpeg", 64, 40, 0))
        closing = None

        async def decide(*args, **kwargs):
            nonlocal closing
            # The answer is ready now. The socket closes on the next loop turn.
            closing = asyncio.create_task(session.close())
            return []

        monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: SimpleNamespace(decide=decide))
        assert await session.call("decide", questions=[]) == []
        await closing

    asyncio.run(asyncio.wait_for(run(), 3))


def test_cancelling_one_observer_keeps_the_next_frame_for_the_other():
    async def run():
        session = Session(Config(), ws=AsyncMock())
        started = asyncio.Event()
        original = session.ring.wait_first

        async def wait():
            started.set()
            return await original()

        session.ring.wait_first = wait
        try:
            first = asyncio.create_task(session.call("observe"))
            await started.wait()
            started.clear()
            second = asyncio.create_task(session.call("observe"))
            await started.wait()
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            session.ring.push(Frame(b"jpeg", 64, 40, 0), seq=42)
            assert (await second)["seq"] == 42
            assert (await session.call("observe"))["seq"] == 42
        finally:
            await session.close()

    asyncio.run(asyncio.wait_for(run(), 3))
