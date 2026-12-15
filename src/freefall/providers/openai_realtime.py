"""One explicit turn per WebSocket. Audio chunks are raw mono PCM16LE at 24 kHz."""

import asyncio
import base64
import json
import os
import ssl
from dataclasses import asdict
from urllib.parse import urlencode

import certifi
from websockets.asyncio.client import connect

from .base import ProviderError, StreamTiming
from .openai_responses import image_part


def error_text(error) -> str:
    """Safe text for a Realtime `error` payload (str, dict, or missing)."""
    if isinstance(error, str):
        return error or "unknown"
    if isinstance(error, dict):
        value = error.get("code") or error.get("message") or error.get("type")
        return str(value) if value is not None else "unknown"
    if error is None:
        return "unknown"
    return str(error)


# Backwards-friendly private alias.
_error_text = error_text


class OpenAIRealtime:
    supports_images = True
    supports_audio_in = True

    def __init__(
        self,
        model="gpt-realtime-2.1",
        *,
        api_key=None,
        base_url="https://api.openai.com/v1",
    ):
        self.model = model
        self.name = f"openai-realtime:{model}"
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def stream(
        self, messages, *, images=(), tools=(), max_tokens=800, audio=None
    ):
        """Supply a finite async iterable of PCM chunks via audio to stream an utterance."""
        self.timing = StreamTiming()
        key = self.api_key or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise ProviderError("no OpenAI API key (set OPENAI_API_KEY)")
        url = (
            self.base_url.replace("https://", "wss://", 1)
            + "/realtime?"
            + urlencode({"model": self.model})
        )
        async with connect(
            url,
            ssl=ssl.create_default_context(cafile=certifi.where()),
            additional_headers={"Authorization": f"Bearer {key}"},
        ) as ws:
            self.timing.mark_headers()

            async def send(kind, **fields):
                await ws.send(json.dumps({"type": kind, **fields}))

            session = {
                "type": "realtime",
                "output_modalities": ["text"],
                "max_output_tokens": max_tokens,
                "audio": {
                    "input": {
                        "turn_detection": None,
                        "format": {"type": "audio/pcm", "rate": 24000},
                    }
                },
            }
            if tools:
                session["tools"] = [{"type": "function", **asdict(t)} for t in tools]
            instructions = [
                m.content for m in messages if m.role in ("system", "developer")
            ]
            if instructions:
                session["instructions"] = "\n".join(instructions)
            await send("session.update", session=session)
            for message in messages:
                if message.role in ("system", "developer"):
                    continue
                kind = "output_text" if message.role == "assistant" else "input_text"
                await send(
                    "conversation.item.create",
                    item={
                        "type": "message",
                        "role": message.role,
                        "content": [{"type": kind, "text": message.content}],
                    },
                )
            for frame in images:
                await send(
                    "conversation.item.create",
                    item={
                        "type": "message",
                        "role": "user",
                        "content": [image_part(frame)],
                    },
                )
            size = 0
            if audio is not None:
                async for chunk in audio:
                    if chunk:
                        size += len(chunk)
                        await send(
                            "input_audio_buffer.append",
                            audio=base64.b64encode(chunk).decode("ascii"),
                        )
            if size:
                await send("input_audio_buffer.commit")
            await send("response.create")
            while True:
                event = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                if not isinstance(event, dict):
                    continue
                etype = event.get("type")
                if etype == "response.output_text.delta":
                    self.timing.mark_token()
                    yield event.get("delta", "")
                elif etype == "error":
                    raise ProviderError(f"Realtime error: {error_text(event.get('error'))}")
                elif etype == "response.done":
                    self.timing.mark_done()
                    response = event.get("response")
                    status = response.get("status") if isinstance(response, dict) else None
                    if status != "completed":
                        raise ProviderError(f"Realtime response: {status}")
                    return


def create(model, config):
    return OpenAIRealtime(
        model,
        api_key=config.api_key("openai"),
        base_url=config.base_url("openai") or "https://api.openai.com/v1",
    )
