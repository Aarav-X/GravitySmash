"""Long Live transcripts keep the same client and trace windows."""

import asyncio
from types import SimpleNamespace

from freefall.clock import SessionClock
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend


def replay(*events: LiveEvent):
    sent = []

    async def emit(kind, **data):
        if kind == "live.transcript":
            sent.append((data["role"], data["text"], data["final"]))

    async def run():
        session = SimpleNamespace(clock=SessionClock(), emit=emit)
        agent = LiveAgent(session, FakeLiveBackend(), None, None)
        for event in events:
            await agent._on_event(event)
            assert len(agent.user_text) <= 400
            assert len(agent.agent_text) <= 400
        return sent, agent.trace

    return asyncio.run(run())


def test_long_user_transcript_replaces_the_partial_and_resets_on_speech_start():
    first = "猫" * 399
    partial = first + "✓a"
    long_final = "word " * 120
    sent, trace = replay(
        LiveEvent("transcript_in", text=first),
        LiveEvent("transcript_in", text="✓a"),
        LiveEvent("transcript_in", text="corrected", final=True),
        LiveEvent("transcript_in", text="!"),
        LiveEvent("transcript_in", text=long_final, final=True),
        LiveEvent("activity", active=True),
        LiveEvent("transcript_in", text="next"),
    )
    expected = [
        (first, False),
        (partial, False),
        ("corrected", True),
        ("corrected!", False),
        (long_final, True),
        ("next", False),
    ]
    assert sent == [("user", text[-400:], final) for text, final in expected]
    assert [e["user"] for e in trace if "user" in e] == [text[-200:] for text, _ in expected]


def test_reply_still_finishes_if_only_whitespace_remains_in_the_window():
    reply = "answer " * 80
    tail = "\t " * 201
    sent, trace = replay(
        LiveEvent("transcript_out", text=reply),
        LiveEvent("transcript_out", text="end"),
        LiveEvent("transcript_out", text=tail),
        LiveEvent("turn_complete"),
        LiveEvent("transcript_out", text=" "),
        LiveEvent("turn_complete"),
        LiveEvent("transcript_out", text="discard"),
        LiveEvent("interrupted"),
        LiveEvent("turn_complete"),
    )
    assert sent == [
        ("agent", reply[-400:], False),
        ("agent", (reply + "end")[-400:], False),
        ("agent", tail[-400:], False),
        ("agent", tail[-400:], True),
        ("agent", " ", False),
        ("agent", "discard", False),
    ]
    assert [e["agent"] for e in trace if "agent" in e] == [tail[-200:]]
