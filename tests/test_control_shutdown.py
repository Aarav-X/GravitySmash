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
from freefall.decide.base import Answer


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
def test_serve_shutdown_does_not_wait_for_cancelled_decision_label(monkeypatch, platform):
    async def run():
        voting = asyncio.Event()
        vote_cancelled = asyncio.Event()
        allow_label = asyncio.Event()
        websocket_closed = asyncio.Event()
        labels = []

        async def send(raw):
            event = json.loads(raw)
            if event["type"] == "computer.label.updated":
                labels.append(event["data"]["label"])
                if event["data"]["label"] == "Listening":
                    await allow_label.wait()

        async def vote(*args, **kwargs):
            voting.set()
            try:
                await asyncio.Event().wait()
            finally:
                vote_cancelled.set()

        class Listener:
            close = Mock()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                self.close()

        @asynccontextmanager
        async def listen(*args, **kwargs):
            try:
                yield None
            finally:
                websocket_closed.set()

        hub = server.Hub(Config(provider="fake", decider="fake", log_sessions=False))
        session = server.Session(hub.cfg, Mock(send=send))
        hub.sessions.add(session)
        listener = Listener()
        monkeypatch.setattr(server, "Hub", lambda _, owner_token=None: hub)
        monkeypatch.setattr(server, "listen", listen)
        monkeypatch.setattr(server, "socket_path", lambda _: Path("fixture-control"))
        monkeypatch.setattr(server, "sys", SimpleNamespace(platform=platform))
        monkeypatch.setattr(server.asyncio, "start_unix_server", AsyncMock(return_value=listener), raising=False)
        monkeypatch.setattr(server, "_start_windows_control", AsyncMock(return_value=listener))
        monkeypatch.setattr(server.session, "get_decider", lambda *_: SimpleNamespace(decide=vote))
        writer = Mock(drain=AsyncMock())
        payload = {"op": "decide", "questions": [{"name": "fixture", "kind": "predicate", "instructions": "Fixture?"}]}
        brain = asyncio.create_task(server.serve("127.0.0.1", 0, hub.cfg))
        control = asyncio.create_task(hub.control(request(payload), writer))
        try:
            async with asyncio.timeout(3):
                await voting.wait()
            brain.cancel()
            done, _ = await asyncio.wait({brain}, timeout=1)
            assert brain in done, "shutdown waited for the cancelled decision's label"
            assert brain.cancelled() and control.cancelled()
            assert vote_cancelled.is_set() and websocket_closed.is_set()
            assert hub.control_tasks == set()
            assert session.status == "Listening"
            assert labels == ["Thinking"]
            writer.close.assert_called_once()
            writer.write.assert_not_called()
        finally:
            allow_label.set()
            for task in (brain, control):
                if not task.done():
                    task.cancel()
            async with asyncio.timeout(3):
                await asyncio.gather(brain, control, return_exceptions=True)
                await session.close()

    asyncio.run(run())


@pytest.mark.parametrize("error", [None, ValueError("fixture failure"), asyncio.CancelledError()])
def test_uncancelled_decision_still_restores_and_notifies_label(monkeypatch, error):
    async def run():
        ws = Mock(send=AsyncMock())
        session = server.Session(Config(provider="fake", decider="fake", log_sessions=False), ws)
        decide = AsyncMock(
            side_effect=error,
            return_value=[Answer("fixture", "predicate", probability=1)],
        )
        monkeypatch.setattr(server.session, "get_decider", lambda *_: SimpleNamespace(decide=decide))
        questions = [{"name": "fixture", "kind": "predicate", "instructions": "Fixture?"}]
        try:
            if error is not None:
                with pytest.raises(type(error)):
                    await session.call("decide", questions=questions)
            else:
                assert (await session.call("decide", questions=questions))[0]["probability"] == 1
            labels = [json.loads(call.args[0])["data"]["label"] for call in ws.send.call_args_list]
            assert labels == ["Thinking", "Listening"]
            assert session.status == "Listening"
            assert not asyncio.current_task().cancelling()
        finally:
            await session.close()

    asyncio.run(run())


def test_shutdown_keeps_drag_cleanup_before_closing_writer(monkeypatch):
    from brain_host import as_brain_host
    from test_elements import client, payload
    from test_gate_round3 import DELETE, LOW, REPORT
    from test_let_go_where_pressed import DRAG, _drive, fast_let_go
    from test_server import send

    as_brain_host(monkeypatch, "macos")
    fast_let_go(monkeypatch)
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps({"risk": LOW, "step_done": 1.0}))

    async def run():
        ran = []
        closing = []
        late_ids = []
        allow_label = asyncio.Event()
        label_sent = asyncio.Event()
        async with client(mode="dry-run", decider="fake", platform="macos") as (ws, session):
            await send(ws, "ax.elements", **payload(REPORT, DELETE))
            await asyncio.sleep(0.05)
            emit = session.emit

            async def stalled_label(kind, **data):
                if kind == "computer.label.updated" and data["label"] == "Listening":
                    label_sent.set()
                    await allow_label.wait()
                if kind == "computer.commands":
                    late_ids.extend(c["cmd_id"] for c in data["cmds"] if c["line"] == DRAG[-1])
                await emit(kind, **data)

            session.emit = stalled_label
            hub = server.Hub(session.cfg)
            hub.sessions.add(session)
            closed_after = []
            writer = Mock(drain=AsyncMock(), close=Mock(side_effect=lambda: closed_after.append(list(ran))))
            control = asyncio.create_task(hub.control(request({"op": "act", "lines": DRAG + ["click 5 5"]}), writer))

            def ack(line, ran):
                if line == DRAG[-1] and not closing:
                    closing.append(asyncio.create_task(hub.close_control()))
                    return False
                return True

            try:
                await _drive(ws, ran, control.done, ack)
                async with asyncio.timeout(1):
                    await asyncio.gather(*closing)
                assert control.cancelled() and session.job.cancelled()
                assert ran == DRAG + [DRAG[0], "release mouse"]
                assert not label_sent.is_set() and session.status == "Listening"
                assert session.held == set() and session.pending == {}
                assert hub.control_tasks == set()
                writer.close.assert_called_once()
                assert closed_after == [DRAG + [DRAG[0], "release mouse"]]
                writer.write.assert_not_called()
                await send(ws, "computer.command.results", results=[dict(cmd_id=late_ids[0], at=1, ok=True)])
                await asyncio.sleep(0.02)
                assert session.pending == {} and hub.control_tasks == set()
            finally:
                allow_label.set()
                if not control.done():
                    control.cancel()
                async with asyncio.timeout(3):
                    await asyncio.gather(control, *closing, return_exceptions=True)

    asyncio.run(run())


def test_interrupted_action_still_notifies_its_uncancelled_caller():
    async def run():
        ws = Mock(send=AsyncMock())
        session = server.Session(Config(provider="fake", decider="fake", log_sessions=False), ws)
        session.status = "Working"
        session.fresh = AsyncMock()
        session.brain = Mock(return_value=SimpleNamespace(raw=AsyncMock(side_effect=asyncio.CancelledError())))
        try:
            with pytest.raises(ValueError, match="interrupted"):
                await session.call("act", lines=["click 5 5"])
            assert not asyncio.current_task().cancelling()
            assert session.job.cancelled() and session.status == "Listening"
            labels = [json.loads(call.args[0])["data"]["label"] for call in ws.send.call_args_list]
            assert labels == ["Listening"]
        finally:
            await session.close()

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
