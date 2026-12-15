import asyncio

import httpx
import pytest

from freefall.providers.base import Message, ProviderError
from freefall.providers.openai_responses import OpenAIResponses


def stream_text(monkeypatch, body):
    async def collect():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
        client = httpx.AsyncClient(transport=transport)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
        provider = OpenAIResponses(api_key="test")
        return [text async for text in provider.stream([Message("user", "Hello")])]

    return asyncio.run(collect())


def test_responses_ignores_empty_sse_data(monkeypatch):
    assert stream_text(
        monkeypatch,
        'data:\n\n'
        'data: {"type":"response.output_text.delta","delta":"hello"}\n\n'
        'data: [DONE]\n\n',
    ) == ["hello"]


@pytest.mark.parametrize("data", [
    "{",
    "[]",
    "{}",
    '{"type":"response.output_text.delta","delta":null}',
    '{"type":"response.completed","response":null}',
])
def test_responses_reports_invalid_events_as_provider_errors(monkeypatch, data):
    with pytest.raises(ProviderError, match="OpenAI Responses: malformed stream event"):
        stream_text(monkeypatch, f"data: {data}\n\n")
