"""Live stops and says why when one of its pumps fails, instead of staying on
with a dead microphone, screen or event stream. Offline: fake backends and an
in-memory Gemini transport only."""

import asyncio
import json
from io import BytesIO
from unittest.mock import patch

import pytest
from PIL import Image

from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.live.gemini import GeminiLiveBackend
from freefall.providers.base import ProviderError
from freefall.server.session import LiveStartError, Session
from freefall.types import Frame


class WS:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(m)


def jpeg(color="red"):
    buf = BytesIO()
    Image.new("RGB", (64, 48), color).save(buf, "JPEG")
    return buf.getvalue()


class Backend(FakeLiveBackend):
    def __init__(self, fail=None, error="Gemini Live WebSocket is not connected"):
        super().__init__("fixture")
        self.fail, self.error, self.closes = fail, error, 0

    async def send_audio(self, pcm, rate):
        if self.fail == "audio":
            raise ProviderError(self.error)
        await super().send_audio(pcm, rate)

    async def send_frame(self, frame, note=""):
        if self.fail == "screen":
            raise ProviderError(self.error)
        return await super().send_frame(frame, note)

    async def events(self):
        if self.fail == "events":
            raise ProviderError(self.error)
        async for ev in super().events():
            yield ev

    async def close(self):
        self.closes += 1
        await super().close()


def session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    return Session(cfg, ws=WS())


def states(s):
    msgs = [json.loads(m) for m in s.ws.sent if isinstance(m, str)]
    return [m["data"] for m in msgs if m["type"] == "live.state"]


async def until(cond, timeout=2.0):
    for _ in range(int(timeout / 0.01)):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return cond()


async def start(s, backend, monkeypatch):
    monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: backend)
    await s.live_start()
    agent = s.live
    assert isinstance(agent, LiveAgent) and agent.backend is backend
    return agent


def poke(s, agent, pump):
    if pump == "audio":
        agent.feed_audio(b"\x10\x00" * 2400)
    elif pump == "screen":
        s.ring.push(Frame(jpeg(), 64, 48, s.clock.now()))


@pytest.mark.parametrize("pump", ["audio", "screen", "events"])
def test_a_failed_pump_stops_live_and_says_why(monkeypatch, pump):
    async def run():
        s = session()
        backend = Backend(fail=pump)
        agent = await start(s, backend, monkeypatch)
        poke(s, agent, pump)
        stopped = await until(lambda: s.live is None)
        await until(lambda: all(t.done() for t in agent.loops))
        return s, agent, backend, stopped

    s, agent, backend, stopped = asyncio.run(run())
    assert stopped
    assert agent.closed and backend.closes == 1
    assert all(t.done() for t in agent.loops)
    on, off = states(s)
    assert on["on"] is True
    assert off == {
        "on": False,
        "provider": "fake:fixture",
        "error": f"Live {pump} stopped: ProviderError: Gemini Live WebSocket is not connected",
    }
    assert agent.metrics.errors == [off["error"]]


def test_the_reason_is_redacted(monkeypatch):
    async def run():
        s = session()
        backend = Backend(fail="audio", error="proxy http://user:hunter2secret@proxy.local:8080 refused")
        agent = await start(s, backend, monkeypatch)
        poke(s, agent, "audio")
        await until(lambda: s.live is None and all(t.done() for t in agent.loops))
        return s

    off = states(asyncio.run(run()))[-1]
    assert off["on"] is False and off["error"].startswith("Live audio stopped: ProviderError: proxy ")
    assert "hunter2secret" not in off["error"]


def test_stop_and_cancel_report_no_error(monkeypatch):
    async def run():
        s = session()
        backend = Backend()
        agent = await start(s, backend, monkeypatch)
        poke(s, agent, "audio")
        poke(s, agent, "screen")
        await asyncio.sleep(0.05)
        # A cancelled pump is not a failure: Live keeps its state, as before.
        agent.loops[2].cancel()
        await asyncio.gather(agent.loops[2], return_exceptions=True)
        await asyncio.sleep(0.05)
        still_on = s.live is agent
        await s.live_stop()
        return s, agent, backend, still_on

    s, agent, backend, still_on = asyncio.run(run())
    assert still_on
    assert s.live is None and agent.closed and backend.closes == 1
    assert states(s) == [
        {"on": True, "provider": "fake:fixture", "fps": 1.0, "audio_rate": 24000},
        {"on": False, "provider": "fake:fixture"},
    ]
    assert agent.metrics.errors == []
    assert all(t.done() for t in agent.loops)


def test_a_provider_disconnect_is_reported_as_before(monkeypatch):
    async def run():
        s = session()
        backend = Backend()
        agent = await start(s, backend, monkeypatch)
        await backend.q.put(LiveEvent("closed"))
        await until(lambda: s.live is None and all(t.done() for t in agent.loops))
        return s, agent

    s, agent = asyncio.run(run())
    assert states(s)[-1] == {"on": False, "provider": "fake:fixture", "error": "live session closed"}
    assert agent.metrics.errors == []


def test_a_pump_failing_outside_the_sessions_live_is_only_recorded():
    async def run():
        s = session()
        backend = Backend(fail="audio")
        agent = LiveAgent(s, backend, None, None)
        await agent.start()  # not this session's Live
        poke(s, agent, "audio")
        await until(lambda: agent.loops[2].done())
        done = agent.loops[2].done() and agent.loops[2].exception() is None
        await agent.close()
        return s, agent, backend, done

    s, agent, backend, done = asyncio.run(run())
    assert done
    assert states(s) == [] and backend.closes == 1
    assert agent.metrics.errors == ["Live audio stopped: ProviderError: Gemini Live WebSocket is not connected"]


class GeminiWS:
    def __init__(self, msgs):
        self.msgs = list(msgs)
        self.sent = []

    async def recv(self):
        if self.msgs:
            return json.dumps(self.msgs.pop(0))
        await asyncio.Future()

    async def send(self, data):
        self.sent.append(json.loads(data))


class GeminiCM:
    def __init__(self, ws):
        self.ws = ws

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, *a):
        return None


def test_a_healthy_gemini_rotation_keeps_every_pump_running():
    first = GeminiWS(
        [
            {"setupComplete": {}},
            {"sessionResumptionUpdate": {"newHandle": "h1", "resumable": True}},
            {"goAway": {"timeLeft": "30s"}},
        ]
    )
    second = GeminiWS([{"setupComplete": {}}])

    async def run():
        s = session()
        with patch("freefall.providers.gemini_live.connect", side_effect=[GeminiCM(first), GeminiCM(second)]):
            backend = GeminiLiveBackend(api_key="k")
            agent = LiveAgent(s, backend, None, None)
            s.live = agent
            await agent.start()
            assert await until(lambda: backend.reconnects == 1 and backend.session._ws is second)
            poke(s, agent, "audio")
            poke(s, agent, "screen")
            sent = await until(
                lambda: {"audio", "video"} <= {k for m in second.sent for k in m.get("realtimeInput", {})}
            )
            running = [not t.done() for t in agent.loops]
            await s.live_stop()
        return s, agent, sent, running

    s, agent, sent, running = asyncio.run(run())
    assert sent and running == [True, True, True]
    assert agent.metrics.errors == []
    assert states(s) == [{"on": False, "provider": "gemini-live:gemini-4-live"}]


def test_live_start_still_reports_its_own_startup_errors(monkeypatch):
    class Refuses(Backend):
        async def connect(self, system, tools):
            raise ProviderError("no Gemini API key (set GEMINI_API_KEY)")

    async def run():
        s = session()
        monkeypatch.setattr("freefall.live.make_backend", lambda *a, **kw: Refuses())
        with pytest.raises(LiveStartError):
            await s.live_start()
        return s

    s = asyncio.run(run())
    assert s.live is None
    assert states(s)[-1]["on"] is False and "no Gemini API key" in states(s)[-1]["error"]
