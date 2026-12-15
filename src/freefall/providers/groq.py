"""Groq: fast OpenAI-compatible Chat Completions (`groq:<model>`).

Groq serves open models, including vision models such as
`meta-llama/llama-4-scout-17b-16e-instruct`. Frames travel as `image_url`
parts through the shared OpenAI-compatible adapter.
"""

from __future__ import annotations

from .base import ProviderError
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "https://api.groq.com/openai/v1"
KEY_ENV = "GROQ_API_KEY"


class GroqProvider(OpenAICompatibleProvider):
    vendor = "groq"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no Groq API key (set {KEY_ENV})")
        return super().headers()


def create(model: str, config) -> GroqProvider:
    return GroqProvider(model, config.api_key("groq"), config.base_url("groq"))
