"""Small shared HTTP helpers for adapters (httpx only, no vendor SDKs)."""
from __future__ import annotations

import asyncio
import json
import random
from typing import Any, AsyncIterator, Callable

import httpx

from .base import ProviderError, StreamTiming


class IncompleteStream(ProviderError):
    """The SSE stream ended before its terminal marker arrived."""


def error_detail(error, *fields, default="unknown"):
    """Best-effort text from an error payload of unknown shape.

    Providers variously send a string, a dict, a list, or a dict missing the
    keys we hope for; never assume a `.get(...)` chain works.
    """
    if error is None:
        return default
    if isinstance(error, str):
        return error or default
    if isinstance(error, dict):
        for f in fields:
            v = error.get(f)
            if v not in (None, ""):
                return str(v)
        nested = error.get("error")
        if nested is not None and nested is not error:
            return error_detail(nested, *fields, default=default)
        for f in ("message", "type", "status", "code", "detail"):
            v = error.get(f)
            if v not in (None, ""):
                return str(v)
        return default
    if isinstance(error, (list, tuple)) and error:
        return error_detail(error[0], *fields, default=default)
    return str(error)

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=30.0, pool=10.0)
USER_AGENT = "freefall/0.1"

_clients: dict[str, httpx.AsyncClient] = {}


def client(base_url: str = "") -> httpx.AsyncClient:
    """One pooled client per base URL so TLS sessions are reused across turns."""
    c = _clients.get(base_url)
    if c is None or c.is_closed:
        c = httpx.AsyncClient(
            timeout=DEFAULT_TIMEOUT,
            headers={"user-agent": USER_AGENT},
            http2=True,
            limits=httpx.Limits(max_keepalive_connections=10, keepalive_expiry=60.0),
        )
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
        elif isinstance(err, list) and err:
            text = error_detail(err[0], "message", "type", "status", "code")
        else:
            text = str(err)
    except (ValueError, AttributeError):
        pass
    return text[:limit]


RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3  # initial try + 2 retries, only before anything was yielded


def _backoff_delay(attempt: int, retry_after: str | None = None) -> float:
    if retry_after is not None:
        try:
            return min(float(retry_after), 30.0)
        except (TypeError, ValueError):
            pass
    return min(0.5 * (2 ** attempt), 4.0) + random.uniform(0, 0.25)


class _RetryBeforeYield(Exception):
    def __init__(self, delay: float, detail: str):
        super().__init__(detail)
        self.delay = delay
        self.detail = detail


async def _sse_once(url, headers, payload, timing, base_url, terminal_seen, strict_json, state):
    """One SSE attempt. Raises _RetryBeforeYield on a retryable failure that
    happened before any event was yielded (state tracks that)."""
    c = client(base_url)
    host = httpx.URL(url).host
    try:
        async with c.stream("POST", url, headers=headers, json=payload) as resp:
            if timing:
                timing.mark_headers()
            if resp.status_code in RETRY_STATUS and not state["yielded"]:
                detail = f"HTTP {resp.status_code} from {host}"
                delay = _backoff_delay(state["attempt"], resp.headers.get("retry-after"))
                try:
                    await resp.aread()
                except Exception:
                    pass
                raise _RetryBeforeYield(delay, detail)
            if resp.status_code >= 400:
                body = await resp.aread()
                raise ProviderError(f"HTTP {resp.status_code} from {host}: {_safe_error_text(body)}")
            async for line in resp.aiter_lines():
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        state["terminal"] = True
                        break
                    try:
                        ev = json.loads(data)
                    except json.JSONDecodeError as exc:
                        if strict_json:
                            raise ProviderError(f"malformed SSE JSON from {host}: {exc}") from exc
                        continue
                    if terminal_seen is not None:
                        try:
                            if terminal_seen(ev):
                                state["terminal"] = True
                        except Exception:
                            pass
                    state["yielded"] = True
                    yield ev
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        if not state["yielded"]:
            raise _RetryBeforeYield(_backoff_delay(state["attempt"]), f"connect to {host} failed: {exc}") from exc
        raise


async def sse_json(
    url: str,
    *,
    headers: dict[str, str],
    payload: dict[str, Any],
    timing: StreamTiming | None = None,
    base_url: str = "",
    require_terminal: bool = False,
    terminal_seen: Callable[[Any], bool] | None = None,
    strict_json: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    """POST `payload` and yield each SSE `data:` JSON object as it arrives.

    Backward-compatible defaults: EOF without a terminal marker returns
    silently and malformed JSON lines are skipped. With `require_terminal`,
    EOF before `[DONE]` or an event for which `terminal_seen(event)` is true
    raises `IncompleteStream`; with `strict_json`, malformed JSON raises
    `ProviderError` instead of being silently dropped.

    Transient failures (429/5xx/connect errors) are retried with bounded
    backoff ONLY before the first event was yielded ? retrying after a
    partial stream could double-execute commands already dispatched.
    """
    state = {"yielded": False, "terminal": False, "attempt": 0}
    host = httpx.URL(url).host
    for attempt in range(MAX_ATTEMPTS):
        state.update(attempt=attempt, yielded=False, terminal=False)
        try:
            async for ev in _sse_once(url, headers, payload, timing, base_url, terminal_seen, strict_json, state):
                yield ev
        except _RetryBeforeYield as r:
            if attempt + 1 >= MAX_ATTEMPTS:
                raise ProviderError(f"{r.detail} (after {MAX_ATTEMPTS} attempts)") from r
            await asyncio.sleep(r.delay)
            continue
        if require_terminal and not state["terminal"]:
            if not state["yielded"] and attempt + 1 < MAX_ATTEMPTS:
                await asyncio.sleep(_backoff_delay(attempt))
                continue
            raise IncompleteStream(f"SSE stream from {host} ended before its terminal marker")
        return


async def post_json(
    url: str, *, headers: dict[str, str], payload: dict[str, Any], base_url: str = "", timeout: float | None = None
) -> dict[str, Any]:
    """One POST, JSON reply. Retries transient 429/5xx/connect failures
    (bounded backoff); other 4xx and read timeouts raise immediately."""
    c = client(base_url)
    host = httpx.URL(url).host
    last = "request failed"
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = await c.post(url, headers=headers, json=payload, timeout=timeout or DEFAULT_TIMEOUT)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            last = f"connect to {host} failed: {exc}"
            if attempt + 1 < MAX_ATTEMPTS:
                await asyncio.sleep(_backoff_delay(attempt))
                continue
            raise ProviderError(f"{last} (after {MAX_ATTEMPTS} attempts)") from exc
        if resp.status_code in RETRY_STATUS and attempt + 1 < MAX_ATTEMPTS:
            await asyncio.sleep(_backoff_delay(attempt, resp.headers.get("retry-after")))
            continue
        if resp.status_code >= 400:
            raise ProviderError(f"HTTP {resp.status_code} from {host}: {_safe_error_text(resp.content)}")
        return resp.json()
    raise ProviderError(f"{last} (after {MAX_ATTEMPTS} attempts)")
