"""Provider calls reuse warm connections, opened while the user talks.

Offline: httpx mock transports and fake adapters only.
"""

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from freefall.config import Config
from freefall.decide.base import Question
from freefall.decide.jev import JevDecider
from freefall.providers import _http
from freefall.providers.base import Message
from freefall.providers.openai_responses import OpenAIResponses
from freefall.server import session as session_mod

ASK = [Message("user", "hello")]
BASE = "https://api.example.invalid/v1"


class Body(httpx.AsyncByteStream):
    """A response body that records whether it was read to its end."""

    def __init__(self, *events, hold=False):
        self.events, self.hold, self.ended = events, hold, False

    async def __aiter__(self):
        for event in self.events:
            yield f"data: {json.dumps(event)}\n\n".encode()
        if self.hold:
            await asyncio.Event().wait()
        self.ended = True


def reply(hold=False):
    return Body(
        {"type": "response.output_text.delta", "delta": "wait 1\n"},
        {"type": "response.completed", "response": {"usage": {"input_tokens": 7, "output_tokens": 3}}},
        hold=hold,
    )


@pytest.fixture
def transports(monkeypatch):
    """Route every client through `handler`; returns the clients opened."""
    opened = []
    real = httpx.AsyncClient

    def install(handler):
        def make(**kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            opened.append(real(**kwargs))
            return opened[-1]

        monkeypatch.setattr(httpx, "AsyncClient", make)
        return opened

    return install


def run(work):
    async def go():
        try:
            return await work()
        finally:
            await _http.aclose_all()

    return asyncio.run(go())


# ------------------------------------------------------------------- the pool


def test_jev_decisions_share_one_client(transports):
    opened = transports(lambda r: httpx.Response(200, json={"answers": {"ok": {"type": "noul", "noul": 0.9}}}))
    jev = JevDecider(api_key="test")

    async def work():
        return [(await jev.decide([Question("ok", "predicate", "Ok?")]))[0].probability for _ in range(3)]

    assert run(work) == [0.9] * 3
    assert len(opened) == 1


def test_openai_planner_turns_share_one_client_and_read_the_reply_to_its_end(transports):
    bodies = []

    def handle(request):
        bodies.append(reply())
        return httpx.Response(200, stream=bodies[-1])

    opened = transports(handle)
    provider = OpenAIResponses(api_key="test", base_url=BASE)

    async def work():
        return [[s async for s in provider.stream(ASK)] for _ in range(3)]

    assert run(work) == [["wait 1\n"]] * 3
    assert len(opened) == 1
    assert [b.ended for b in bodies] == [True] * 3  # an unread reply closes its connection
    assert (provider.timing.input_tokens, provider.timing.output_tokens) == (7, 3)


def test_an_openai_reply_whose_end_is_held_back_still_finishes(transports, monkeypatch):
    monkeypatch.setattr("freefall.providers.openai_responses.REPLY_END_S", 0.02)
    transports(lambda r: httpx.Response(200, stream=reply(hold=True)))
    provider = OpenAIResponses(api_key="test", base_url=BASE)

    async def work():
        async with asyncio.timeout(5):
            return [s async for s in provider.stream(ASK)]

    assert run(work) == ["wait 1\n"]


# ----------------------------------------------------------------- preconnect


def test_preconnect_sends_no_key_and_no_content(transports):
    seen = []

    def handle(request):
        seen.append(request)
        return httpx.Response(404)

    opened = transports(handle)

    async def work():
        await _http.preconnect(BASE)
        assert _http.client(BASE) is opened[0]  # the client the request will use

    run(work)
    (request,) = seen
    assert (request.method, str(request.url), request.content) == ("HEAD", "https://api.example.invalid/", b"")
    assert "authorization" not in request.headers and "x-api-key" not in request.headers


def test_preconnect_leaves_local_servers_alone_and_never_fails(transports):
    seen = []

    def handle(request):
        seen.append(request)
        raise httpx.ConnectError("offline")

    transports(handle)

    async def work():
        await _http.preconnect("http://127.0.0.1:8000/v1")
        await _http.preconnect("http://localhost:11434/v1")
        await _http.preconnect("")
        assert seen == []
        await _http.preconnect(BASE)  # offline: the request itself reports it

    run(work)
    assert len(seen) == 1


def test_talk_hosts_are_the_configured_ones_with_a_key(monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg = Config(provider="openrouter:google/gemini-3.1-flash-lite", decider="jev", stt="openai:gpt-4o-mini-transcribe")
    assert session_mod.talk_hosts(cfg) == []
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert session_mod.talk_hosts(cfg) == ["https://openrouter.ai/api/v1"]
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    assert session_mod.talk_hosts(cfg) == [
        "https://api.openai.com/v1",
        "https://openrouter.ai/api/v1",
        "https://api.typesafe.ai/v1",
    ]
    assert session_mod.talk_hosts(Config(provider="fake:demo", decider="fake", stt="fake:hi")) == []


def test_talk_hosts_look_inside_a_structured_decider_and_skip_websocket_planners(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    structured = Config(provider="fake:demo", decider="structured:anthropic:claude-haiku-5-5", stt="fake:hi")
    assert session_mod.talk_hosts(structured) == ["https://api.anthropic.com/v1"]
    for planner in ("gemini-live:m", "openai-realtime:m", "realtime:m"):
        assert session_mod.talk_hosts(Config(provider=planner, decider="fake", stt="fake:hi")) == []


def test_connections_open_at_the_first_speech_and_stay_open_while_talking(monkeypatch):
    connected, clock = [], SimpleNamespace(now=100.0)

    async def preconnect(base_url):
        connected.append((base_url, clock.now))

    monkeypatch.setattr(session_mod, "talk_hosts", lambda cfg: [BASE])
    monkeypatch.setattr(session_mod, "preconnect", preconnect)
    monkeypatch.setattr(session_mod.time, "monotonic", lambda: clock.now)
    silence, speech = b"\0\0" * 960, b"\x00\x20" * 960

    async def work():
        s = SimpleNamespace(cfg=None, audio=bytearray(), connecting=None, connected_at=None)

        async def record(*chunks):
            """One second between chunks; returns when connections were opened."""
            start, before = clock.now, len(connected)
            s.audio.clear()
            for chunk in chunks:
                session_mod.Session.connect_early(s, chunk)
                s.audio.extend(chunk)
                if s.connecting:
                    await s.connecting
                clock.now += 1
            return [at - start for _, at in connected[before:]]

        assert await record(silence, silence, silence) == []
        assert await record(silence, speech, speech) == [1]
        # Longer than httpx keeps an idle connection (5 s): refreshed before
        # that, through a pause in the speech too.
        assert await record(speech, *[silence] * 6, speech, speech) == [0, 4, 8]

    run(work)
    assert session_mod.RECONNECT_S < 5


def test_a_connection_that_died_silently_is_not_kept_for_long():
    """A longer keep-alive would hand the next request a dead connection after
    a network change, and that request then waits out its whole timeout."""

    async def work():
        return _http.client(BASE)._transport._pool._keepalive_expiry

    assert run(work) <= 5.0
