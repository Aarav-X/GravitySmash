"""Windows control channel: loopback TCP + per-run token."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from contextlib import asynccontextmanager

import pytest

@pytest.fixture(autouse=True)
def windows_transport(monkeypatch):
    from freefall import mcp, server

    for module in (server, mcp):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform="win32"))


def test_windows_control_channel_auth_and_cleanup(monkeypatch, tmp_path):
    from websockets.asyncio.server import serve as listen

    from freefall import server
    from freefall.config import Config

    async def run():
        ready = asyncio.get_running_loop().create_future()

        @asynccontextmanager
        async def capture_port(*args, **kwargs):
            async with listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        control = tmp_path / "control.json"
        monkeypatch.setattr(server, "listen", capture_port)
        monkeypatch.setattr(server, "socket_path", lambda port: control)
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
        try:
            await asyncio.wait_for(ready, 5)
            for _ in range(100):
                if control.exists():
                    break
                await asyncio.sleep(0.01)
            assert control.exists(), "control endpoint file did not appear"
            endpoint = json.loads(control.read_text())
            assert set(endpoint) == {"port", "token"}
            assert len(endpoint["token"]) == 64

            async def ask(payload):
                reader, writer = await asyncio.open_connection("127.0.0.1", endpoint["port"])
                try:
                    writer.write((json.dumps(payload) + "\n").encode())
                    await writer.drain()
                    return json.loads(await reader.readline())
                finally:
                    writer.close()

            assert await ask({"op": "tasks", "token": "wrong"}) == {"error": "unauthorized"}
            assert await ask({"op": "tasks"}) == {"error": "unauthorized"}
            assert await ask({"op": "tasks", "token": endpoint["token"]}) == {"offline": True}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        assert not control.exists()

    asyncio.run(run())


def test_windows_bridge_sends_control_token(monkeypatch, tmp_path):
    import freefall.mcp as mcp

    async def run():
        received = {}

        async def handler(reader, writer):
            received["request"] = json.loads(await reader.readline())
            writer.write(b'{"value": {"ok": true}}\n')
            await writer.drain()
            writer.close()

        listener = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = listener.sockets[0].getsockname()[1]
        control = tmp_path / "control.json"
        control.write_text(json.dumps({"port": port, "token": "a" * 64}))
        monkeypatch.setattr(mcp, "socket_path", lambda _port: control)
        bridge = mcp.Bridge()
        try:
            assert await bridge.call("tasks") == {"ok": True}
            assert received["request"] == {"op": "tasks", "token": "a" * 64}
        finally:
            await bridge.close()
            listener.close()
            await listener.wait_closed()

    asyncio.run(run())


@pytest.mark.parametrize("payload", [
    "not json", "[]", '{"port": 1}', '{"port": 1, "token": ""}',
    json.dumps({"port": 65536, "token": "c" * 64}),
])
def test_windows_bridge_ignores_malformed_endpoint(monkeypatch, tmp_path, payload):
    import freefall.mcp as mcp

    class FakeSession:
        def __init__(self, cfg):
            pass

        async def call(self, op, **args):
            return {"local": op}

        async def close(self):
            pass

    control = tmp_path / "control.json"
    control.write_text(payload)
    monkeypatch.setattr(asyncio, "open_connection", lambda *_a, **_kw: pytest.fail("invalid endpoint"))
    monkeypatch.setattr(mcp, "socket_path", lambda _port: control)
    monkeypatch.setattr(mcp, "load_config", lambda: object())
    monkeypatch.setattr(mcp, "Session", FakeSession)

    async def run():
        bridge = mcp.Bridge()
        try:
            assert await bridge.call("tasks") == {"local": "tasks"}
        finally:
            await bridge.close()

    asyncio.run(run())
