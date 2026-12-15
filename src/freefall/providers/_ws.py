"""Proxy and TLS settings shared by provider WebSockets."""

import ssl
from urllib.parse import urlparse

import certifi

from ..config import _is_loopback


def websocket_options(url: str, *, require_tls: bool = True) -> tuple[str, bool | None, ssl.SSLContext | None]:
    """Bypass system proxies for local models only. Preserve remote proxy discovery."""
    parsed = urlparse(url)
    local = _is_loopback(parsed.hostname)
    if local and parsed.scheme == "http":
        url = parsed._replace(scheme="ws").geturl()
    if require_tls and not local and parsed.scheme != "wss":
        raise ValueError("Remote realtime connections require wss://")
    tls = ssl.create_default_context(cafile=certifi.where()) if url.startswith("wss://") else None
    return url, None if local else True, tls
