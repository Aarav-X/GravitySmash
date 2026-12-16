"""A Live action request must not succeed after silently dropping its tail."""

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend


def recording_agent():
    act = AsyncMock(return_value=["press tab (ok)"])
    session = SimpleNamespace(ring=FrameRing(), clock=SessionClock(), live_act=act, live_turn=lambda: nullcontext(True))
    return LiveAgent(session, FakeLiveBackend(), None, None), act


@pytest.mark.parametrize("multiline", [False, True])
@pytest.mark.parametrize("count", [12, 13, 20])
def test_act_limit_applies_before_any_input(count, multiline):
    agent, act = recording_agent()
    lines = ["press tab"] * count
    result = asyncio.run(agent.tool_act("\n\n".join(lines) if multiline else lines))
    if count == 12:
        assert result == {"ok": True, "done": ["press tab (ok)"] * 12}
        assert act.await_count == 12
    else:
        assert not result["ok"] and result["done"] == []
        assert "12" in result["error"]
        act.assert_not_awaited()


def test_redelivered_oversized_call_never_runs_a_prefix():
    async def run():
        agent, act = recording_agent()
        event = LiveEvent("tool_call", name="act", call_id="a", args={"lines": ["press tab"] * 13})
        await agent._on_event(event)
        await asyncio.gather(*list(agent.tasks))
        await agent._on_event(event)
        first, retry = agent.backend.results
        assert first == retry and not first[1]["ok"] and first[1]["done"] == []
        act.assert_not_awaited()
        corrected = await agent.tool_act(["press tab"])
        assert corrected["ok"]
        act.assert_awaited_once_with(["press tab"])

    asyncio.run(run())


def test_waiting_for_a_reply_does_not_extend_the_validated_batch():
    agent, act = recording_agent()
    lines = ["press tab"] * 12

    async def acknowledge(_):
        if len(lines) == 12:
            lines.append("press right")
        return ["press tab (ok)"]

    act.side_effect = acknowledge
    reply = asyncio.run(agent.tool_act(lines))
    assert reply["ok"] and len(reply["done"]) == act.await_count == 12
