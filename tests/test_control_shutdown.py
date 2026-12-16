import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from websockets.asyncio.client import connect

from freefall import server
from freefall.config import Config


@pytest.fixture
def api():
    return server


def request(payload):
    return SimpleNamespace(readline=AsyncMock(return_value=json.dumps(payload).encode() + b"\n"))


def test_finished_request_is_removed_and_closes_once(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        writer = Mock(drain=AsyncMock())
        await hub.control(request({"op": "tasks"}), writer)
        assert hub.control_tasks == set()
        assert json.loads(writer.write.call_args.args[0]) == {"offline": True}
        writer.close.assert_called_once()

    asyncio.run(run())


def test_shutdown_cancels_concurrent_readers(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        waiting = 0
        ready = asyncio.Event()

        async def read():
            nonlocal waiting
            waiting += 1
            if waiting == 2:
                ready.set()
            await asyncio.Event().wait()

        writers = [Mock(drain=AsyncMock()) for _ in range(2)]
        tasks = [asyncio.create_task(hub.control(SimpleNamespace(readline=read), writer)) for writer in writers]
        async with asyncio.timeout(1):
            await ready.wait()
            assert len(hub.control_tasks) == 2
            await hub.close_control()
        assert all(task.cancelled() for task in tasks)
        assert hub.control_tasks == set()
        for writer in writers:
            writer.close.assert_called_once()
            writer.write.assert_not_called()

    asyncio.run(run())


def test_shutdown_cancels_an_inflight_app_call(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        ready = asyncio.Event()
        cancelled = asyncio.Event()

        async def call(**kwargs):
            ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        app = Mock(call=AsyncMock(side_effect=call))
        hub.sessions.add(app)
        writer = Mock(drain=AsyncMock())
        task = asyncio.create_task(hub.control(request({"op": "observe"}), writer))
        async with asyncio.timeout(1):
            await ready.wait()
            await hub.close_control()
        assert task.cancelled()
        assert cancelled.is_set()
        assert hub.control_tasks == set()
        writer.close.assert_called_once()
        writer.write.assert_not_called()

    asyncio.run(run())


def test_late_requests_are_closed_without_dispatch(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        await hub.close_control()
        hub._control = AsyncMock()
        writer = Mock(drain=AsyncMock())
        await hub.control(request({"op": "tasks"}), writer)
        hub._control.assert_not_awaited()
        writer.close.assert_called_once()
        writer.write.assert_not_called()
        assert hub.control_tasks == set()

    asyncio.run(run())


def test_close_control_never_cancels_its_own_request(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))

        async def call(**kwargs):
            await hub.close_control()
            return "closed"

        hub.sessions.add(Mock(call=AsyncMock(side_effect=call)))
        writer = Mock(drain=AsyncMock())
        async with asyncio.timeout(1):
            await hub.control(request({"op": "tasks"}), writer)
        assert json.loads(writer.write.call_args.args[0]) == {"value": "closed"}
        assert hub.control_tasks == set()
        writer.close.assert_called_once()

    asyncio.run(run())


@pytest.mark.parametrize(
    "exception,message",
    [
        (ValueError("known error"), "known error"),
        (RuntimeError("private details"), "control request failed"),
    ],
)
def test_error_mapping_stays_unchanged(api, exception, message):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        hub.sessions.add(Mock(call=AsyncMock(side_effect=exception)))
        writer = Mock(drain=AsyncMock())
        await hub.control(request({"op": "tasks"}), writer)
        assert json.loads(writer.write.call_args.args[0]) == {"error": message}
        assert hub.control_tasks == set()
        writer.close.assert_called_once()

    asyncio.run(run())


def test_windows_authentication_stays_unchanged(api):
    async def run():
        hub = api.Hub(Config(log_sessions=False))
        writer = Mock(drain=AsyncMock())
        await hub.control(request({"op": "tasks", "token": "wrong"}), writer, token="expected-token")
        assert json.loads(writer.write.call_args.args[0]) == {"error": "unauthorized"}
        assert hub.control_tasks == set()
        writer.close.assert_called_once()

    asyncio.run(run())


@pytest.mark.parametrize("platform", ["posix", "win32"])
def test_serve_shutdown_cancels_pending_observation(monkeypatch, platform):
    if platform == "posix" and sys.platform == "win32":
        pytest.skip("Unix control sockets are unavailable on Windows; TCP control is tested (#974)")

    async def run(directory):
        ready = asyncio.get_running_loop().create_future()
        observing = asyncio.Event()
        hub = server.Hub(Config(provider="fake", decider="fake", log_sessions=False))
        handlers = []
        original_control = hub.control
        original_call = server.Session.call
        original_listen = server.listen
        endpoint = directory / ("control.json" if platform == "win32" else "control.sock")

        async def control(reader, writer, **kwargs):
            handlers.append(asyncio.current_task())
            try:
                await original_control(reader, writer, **kwargs)
            finally:
                writer.close()
                await writer.wait_closed()

        async def call(session, op, **kwargs):
            if op == "observe":
                observing.set()
            return await original_call(session, op, **kwargs)

        @asynccontextmanager
        async def listen(*args, **kwargs):
            async with original_listen(*args, **kwargs) as listener:
                ready.set_result(listener.sockets[0].getsockname()[1])
                yield listener

        hub.control = control
        monkeypatch.setattr(server, "Hub", lambda _, owner_token=None: hub)
        monkeypatch.setattr(server, "socket_path", lambda _: endpoint)
        monkeypatch.setattr(server, "listen", listen)
        monkeypatch.setattr(server.Session, "call", call)
        monkeypatch.setattr(server, "sys", SimpleNamespace(platform=platform))
        app = None
        writer = None
        brain = asyncio.create_task(server.serve("127.0.0.1", 0, hub.cfg))
        try:
            async with asyncio.timeout(3):
                port = await ready
                app = await connect(f"ws://127.0.0.1:{port}/v1/session")
                await app.send(json.dumps({"type": "session.create", "data": {"mode": "dry-run", "modes": []}}))
                while json.loads(await app.recv())["type"] != "session.created":
                    pass
                while not endpoint.exists():
                    await asyncio.sleep(0.005)
                payload = {"op": "observe"}
                if platform == "win32":
                    address = json.loads(endpoint.read_text(encoding="utf-8"))
                    reader, writer = await asyncio.open_connection("127.0.0.1", address["port"])
                    payload["token"] = address["token"]
                else:
                    reader, writer = await asyncio.open_unix_connection(endpoint)
                writer.write(json.dumps(payload).encode() + b"\n")
                await writer.drain()
                await observing.wait()
            brain.cancel()
            async with asyncio.timeout(1):
                await asyncio.gather(brain, return_exceptions=True)
            assert brain.cancelled()
            assert hub.control_tasks == set()
            assert all(handler.done() for handler in handlers)
            assert hub.sessions == set()
            if platform == "win32":
                assert not endpoint.exists()
        finally:
            if writer is not None:
                writer.close()
            for handler in handlers:
                handler.cancel()
            if not brain.done():
                brain.cancel()
            async with asyncio.timeout(5):
                await asyncio.gather(*handlers, return_exceptions=True)
                await asyncio.gather(brain, return_exceptions=True)
                if writer is not None:
                    await writer.wait_closed()
                if app is not None:
                    await app.close()

    with TemporaryDirectory(prefix="ff-control-") as directory:
        asyncio.run(run(Path(directory)))
