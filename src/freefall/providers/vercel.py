"""Vercel AI Gateway: one key (AI_GATEWAY_API_KEY), models from many labs.

Spec `vercel:<provider/model>`, e.g. `vercel:google/gemini-3.1-flash-lite`.
The gateway speaks OpenAI Chat Completions at https://ai-gateway.vercel.sh/v1,
so frames travel as `image_url` parts. There is no default model yet: the
spec must name one (`freefall models --provider vercel --vision --tools` lists the
models that take images and call tools).

Freefall drives models with command lines (the brain grammar). When the brain passes
tools, they are sent as OpenAI function tools, and a streamed tool call comes
back as one command line (`click 120 340`), so it goes through the same parser
and safety gate as text.
"""

from __future__ import annotations

from typing import AsyncIterator, Sequence

from ..redact import redact
from ._http import sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .openai_compatible import OpenAICompatibleProvider, tool_call_line

BASE_URL = "https://ai-gateway.vercel.sh/v1"
KEY_ENV = "AI_GATEWAY_API_KEY"


class VercelProvider(OpenAICompatibleProvider):
    vendor = "vercel"

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no Vercel AI Gateway key (set {KEY_ENV})")
        return super().headers()

    def request(
        self, messages: list[Message], images: Sequence[Frame], tools: Sequence[ToolSpec], max_tokens: int
    ) -> dict:
        p = self.payload(messages, images, max_tokens)
        if tools:
            p["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters or {"type": "object", "properties": {}},
                    },
                }
                for t in tools
            ]
            p["tool_choice"] = "auto"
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
            raise ProviderError("no base URL for vercel")
        self.timing = StreamTiming()
        calls: dict[int, dict[str, str]] = {}  # index -> {"name", "arguments"}
        async for ev in sse_json(
            f"{self.base_url}/chat/completions",
            headers=self.headers(),
            payload=self.request(messages, images, tools, max_tokens),
            timing=self.timing,
            base_url=self.base_url,
        ):
            if "error" in ev:
                err = ev["error"]
                msg = err.get("message", "") if isinstance(err, dict) else str(err)
                raise ProviderError(f"vercel error: {redact(msg)[:200]}")
            for choice in ev.get("choices") or []:
                delta = choice.get("delta") or {}
                text = delta.get("content")
                if text:
                    self.timing.mark_token()
                    yield text
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(int(tc.get("index", len(calls))), {"name": "", "arguments": ""})
                    fn = tc.get("function") or {}
                    slot["name"] += fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""
            usage = ev.get("usage")
            if usage:
                self.timing.input_tokens = usage.get("prompt_tokens")
                self.timing.output_tokens = usage.get("completion_tokens")
        for _, call in sorted(calls.items()):
            if call["name"]:
                self.timing.mark_token()
                yield "\n" + tool_call_line(call["name"], call["arguments"], tools) + "\n"
        self.timing.mark_done()


def create(model: str, config) -> VercelProvider:
    return VercelProvider(model, config.api_key("vercel"), config.base_url("vercel") or BASE_URL)
