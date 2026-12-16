"""Uncached model discovery for a user-selected endpoint. No prompts or frames."""

from __future__ import annotations

import json
import re

from ..catalog import MAX_BYTES
from ..config import DEFAULT_BASE_URLS, Config, split_spec
from ._http import client
from .anthropic import API_VERSION
from .base import ProviderError


def model_id(vendor: str, value: str) -> str:
    """A Gemini model goes in the URL. The other adapters send the ID as JSON."""
    value = value.strip()
    if vendor == "gemini":
        value = value.removeprefix("models/")
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", value):
            return ""
    if not value.isprintable() or len(value) > 512:
        return ""
    return value


def _headers(vendor: str, cfg: Config) -> dict[str, str]:
    headers = {"accept": "application/json"}
    key = cfg.api_key(vendor)
    if vendor == "anthropic":
        headers["anthropic-version"] = API_VERSION
        if key:
            headers["x-api-key"] = key
    elif vendor == "gemini":
        if key:
            headers["x-goog-api-key"] = key
    elif key and not (vendor == "openrouter" and cfg.base_url(vendor) == DEFAULT_BASE_URLS[vendor]):
        headers["authorization"] = f"Bearer {key}"
    return headers


def _page(vendor: str, body: dict) -> tuple[list[str], dict[str, str]]:
    gemini = vendor == "gemini"
    rows = body.get("models" if gemini else "data") if isinstance(body, dict) else None
    if not isinstance(rows, list):
        raise ProviderError("The response has no model list. Check the protocol and URL, or type a model ID.")
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if gemini:
            methods = row.get("supportedGenerationMethods")
            if isinstance(methods, list) and not {"generateContent", "streamGenerateContent"}.intersection(
                item for item in methods if isinstance(item, str)
            ):
                continue
        raw = row.get("name" if gemini else "id")
        if isinstance(raw, str) and (name := model_id(vendor, raw)):
            result.append(name)
    if gemini and body.get("nextPageToken"):
        return result, {"pageToken": body["nextPageToken"]}
    if vendor == "anthropic" and body.get("has_more"):
        return result, {"after_id": body.get("last_id")}
    return result, {}


async def fetch_models(cfg: Config) -> list[str]:
    """Follow vendor cursors only, never response-provided URLs or redirects."""
    vendor, _ = split_spec(cfg.provider)
    base = cfg.base_url(vendor)
    headers = _headers(vendor, cfg)
    params = {}
    seen = set()
    models: dict[str, None] = {}
    remaining = MAX_BYTES
    key = cfg.api_key(vendor)
    for _ in range(100):
        async with client(base).stream(
            "GET", f"{base}/models", headers=headers, params=params, timeout=15, follow_redirects=False
        ) as response:
            if not response.is_success:
                # Error bodies can echo authorization headers and user data.
                raise ProviderError(f"HTTP {response.status_code}")
            data = bytearray()
            async for chunk in response.aiter_bytes():
                remaining -= len(chunk)
                if remaining < 0:
                    raise ProviderError("The model list is too large. Type a model ID instead.")
                data.extend(chunk)
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            raise ProviderError(
                "The service did not return a JSON model list. Check the URL or type a model ID."
            ) from None
        names, params = _page(vendor, body)
        for name in names:
            if not key or key not in name:
                models[name] = None
        if not params:
            if not models:
                raise ProviderError("No usable models found. Check access or type a model ID.")
            return list(models)
        cursor = next(iter(params.values()))
        if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in seen:
            raise ProviderError("Invalid pagination in the model list. Type a model ID instead.")
        seen.add(cursor)
    raise ProviderError("Too many model pages. Type a model ID instead.")
