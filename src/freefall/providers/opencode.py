"""OpenCode Models and OpenCode Go: OpenAI-compatible chat with tools.

Two vendor ids share this adapter and the OpenCode Console API key
(`OPENCODE_API_KEY`):

- `opencode-go:<model>`: OpenCode Go subscription, at
  https://opencode.ai/inference/go/openai/v1
- `opencode:<model>`: OpenCode Models pay as you go, at
  https://opencode.ai/inference/openai/v1

Console translates every paid and Go text model to OpenAI Chat Completions at
`/chat/completions`, so frames travel as `image_url` parts and streamed tool
calls become command lines. Go asks clients to identify themselves with their
own user agent and to send a stable `x-opencode-session` per conversation for
routing and prompt caching.

There is no hardcoded model list: any model id Console lists works, and
`freefall models --provider opencode-go --vision --tools` shows the latest
models that take images and call tools.
"""

from __future__ import annotations

import uuid
from typing import AsyncIterator, Sequence

from ..redact import redact
from ._http import USER_AGENT, sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .openai_compatible import OpenAICompatibleProvider, tool_call_line

KEY_ENV = "OPENCODE_API_KEY"
BASE_URLS = {
    "opencode": "https://opencode.ai/inference/openai/v1",
    "opencode-go": "https://opencode.ai/inference/go/openai/v1",
}


def new_session_id() -> str:
    """One stable long-lived id per conversation (`ses_...`, per OpenCode docs)."""
    return "ses_" + uuid.uuid4().hex


class OpenCodeProvider(OpenAICompatibleProvider):
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "opencode-go"):
        super().__init__(model, api_key, base_url, vendor=vendor)
        self.session_id = new_session_id()

    def headers(self) -> dict[str, str]:
        if not self._key:
            raise ProviderError(f"no OpenCode API key (set {KEY_ENV})")
        h = super().headers()
        # Go asks for the client's own user agent and a stable session id.
        h["user-agent"] = USER_AGENT
        h["x-opencode-session"] = self.session_id
        return h

    def request(
        self, messages: list[Message], images: Sequence[Frame], tools: Sequence[ToolSpec], max_tokens: int
    ) -> dict:
        p = super().payload(messages, images, max_tokens)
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
            raise ProviderError(f"no base URL for {self.vendor}")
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
                raise ProviderError(f"{self.vendor} error: {redact(msg)[:200]}")
            for choice in ev.get("choices") or []:
                delta = choice.get("delta") or {}
                # Reasoning deltas (reasoning_content etc.) are never command
                # lines; only final answer text reaches the parser.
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


def create(model: str, config, vendor: str = "opencode") -> OpenCodeProvider:
    base = config.base_url(vendor) or BASE_URLS.get(vendor, BASE_URLS["opencode"])
    return OpenCodeProvider(model, config.api_key(vendor), base, vendor=vendor)
