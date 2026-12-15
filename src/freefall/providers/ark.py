"""Doubao Seed on Volcengine Ark's Responses API (Beijing)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence

import httpx

from ..commands import NORM1000
from ..config import Config
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .openai_responses import inputs


class ArkProvider:
    supports_images = True
    supports_audio_in = False  # Audio clips use the separate STT path.
    coordinate_space = NORM1000  # Seed can return resized-image pixels when asked for raw coordinates.

    def __init__(self, model: str, config: Config):
        self.model = model
        self.name = f"ark:{model}"
        self.base_url = config.base_url("ark")
        self._key = config.api_key("ark")
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        async for text in self.responses(inputs(messages, images), max_tokens):
            yield text

    async def responses(self, items: list[dict], max_tokens: int) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("missing ARK_API_KEY for Doubao")
        self.timing = StreamTiming()
        payload = {
            "model": self.model,
            "input": items,
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
            "reasoning": {"effort": "minimal"},
        }
        try:
            async for event in sse_json(
                f"{self.base_url}/responses",
                headers={"Authorization": f"Bearer {self._key}"},
                payload=payload,
                timing=self.timing,
                base_url=self.base_url,
            ):
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    delta = event.get("delta")
                    if isinstance(delta, str) and delta:
                        self.timing.mark_token()
                        yield delta
                elif kind == "response.completed":
                    response = event.get("response") or {}
                    if response.get("status") != "completed" or self.timing.first_token_at is None:
                        break
                    self.timing.mark_done()
                    usage = response.get("usage") or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                    self.timing.output_tokens = usage.get("output_tokens")
                    return
                elif kind in ("error", "response.failed", "response.incomplete", "response.refusal.done"):
                    break
        except ProviderError as exc:
            # Even a short error from an upstream gateway can echo part of the input.
            code = re.match(r"HTTP (\d{3})\b", str(exc))
            raise ProviderError(f"Ark HTTP {code[1]}" if code else "Ark request failed") from None
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ark transport failed ({type(exc).__name__})") from None
        raise ProviderError("Ark did not return a complete response")


def create(model: str, config: Config) -> ArkProvider:
    return ArkProvider(model, config)
