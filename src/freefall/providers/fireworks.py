"""Fireworks AI: one key (FIREWORKS_API_KEY), models from many labs.

Spec `fireworks:<model id>`, e.g.
`fireworks:accounts/fireworks/models/kimi-k2p5`. Fireworks speaks OpenAI Chat
Completions at https://api.fireworks.ai/inference/v1, so frames travel as
`image_url` parts.
"""

from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "https://api.fireworks.ai/inference/v1"
KEY_ENV = "FIREWORKS_API_KEY"


class FireworksProvider(OpenAICompatibleProvider):
    vendor = "fireworks"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no Fireworks API key (set {KEY_ENV})")
        return super().headers()


def create(model: str, config) -> FireworksProvider:
    return FireworksProvider(
        model,
        config.api_key("fireworks"),
        config.base_url("fireworks") or BASE_URL,
        reasoning_effort=config.reasoning_effort,
    )
