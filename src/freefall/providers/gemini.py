"""Google Gemini `streamGenerateContent` (SSE) over httpx."""
from __future__ import annotations

import re
from typing import AsyncIterator, Sequence

from ._http import error_detail, sse_json
from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec


def default_thinking(model: str) -> dict | None:
    """Lowest-latency thinking setting for a control loop.

    Gemini 2.x Flash takes `thinkingBudget: 0`; Gemini 3+ rejects budgets on
    some models and uses `thinkingLevel` instead. Pro models keep defaults.
    """
    if "flash" not in model:
        return None
    m = re.search(r"gemini-(\d+)", model)
    major = int(m.group(1)) if m else 2
    return {"thinkingBudget": 0} if major < 3 else {"thinkingLevel": "minimal"}


def build_payload(messages: list[Message], images: Sequence[Frame], max_tokens: int, thinking: dict | None) -> dict:
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    contents: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "model" if m.role == "assistant" else "user"
        contents.append({"role": role, "parts": [{"text": m.content}]})
    if images:
        if not contents or contents[-1]["role"] != "user":
            contents.append({"role": "user", "parts": []})
        parts = [{"inline_data": {"mime_type": f.mime, "data": f.b64()}} for f in images]
        contents[-1]["parts"] = parts + contents[-1]["parts"]
    gen: dict = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    if thinking:
        gen["thinkingConfig"] = dict(thinking)
    payload: dict = {"contents": contents, "generationConfig": gen}
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    return payload


class GeminiProvider:
    supports_images = True
    supports_audio_in = True  # via inline audio parts; the MVP streams text only
    # Gemini writes points on a 0-1000 grid whatever the prompt asks; the brain
    # converts them to the frame's pixels (commands.grid_to_frame).
    coordinate_space = "norm1000"

    def __init__(self, model: str, api_key: str | None, base_url: str, thinking: dict | None | str = "auto"):
        self.model = model.removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        # Flash models think by default; for a control loop latency matters more.
        self.thinking: dict | None = default_thinking(self.model) if thinking == "auto" else (
            thinking if isinstance(thinking, dict) else None)
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        if not self._key:
            raise ProviderError("no Gemini API key (set GEMINI_API_KEY)")
        url = f"{self.base_url}/models/{self.model}:streamGenerateContent?alt=sse"
        headers = {"x-goog-api-key": self._key, "content-type": "application/json"}

        def _has_finish(ev) -> bool:
            if not isinstance(ev, dict):
                return False
            cands = ev.get("candidates")
            if not isinstance(cands, list):
                return False
            return any(isinstance(c, dict) and c.get("finishReason") for c in cands)

        while True:
            self.timing = StreamTiming()
            payload = build_payload(messages, images, max_tokens, self.thinking)
            yielded = False
            try:
                async for ev in sse_json(
                    url,
                    headers=headers,
                    payload=payload,
                    timing=self.timing,
                    base_url=self.base_url,
                    require_terminal=True,
                    terminal_seen=_has_finish,
                    strict_json=True,
                ):
                    if not isinstance(ev, dict):
                        continue
                    if "error" in ev and ev.get("error") is not None:
                        detail = error_detail(ev.get("error"), "status", "message", "code")
                        raise ProviderError(f"Gemini error: {detail[:200]}")
                    raw_cands = ev.get("candidates")
                    cands = raw_cands if isinstance(raw_cands, list) else []
                    for cand in cands:
                        if not isinstance(cand, dict):
                            continue
                        raw_content = cand.get("content")
                        content = raw_content if isinstance(raw_content, dict) else {}
                        raw_parts = content.get("parts")
                        parts = raw_parts if isinstance(raw_parts, list) else []
                        for part in parts:
                            if not isinstance(part, dict):
                                continue
                            text = part.get("text")
                            if text and not part.get("thought"):
                                self.timing.mark_token()
                                yielded = True
                                yield text
                    usage = ev.get("usageMetadata") if isinstance(ev.get("usageMetadata"), dict) else None
                    if usage:
                        self.timing.input_tokens = usage.get("promptTokenCount")
                        self.timing.output_tokens = usage.get("candidatesTokenCount")
            except ProviderError as exc:
                # Some models reject a thinking setting with HTTP 400; drop it once and retry.
                if self.thinking and not yielded and "HTTP 400" in str(exc):
                    self.thinking = None
                    continue
                raise
            self.timing.mark_done()
            return


def create(model: str, config) -> GeminiProvider:
    return GeminiProvider(model, config.api_key("gemini"), config.base_url("gemini"))
