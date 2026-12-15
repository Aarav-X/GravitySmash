"""WebSocket sessions and an owner-only local control channel.

POSIX uses a unix-domain socket under ~/.freefall. Windows has no asyncio
unix-server support, so it binds a loopback TCP port and writes the ephemeral
port plus a random per-run bearer token to ~/.freefall/control-<port>.json,
protected by the user's profile ACLs.
"""

import asyncio
import hmac
import json
import os
import secrets
import struct
import sys
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from .dispatch import DryRunOnly
from .session import Session


def socket_path(port):
    directory = Path.home() / ".freefall"
    if sys.platform == "win32":
        directory.mkdir(parents=True, exist_ok=True)
        return directory / f"control-{port}.json"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory / f"control-{port}.sock"


class Hub:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sessions = set()

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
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

    async def control_result(self, req):
        try:
            if not isinstance(req, dict):
                raise ValueError("invalid control request")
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
        return result

    async def control(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            result = await self.control_result(req)
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


class _WindowsControl:
    def __init__(self, server, path):
        self.server = server
        self.path = path

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.server.close()
        await self.server.wait_closed()
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass
        return False


async def _start_windows_control(hub, path):
    """Loopback TCP control server authenticated by a random per-run token."""
    token = secrets.token_hex(32)

    async def handle(reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if not isinstance(req, dict) or not hmac.compare_digest(str(req.get("token", "")), token):
                result = {"error": "unauthorized"}
            else:
                result = await hub.control_result({k: v for k, v in req.items() if k != "token"})
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, limit=16 << 20)
    try:
        endpoint_port = server.sockets[0].getsockname()[1]
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps({"port": endpoint_port, "token": token}))
        os.replace(tmp, path)
    except BaseException:
        server.close()
        await server.wait_closed()
        raise
    return _WindowsControl(server, path)


async def serve(host, port, cfg):
    hub = Hub(cfg)
    path = socket_path(port)
    async with listen(hub.websocket, host, port, max_size=8 << 20, origins=[None]):
        if sys.platform == "win32":
            async with await _start_windows_control(hub, path):
                await asyncio.Future()
        else:
            async with await asyncio.start_unix_server(hub.control, path):
                await asyncio.Future()
