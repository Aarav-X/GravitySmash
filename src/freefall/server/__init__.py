"""WebSocket sessions and an owner-only local control channel."""

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import struct
import sys
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from .dispatch import DryRunOnly
from .session import Session

MAX_SESSIONS = 8
logger = logging.getLogger(__name__)


def is_loopback(host) -> bool:
    """Loopback bind hosts only, mirroring point.dexter.is_loopback."""
    if not host:
        return False
    if str(host).lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host)).is_loopback
    except ValueError:
        return False  # any other name may resolve off this machine


def _brain_token(cfg) -> str:
    return str(getattr(cfg, "brain_token", "") or "").strip()


def serve_refusal(host, cfg) -> str | None:
    """Why serve must refuse this bind, or None. Non-loopback needs a real token."""
    if is_loopback(host):
        return None
    if len(_brain_token(cfg)) >= 32:
        return None
    return (
        f"refusing to serve on non-loopback host {host!r} without a brain token "
        "of at least 32 characters (set FREEFALL_BRAIN_TOKEN)"
    )


def _header_value(headers, name):
    """One header value from websockets Headers, a dict, or (name, value) pairs."""
    if headers is None:
        return None
    if isinstance(headers, dict):
        lowered = name.lower()
        values = [v for k, v in headers.items() if isinstance(k, str) and k.lower() == lowered]
        return values[0] if len(values) == 1 else None
    get_all = getattr(headers, "get_all", None)
    if callable(get_all):
        try:
            values = get_all(name)
        except Exception:
            return None
        return values[0] if len(values) == 1 else None
    get = getattr(headers, "get", None)
    if callable(get):
        try:
            return get(name)
        except Exception:
            return None
    try:
        pairs = [(str(k).lower(), v) for k, v in headers]
    except Exception:
        return None
    values = [v for k, v in pairs if k == name.lower()]
    return values[0] if len(values) == 1 else None


def _authorized(cfg, request_or_ws) -> bool:
    """True when no token is configured (legacy) or the Bearer token matches."""
    token = _brain_token(cfg)
    if not token:
        return True
    headers = getattr(request_or_ws, "headers", None)
    if headers is None:
        headers = request_or_ws
    value = _header_value(headers, "Authorization")
    if not isinstance(value, str):
        return False
    scheme, sep, presented = value.partition(" ")
    return bool(sep) and scheme.lower() == "bearer" and hmac.compare_digest(
        presented.strip().encode("utf-8"), token.encode("utf-8")
    )


def _reject(connection, status, text):
    respond = getattr(connection, "respond", None)
    if callable(respond):
        return respond(status, text)
    from websockets.datastructures import Headers as WsHeaders
    from websockets.http11 import Response

    reason = "Unauthorized" if status == 401 else "Service Unavailable"
    return Response(status, reason, WsHeaders(), text.encode("utf-8"))


def socket_path(port):
    directory = Path.home() / ".freefall"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory / f"control-{port}.sock"


class Hub:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sessions = set()

    def process_request(self, connection, request):
        """websockets 15 hook: 401 on bad/missing Bearer token, 503 over the cap."""
        if not _authorized(self.cfg, request):
            return _reject(connection, 401, "unauthorized\n")
        if len(self.sessions) >= MAX_SESSIONS:
            return _reject(connection, 503, "too many sessions\n")
        return None

    async def websocket(self, ws):
        request = getattr(ws, "request", None)
        path = getattr(request, "path", None) if request is not None else None
        if path is not None and path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        # Defense in depth for servers started without process_request
        # (e.g. unix_serve(hub.websocket, ...) in tests).
        if not _authorized(self.cfg, request if request is not None else ws):
            await ws.close(1008, "unauthorized")
            return
        if len(self.sessions) >= MAX_SESSIONS:
            await ws.close(1008, "too many sessions")
            return
        s = Session(self.cfg, ws)
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            await s.create(first["data"])
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if not self.sessions:
                result = {"offline": True}
            elif len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            else:
                result = {"value": await next(iter(self.sessions)).call(**req)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


async def serve(host, port, cfg):
    hub = Hub(cfg)
    refusal = serve_refusal(host, cfg)
    if refusal:
        raise ValueError(refusal)
    if not _brain_token(cfg):
        msg = (
            "WARNING: no FREEFALL_BRAIN_TOKEN configured; serving UNAUTHENTICATED "
            "on a loopback bind only. Anyone who can reach this port can drive "
            "this brain. Set FREEFALL_BRAIN_TOKEN to require authentication."
        )
        logger.warning(msg)
        print(msg, file=sys.stderr, flush=True)
    from ..providers._http import aclose_all

    try:
        async with listen(
            hub.websocket, host, port, max_size=8 << 20, origins=[None],
            process_request=hub.process_request,
        ):
            async with await asyncio.start_unix_server(hub.control, socket_path(port)):
                await asyncio.Future()
    finally:
        await aclose_all()
