"""OpenAI-compatible Chat Completions streaming: Ollama, LM Studio, vLLM, any
server that speaks /v1/chat/completions. OpenRouter subclasses this."""

from __future__ import annotations

from contextlib import aclosing
import math
import time
from typing import AsyncIterator, Sequence
from urllib.parse import urlsplit

from ..commands import model_space
from ..config import _is_loopback
from ..redact import redact_provider_text
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

OLLAMA_PORT = 11434
# Thinking off on Ollama. /v1/chat/completions reads `reasoning_effort`
# ("none" turns thinking off; GPT-OSS maps it to "low"); the native /api/chat
# reads `think`. Ollama ignores fields it does not know, so both are sent and
# whichever this Ollama version reads takes effect.
OLLAMA_THINK_OFF = {"reasoning_effort": "none", "think": False}


def build_payload(model: str, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
    out: list[dict] = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not out or out[-1]["role"] != "user":
            out.append({"role": "user", "content": ""})
        text = out[-1]["content"]
        parts: list[dict] = [{"type": "image_url", "image_url": {"url": f.data_url()}} for f in images]
        if text:
            parts.append({"type": "text", "text": text})
        out[-1]["content"] = parts
    return {
        "model": model,
        "messages": out,
        "stream": True,
        "max_tokens": max_tokens,
        "temperature": 0.2,
        "stream_options": {"include_usage": True},
    }


class OpenAICompatibleProvider:
    supports_images = True
    supports_audio_in = False
    vendor = "openai-compatible"

    def __init__(
        self,
        model: str,
        api_key: str | None,
        base_url: str,
        vendor: str | None = None,
        think_off: bool = False,
        reasoning_effort: str = "",
    ):
        if vendor:
            self.vendor = vendor
        # Ollama thinking models spend seconds thinking before the first
        # command line; off unless config keeps it on (is_ollama, create).
        self.think_off = think_off
        self.fast_first_turn = False
        self.spark_record = None
        # Config reasoning_effort, only from create() below: the OpenRouter,
        # DeepSeek and Vercel subclasses build their own and never send it.
        self.reasoning_effort = reasoning_effort.strip()
        self.model = model
        self.name = f"{self.vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.timing = StreamTiming()
        self.coordinate_space = model_space(model)

    def headers(self) -> dict[str, str]:
        h = {"content-type": "application/json"}
        if self._key:
            h["authorization"] = f"Bearer {self._key}"
        return h

    def payload(self, messages: list[Message], images: Sequence[Frame], max_tokens: int) -> dict:
        p = build_payload(self.model, messages, images, max_tokens)
        if self.spark_record:
            # llama.cpp reuses the common prompt prefix within its slot.
            p["cache_prompt"] = True
        if self.think_off:
            p.update(OLLAMA_THINK_OFF)
        elif self.fast_first_turn:
            self.fast_first_turn = False
            p["reasoning_effort"] = "none"
        elif self.reasoning_effort:
            p["reasoning_effort"] = self.reasoning_effort
        return p

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self.base_url:
            raise ProviderError(f"no base URL for {self.vendor}")
        self.timing = StreamTiming()
        fast = self.fast_first_turn
        payload = self.payload(messages, images, max_tokens)
        stats = (
            dict(
                images=len(images),
                image_bytes=sum(len(f.jpeg) for f in images),
                image_pixels=sum(f.width * f.height for f in images),
                fast=fast,
                payload_ms=round((time.monotonic() - self.timing.request_start) * 1000, 2),
            )
            if self.spark_record
            else None
        )
        outcome = "interrupted"
        try:
            async with aclosing(self._events(payload, stats)) as events:
                async for text in events:
                    yield text
            outcome = "complete"
        except ProviderError:
            outcome = "failed"
            raise
        finally:
            if stats is not None:
                self._record_turn(stats, outcome)

    def _record_turn(self, stats, outcome):
        timing = self.timing
        for name, start, end in (
            ("headers_ms", timing.request_start, timing.headers_at),
            ("first_text_ms", timing.request_start, timing.first_token_at),
            ("stream_ms", timing.first_token_at, timing.done_at),
        ):
            if start is not None and end is not None:
                stats[name] = round((end - start) * 1000, 2)
        self.spark_record("Spark", event="model_turn", outcome=outcome, **stats)

    async def _events(self, payload, stats):
        async for ev in sse_json(
            f"{self.base_url}/chat/completions",
            headers=self.headers(),
            payload=payload,
            timing=self.timing,
            base_url=self.base_url,
        ):
            if "error" in ev:
                err = ev["error"]
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
                raise ProviderError(f"{self.vendor} error: {redact_provider_text(msg)[:200]}")
            if stats is not None:
                # Only numbers from known fields. Never persist prompts, responses or frames.
                for key, source, dest in (
                    ("timings", "prompt_ms", "prefill_ms"),
                    ("timings", "predicted_ms", "generation_ms"),
                    ("timings", "cache_n", "cached_tokens"),
                    ("usage", "prompt_tokens", "input_tokens"),
                    ("usage", "completion_tokens", "output_tokens"),
                ):
                    block = ev.get(key)
                    value = block.get(source) if isinstance(block, dict) else None
                    if type(value) in (int, float) and 0 <= value < 1e12 and math.isfinite(value):
                        stats[dest] = value
            for choice in ev.get("choices") or []:
                text = (choice.get("delta") or {}).get("content")
                if text:
                    self.timing.mark_token()
                    yield text
            usage = ev.get("usage")
            if usage:
                self.timing.input_tokens = usage.get("prompt_tokens")
                self.timing.output_tokens = usage.get("completion_tokens")
        self.timing.mark_done()


def is_ollama(vendor: str, base_url: str) -> bool:
    """The `ollama:` spec, or any compatible spec at Ollama's port on this Mac."""
    if vendor == "ollama":
        return True
    try:
        parts = urlsplit(base_url)
        return parts.port == OLLAMA_PORT and _is_loopback(parts.hostname)
    except ValueError:
        return False


def create(model: str, config, vendor: str = "openai-compatible") -> OpenAICompatibleProvider:
    key_vendor = vendor if vendor in config.key_envs else "openai-compatible"
    base_url = config.base_url(vendor)
    think_off = is_ollama(vendor, base_url) and not config.ollama_think(model)
    return OpenAICompatibleProvider(
        model,
        config.api_key(key_vendor),
        base_url,
        vendor=vendor,
        think_off=think_off,
        reasoning_effort=config.reasoning_effort,
    )
