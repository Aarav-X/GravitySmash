import asyncio
import json

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import Message, ProviderError, ToolSpec
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.providers.vercel import VercelProvider


def collect(monkeypatch, body: str, provider=None, *, tools=()) -> list[str]:
    provider = provider or OpenAICompatibleProvider("test", None, "https://example.invalid")

    def respond(request):
        assert "tools" not in json.loads(request.content)
        return httpx.Response(200, text=body)

    async def stream():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            chunks = []
            async for chunk in provider.stream([Message("user", "hello")], tools=tools):
                assert provider.timing.first_token_at is not None and provider.timing.done_at is None
                chunks.append(chunk)
            return chunks

    return asyncio.run(stream())


def test_multiline_event_keeps_nested_data_and_ignores_comments(monkeypatch):
    body = (
        "event: message\r\n"
        'data: {"choices": [\r\n'
        ": keepalive\r\n"
        'data: {"delta": {"content": "hello"}}\r\n'
        "data:]}\r\n\r\n"
        "data: [DONE]\r\n\r\n"
        'data: {"choices": [{"delta": {"content": "ignored"}}]}\r\n\r\n'
    )
    assert collect(monkeypatch, body) == ["hello"]


def test_blank_line_discards_incomplete_event_and_eof_keeps_last_event(monkeypatch):
    body = 'data: {"choices":\n\ndata: {"choices":\ndata: [{"delta": {"content": "last"}}]}'
    assert collect(monkeypatch, body) == ["last"]


def test_single_line_events_without_blank_separators(monkeypatch):
    body = (
        'data: {"choices": [{"delta": {"content": "one"}}]}\n'
        'data: {"choices": [{"delta": {"content": "two"}}]}\n'
        "data: [DONE]\n"
    )
    assert collect(monkeypatch, body) == ["one", "two"]


def test_bad_line_does_not_hide_next_complete_object(monkeypatch):
    body = 'data: not-json\ndata: {"choices": [{"delta": {"content": "ok"}}]}\n\n'
    assert collect(monkeypatch, body) == ["ok"]


@pytest.mark.parametrize("adapter", [OpenAICompatibleProvider, VercelProvider])
def test_only_vercel_emits_tool_calls_even_without_requested_tools(monkeypatch, adapter):
    provider = adapter("test", "fake", "https://example.invalid")
    body = (
        'data: {"choices":[{"delta":{"tool_calls":[{"index":1,"function":{"name":"do"}},'
        '{"index":0,"function":{"name":"wait"}}]}}]}\n\n'
        'data: {"choices":[{"delta":{"tool_calls":[{"index":1,"function":{"name":"ne"}}]}}]}\n\n'
        'data: {"usage":{"prompt_tokens":9,"completion_tokens":2}}\n\n'
    )

    expected = ["\nwait\n", "\ndone\n"] if adapter is VercelProvider else []
    assert collect(monkeypatch, body, provider) == expected
    timing = provider.timing
    assert (timing.first_token_at is not None) == (adapter is VercelProvider)
    assert timing.headers_at is not None and timing.done_at is not None
    assert (timing.input_tokens, timing.output_tokens) == (9, 2)


def test_compatible_ignores_tools_and_redacts_midstream_errors_before_truncation(monkeypatch):
    provider = OpenAICompatibleProvider("test", None, "https://example.invalid", vendor="vllm")
    monkeypatch.setenv("TEST_API_KEY", "test-only-secret")

    error = {"error": {"message": "x" * 190 + "test-only-secret"}}
    body = 'data: {"choices":[{"delta":{"content":"first"}}]}\n\n' + f"data: {json.dumps(error)}\n\n"
    with pytest.raises(ProviderError) as exc:
        collect(monkeypatch, body, provider, tools=[ToolSpec("wait", "Pause")])
    assert str(exc.value) == "vllm error: " + "x" * 190 + "[redacted]"
    assert provider.timing.first_token_at is not None and provider.timing.done_at is None
