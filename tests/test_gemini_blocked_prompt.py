import asyncio

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import Message, ProviderError
from freefall.providers.gemini import GeminiProvider


def test_gemini_reports_blocked_prompt_instead_of_success(monkeypatch):
    async def run():
        body = (
            'data: {"promptFeedback":{"blockReason":"OTHER"}}\n\n'
            'data: [DONE]\n\n'
        )
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            provider = GeminiProvider("test", "test", "https://example.invalid")
            with pytest.raises(ProviderError, match="Gemini blocked the prompt"):
                await anext(provider.stream([Message("user", "Hello")]))
            assert provider.timing.done_at is None

    asyncio.run(run())
