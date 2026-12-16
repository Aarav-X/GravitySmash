"""An app job can only observe changes after the existing frame guard."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.server.session import HEADER, Session
from test_protocol_spec import FakeWS, jpeg


def test_one_consumer_sees_only_changes_and_stop_detaches_it_before_the_next_frame():
    async def run():
        s = Session(Config(provider="fake:scripted", decider="fake"), FakeWS())
        try:
            await s.create(dict(modes=["dry-run"]))
            assert s.can_start_frame_activity()
            received = []
            activity = AsyncMock()
            activity.changed = received.append
            s.frame_activity = activity
            assert not s.can_start_frame_activity()
            with pytest.raises(ValueError, match="busy"):
                await s.start("another task")
            s.media(HEADER.pack(1, 0, 1) + jpeg())
            s.media(HEADER.pack(1, 0, 2) + jpeg())
            s.media(HEADER.pack(1, 0, 3) + jpeg(color="blue"))
            await s.stop()
            s.media(HEADER.pack(1, 0, 4) + jpeg(color="red"))
            assert [f.seq for f in received] == [1, 3]
            activity.stopped.assert_awaited_once()
            assert s.can_start_frame_activity()
        finally:
            await s.close()

    asyncio.run(run())


def test_stop_detaches_before_waiting_for_cleanup_and_keeps_the_turn_until_acknowledged():
    async def run():
        s = Session(Config(provider="fake:scripted", decider="fake"), FakeWS())
        started, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        notifications = []

        async def work():
            started.set()
            try:
                await asyncio.Future()
            finally:
                cleaning.set()
                await release.wait()

        async def stopped():
            notifications.append((s.turn_busy(), s.job.done()))

        try:
            await s.create(dict(modes=["dry-run"]))
            activity = AsyncMock()
            activity.stopped = stopped
            s.frame_activity = activity
            s.job = asyncio.create_task(work())
            await started.wait()
            stopping = asyncio.create_task(s.stop())
            await cleaning.wait()
            assert s.frame_activity is None and s.turn_busy()
            s.media(HEADER.pack(1, 0, 1) + jpeg())
            activity.changed.assert_not_called()
            assert not notifications
            release.set()
            await stopping
            assert notifications == [(True, True)]
            assert s.can_start_frame_activity()
        finally:
            release.set()
            await s.close()

    asyncio.run(asyncio.wait_for(run(), 3))
