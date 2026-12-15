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
