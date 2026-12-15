"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""
from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from .base import ProviderError, StreamTiming

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
USER_AGENT = "freefall/0.1"

_clients: dict[str, httpx.AsyncClient] = {}


def client(base_url: str = "") -> httpx.AsyncClient:
    """One pooled client per base URL so TLS sessions are reused across turns."""
    c = _clients.get(base_url)
    if c is None or c.is_closed:
        c = httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, headers={"user-agent": USER_AGENT})
        _clients[base_url] = c
    return c


async def aclose_all() -> None:
    for c in list(_clients.values()):
        await c.aclose()
    _clients.clear()


def _safe_error_text(body: bytes, limit: int = 400) -> str:
    """Error message only. Drops account ids and other echoed fields."""
    text = body.decode("utf-8", "replace")
    try:
        data = json.loads(text)
        err = data.get("error", data) if isinstance(data, dict) else data
        if isinstance(err, dict):
            text = str(err.get("message") or err.get("type") or err.get("status") or err)
        elif isinstance(err, list) and err and isinstance(err[0], dict):
            text = str(err[0].get("error", {}).get("message", err[0]))
        else:
            text = str(err)
    except (ValueError, AttributeError):
        pass
    return text[:limit]


async def _sse_data(resp: httpx.Response) -> AsyncIterator[str | None]:
    """Mark event boundaries with None, including a missing final blank line."""
    async for line in resp.aiter_lines():
        if not line:
            yield None
        elif line.startswith("data:"):
            data = line[5:].strip()
            if data == "[DONE]":
                break
            if data:
                yield data
    yield None


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming | None = None,
    base_url: str = "",
) -> AsyncIterator[dict[str, Any]]:
    """POST `payload` and yield each SSE `data:` JSON object as it arrives."""
    c = client(base_url)
    async with c.stream("POST", url, headers=headers, json=payload) as resp:
        if timing:
            timing.mark_headers()
        if resp.status_code >= 400:
            body = await resp.aread()
            raise ProviderError(f"HTTP {resp.status_code} from {httpx.URL(url).host}: {_safe_error_text(body)}")
        pending: list[str] = []
        async for data in _sse_data(resp):
            if data is None:
                if not pending:
                    continue
                raw = "\n".join(pending)
                pending.clear()
            elif pending:
                pending.append(data)
                continue
            else:
                # Some compatible servers omit separators between complete objects.
                raw = data
            try:
                event = json.loads(raw)
            except json.JSONDecodeError as exc:
                # Only an incomplete first line can continue after a newline.
                if data is not None and exc.pos == len(raw):
                    pending.append(data)
                continue
            if isinstance(event, dict):
                yield event


async def post_json(
    url: str, *, headers: dict[str, str], payload: dict[str, Any], base_url: str = "", timeout: float | None = None
) -> dict[str, Any]:
    c = client(base_url)
    resp = await c.post(url, headers=headers, json=payload, timeout=timeout or DEFAULT_TIMEOUT)
    if resp.status_code >= 400:
        raise ProviderError(f"HTTP {resp.status_code} from {httpx.URL(url).host}: {_safe_error_text(resp.content)}")
    return resp.json()
