"""Stream text commands from the OpenAI Responses SSE endpoint."""

import json
import os
import uuid
from dataclasses import asdict

import base64

import httpx

from . import _http
from .base import Frame, Message, ProviderError, StreamTiming

# Re-exported (like decide.openai_decisions.client) so tests can patch it.
client = _http.client
_original_pooled_client = _http.client
# Split timeout passed per-request: _http.client() takes no timeout override,
# and its DEFAULT_TIMEOUT is exactly this split (connect/read/write/pool).
_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)


def _pooled_client(base_url=""):
    # A wholesale _http.client monkeypatch (tests) wins; otherwise a
    # module-local `client` patch honoured here, else the pooled client.
    if _http.client is not _original_pooled_client:
        return _http.client(base_url)
    return client(base_url)


def image_part(frame: Frame):
    data = base64.b64encode(frame.jpeg).decode("ascii")
    return {"type": "input_image", "image_url": "data:image/jpeg;base64," + data}


def inputs(messages, images):
    items = [{"role": m.role, "content": m.content} for m in messages]
    if images:
        if not items or items[-1]["role"] != "user":
            items.append({"role": "user", "content": ""})
        text = items[-1]["content"]
        parts = [{"type": "input_text", "text": text}] if text else []
        items[-1]["content"] = parts + [image_part(f) for f in images]
    return items


class OpenAIResponses:
    supports_images = True
    supports_audio_in = False

    def __init__(
        self, model="gpt-6-luna", *, api_key=None, base_url="https://api.openai.com/v1"
    ):
        self.model = model
        self.name = f"openai:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # Stable per-instance prompt-cache routing key (Responses API).
        self._prompt_cache_key = uuid.uuid4().hex

    async def stream(
        self, messages: list[Message], *, images=(), tools=(), max_tokens=800
    ):
        self.timing = StreamTiming()
        cache_key = getattr(self, "_prompt_cache_key", None)
        if not cache_key:
            cache_key = self._prompt_cache_key = uuid.uuid4().hex
        body = {
            "model": self.model,
            "input": inputs(messages, images),
            "stream": True,
            "store": False,
            "max_output_tokens": max_tokens,
            "prompt_cache_key": cache_key,
        }
        if tools:
            body["tools"] = [{"type": "function", **asdict(t)} for t in tools]
        key = self.api_key or os.environ["OPENAI_API_KEY"]
        # Pooled client: warm TLS reused across turns, never closed here.
        # Auth stays per-request. The timeout split is passed per-request
        # because _http.client() accepts no timeout override.
        pooled = _pooled_client(self.base_url)
        async with pooled.stream(
            "POST",
            f"{self.base_url}/responses",
            headers={"Authorization": f"Bearer {key}"},
            json=body,
            timeout=_TIMEOUT,
        ) as response:
            self.timing.mark_headers()
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    self.timing.mark_done()
                    return
                event = json.loads(data)
                kind = event["type"]
                if kind == "response.output_text.delta":
                    self.timing.mark_token()
                    yield event["delta"]
                elif kind == "response.completed":
                    self.timing.mark_done()
                    usage = event["response"].get("usage") or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                    self.timing.output_tokens = usage.get("output_tokens")
                    return
                elif kind in (
                    "error",
                    "response.failed",
                    "response.incomplete",
                    "response.refusal.done",
                ):
                    raise ProviderError(f"OpenAI Responses: {kind}")
            raise ProviderError("Responses stream ended prematurely")


def create(model, config):
    return OpenAIResponses(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
