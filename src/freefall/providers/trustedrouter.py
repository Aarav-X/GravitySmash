"""TrustedRouter: an OpenAI-compatible router whose gateway runs in an attested
enclave you can verify. Model ids match OpenRouter's, e.g. trustedrouter:google/gemini-3.1-flash-lite
or trustedrouter:anthropic/claude-haiku-5.5."""
from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider


class TrustedRouterProvider(OpenAICompatibleProvider):
    vendor = "trustedrouter"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no TrustedRouter API key (set TRUSTEDROUTER_API_KEY)")
        h = super().headers()
        h["x-title"] = "Freefall"
        return h


def create(model: str, config) -> TrustedRouterProvider:
    return TrustedRouterProvider(model, config.api_key("trustedrouter"), config.base_url("trustedrouter"))
