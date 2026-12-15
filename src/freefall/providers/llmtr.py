"""LLMTR: one key, many vendors' models behind an OpenAI-compatible endpoint
(https://llmtr.com/v1). Model ids are "vendor/model" as LLMTR lists them,
e.g. llmtr:google/gemini-3.1-flash-lite or llmtr:anthropic/claude-haiku-5.5.

The planner streams over /chat/completions, so pick a model whose
supported_endpoints include it (GET /v1/models, no key needed); a few,
such as openai/gpt-6-luna, are served on /responses only."""
from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider


class LLMTRProvider(OpenAICompatibleProvider):
    vendor = "llmtr"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no LLMTR API key (set LLMTR_API_KEY)")
        return super().headers()


def create(model: str, config) -> LLMTRProvider:
    return LLMTRProvider(model, config.api_key("llmtr"), config.base_url("llmtr"))
