"""Nous Portal (Nous Research Inference API): one key (NOUS_API_KEY), models
from many labs.

Spec `nous:<provider/model>`, e.g. `nous:google/gemini-3.1-flash-lite` or
`nous:anthropic/claude-haiku-5.5`. OpenAI-compatible Chat Completions at
https://inference-api.nousresearch.com/v1."""

from __future__ import annotations

from typing import Sequence

from .base import Frame, Message, ProviderError
from .openai_compatible import OpenAICompatibleProvider


class NousProvider(OpenAICompatibleProvider):
    vendor = "nous"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError("no Nous Portal API key (set NOUS_API_KEY)")
        return super().headers()

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        p = super().payload(messages, images, max_tokens)
        # Keep latency low and avoid hidden reasoning tokens exhausting
        # max_tokens before any command is written, unless the user sets
        # reasoning_effort explicitly.
        if not self.reasoning_effort:
            p["reasoning"] = {"enabled": False}
        return p


def create(model: str, config) -> NousProvider:
    return NousProvider(
        model,
        config.api_key("nous"),
        config.base_url("nous"),
        reasoning_effort=config.reasoning_effort,
    )
