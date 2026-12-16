"""A previous Live disconnect cannot report an error after a same-provider retry.

Regression cases written and posted by @jiangjiangshishi123 in #1374.
"""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.providers.base import ProviderError
from test_live import local_session


@pytest.mark.parametrize("refused", [False, True], ids=["stopped", "start-failed"])
def test_late_disconnect_does_not_add_an_error_after_a_same_provider_retry(monkeypatch, refused):
    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        start = json.dumps({"type": "live.start", "data": {}})
        closing, release = asyncio.Event(), asyncio.Event()

        async def slow_close():
            closing.set()
            await release.wait()

        def states():
            return [call.kwargs for call in s.emit.await_args_list if call.args[0] == "live.state"]

        await s.receive(start)
        old = s.live
        old.backend.close = slow_close
        try:
            await old.backend.q.put(LiveEvent("closed"))
            await closing.wait()
            if refused:
                monkeypatch.setattr(FakeLiveBackend, "connect", AsyncMock(side_effect=ProviderError("retry refused")))
            await s.receive(start)
            if not refused:
                assert s.live is not None and s.live is not old
                await s.receive(json.dumps({"type": "live.stop", "data": {}}))
            before = states()
            assert s.live is None and before[-1]["on"] is False
            assert before[-1]["provider"] == old.backend.name
            if refused:
                assert "retry refused" in before[-1]["error"]
            else:
                assert "error" not in before[-1]
            release.set()
            await old.loops[0]
            assert states() == before
        finally:
            release.set()
            await old.loops[0]
            await s.close()

    async def bounded():
        async with asyncio.timeout(3):
            await run()

    asyncio.run(bounded())
