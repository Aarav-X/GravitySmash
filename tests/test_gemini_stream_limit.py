"""Gemini can report a token cutoff with the last part or on its own."""

import asyncio
import json

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import Message, ProviderError
from freefall.providers.gemini import GeminiProvider


class SplitStream(httpx.AsyncByteStream):
    def __init__(self, *events):
        self.events = events

    async def __aiter__(self):
        for event in self.events:
            data = f"data: {json.dumps(event, ensure_ascii=False)}\r\n\r\n".encode()
            for i in range(len(data)):  # split even inside UTF-8 and CRLF
                yield data[i : i + 1]


@pytest.mark.parametrize("with_text", [False, True], ids=["marker", "last-part"])
@pytest.mark.parametrize("fallback", [False, True], ids=["direct", "after-400"])
def test_gemini_token_limit_is_not_a_completed_reply(monkeypatch, with_text, fallback):
    prefix = {"candidates": [{"content": {"parts": [{"text": "café "}]}}]}
    last = {"finishReason": "MAX_TOKENS"}
    if with_text:
        last["content"] = {"parts": [{"text": "partial"}]}
    usage = {"promptTokenCount": 12, "candidatesTokenCount": 32}
    cutoff = {"candidates": [last], "usageMetadata": usage}
    complete = {"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": "ready"}]}}]}
    requests = []
    attempts = 2 if fallback else 1

    def respond(request):
        requests.append(request)
        if fallback and len(requests) == 1:
            return httpx.Response(400)
        stream = SplitStream(prefix, cutoff) if len(requests) == attempts else SplitStream(complete)
        return httpx.Response(200, stream=stream, headers={"content-type": "text/event-stream"})

    async def run():
        provider = GeminiProvider("gemini-3.1-flash-lite", "test", "https://example.invalid")
        messages = [Message("user", "test")]
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            stream = provider.stream(messages, max_tokens=32)
            assert await anext(stream) == "café "
            with pytest.raises(ProviderError, match="MAX_TOKENS"):
                await anext(stream)
            assert provider.timing.done_at is None
            assert (provider.timing.input_tokens, provider.timing.output_tokens) == (12, 32)
            assert len(requests) == attempts
            assert [part async for part in provider.stream(messages, max_tokens=32)] == ["ready"]
            assert len(requests) == attempts + 1
            assert provider.timing.done_at is not None
            # A failed fallback must not disable thinking on the next request.
            assert requests[-1].content == requests[0].content

    asyncio.run(run())
