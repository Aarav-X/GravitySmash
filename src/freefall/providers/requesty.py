"""Requesty: one key, many models, each run by its own first-party vendor.

Spec `requesty:<vendor/model>`, e.g. `requesty:anthropic/claude-haiku-5-5` or
`requesty:openai/gpt-4o-mini`. The router speaks OpenAI Chat Completions at
https://router.requesty.ai/v1, so frames travel as `image_url` parts, the same
as the other gateways. The EU, US and AP hosts (router.eu.requesty.ai/v1 and
so on) are set with FREEFALL_REQUESTY_BASE_URL or [base_urls] requesty.
"""

from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "https://router.requesty.ai/v1"
KEY_ENV = "REQUESTY_API_KEY"


class RequestyProvider(OpenAICompatibleProvider):
    vendor = "requesty"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no Requesty API key (set {KEY_ENV})")
        h = super().headers()
        h["x-title"] = "Freefall"
        return h


def create(model: str, config) -> RequestyProvider:
    return RequestyProvider(model, config.api_key("requesty"), config.base_url("requesty") or BASE_URL)
