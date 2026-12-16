"""Offline session queue tests. No client, capture, audio device or provider service."""

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager, closing
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server.session import HEADER, Session
from freefall.tasks.queue import RequestQueue, follow_up
from brain_host import as_brain_host
from test_protocol_spec import FakeWS, client_says
from test_routines import app, send_plan


def event(kind, **data):
    return json.dumps(dict(type=kind, data=data))


@asynccontextmanager
async def session(monkeypatch, path=":memory:"):
    store = sqlite3.connect(path)
    s = Session(
        Config(provider="fake", decider="fake", stt="fake:After that, check calendar"),
        ws=object(),
        queue=RequestQueue(store),
    )
    image = BytesIO()
    Image.new("RGB", (128, 96)).save(image, "JPEG")
    s.media(HEADER.pack(1, 0, 1) + image.getvalue())
    models = []

    def model(*args):
        models.append(FakeProvider(script='done "ok"\n'))
        return models[-1]

    monkeypatch.setattr("freefall.server.session.get_provider", model)

    async def emit(kind, **data):
        if kind == "computer.commands":
            for cmd in data["cmds"]:
                assert cmd["mode"] == "dry-run"
                s.resolve(cmd["cmd_id"], dict(ok=True, at=1))

    s.emit = emit
    try:
        async with asyncio.timeout(5):
            yield s, models
    finally:
        await s.close()
        store.close()


def test_queue_and_routines_negotiate_independently(tmp_path):
    async def run():
        ws, sent = FakeWS(), []
        s = Session(Config(data_dir=str(tmp_path), provider="fake", decider="fake"), ws)
        try:
            await s.create(
                dict(
                    mode="dry-run",
                    modes=[],
                    target_app="FixtureApp",
                    capabilities=["routines", "task.queue"],
                    queue_key="a" * 32,
                )
            )
            assert ws.text[0]["data"]["routines"] is True
            assert ws.text[-1]["type"] == "queue.updated"
            await client_says(s, "routines.set", sent, routines=[dict(name="weekly report", plan=send_plan())])
            await client_says(s, "queue.add", sent, text="run weekly report")
            assert "weekly report" in s.routines
            snapshot = ws.text[-1]
            assert snapshot["data"]["items"][0]["text"] == "run weekly report"
            await client_says(s, "routines.set", sent, routines=[])
            assert not s.routines and s.job is None
            assert ws.text[-1] == snapshot and s.queue.pending()[0].text == "run weekly report"
        finally:
            await s.close()

    asyncio.run(run())


def test_private_store_contains_only_the_queue(tmp_path):
    from freefall.tasks.queue import open_queue_store

    db = open_queue_store(str(tmp_path), "a" * 32)
    try:
        RequestQueue(db)
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
        assert tables.fetchall() == [("pending_requests",)]
    finally:
        db.close()


def test_posix_queue_refuses_an_unverifiable_owner(monkeypatch, tmp_path):
    from freefall.tasks import queue

    monkeypatch.setattr(queue, "os", SimpleNamespace(name="posix"))
    with pytest.raises(ValueError, match="queue directory must be private"):
        queue.open_queue_store(str(tmp_path), "a" * 32)
    assert not list((tmp_path / "queues").iterdir())


def test_missing_task_cannot_start_a_queued_turn(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, _):
            with pytest.raises(ValueError, match="unknown task"):
                await s.start("check mail", key=999, user=True)
            assert s.job is None and s.current is None
            assert not s.user_tasks and not s.queue.pending()

    asyncio.run(run())


def test_only_explicit_prefixes():
    for text in ("then", "after that ", "thenext", "after thatched", "open then close"):
        assert follow_up(text) is None
    assert follow_up("  THEN: do this") == "do this"


def test_typed_and_transcribed_fifo(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            ready = asyncio.Event()
            s.fresh = ready.wait
            await s.receive(event("input.text.append", text="check mail", pointer={"x": 1, "y": 2}))
            first = s.job
            await s.receive(event("input.text.append", text="then check news", pointer={"x": 9, "y": 9}))
            await s.listen(b"\x00\x10\x00\xf0" * 24000)
            for text, replay in [("interrupt", False), ("then replay", True)]:
                with pytest.raises(ValueError, match="busy"):
                    await s.receive(event("input.text.append", text=text, replay=replay))
            assert [r.text for r in s.queue.pending()] == ["check news", "check calendar"]
            assert "check news" not in s.tasks.summary()
            assert len(models) == 1
            ready.set()
            await first
            await s.job
            await s.job
            assert [t.title for t in s.tasks.list("done")] == ["check mail", "check news", "check calendar"]
            assert len(models) == 3 and all(m.calls for m in models)
            assert not s.stopped and not s.queue.pending()

    asyncio.run(run())


@pytest.mark.parametrize("text", ["then click", "after that scroll down"])
def test_queue_never_transfers_a_pointer(monkeypatch, text):
    async def run():
        async with session(monkeypatch) as (s, _):
            display = s.ring.newest().meta.get("display")
            s.displays = {display: dict(origin=[0, 0], width_pt=128, height_pt=96)}
            send = s.emit
            lines, errors, snapshots = [], [], []

            async def record(kind, **data):
                if kind == "computer.commands":
                    lines.extend(cmd["line"] for cmd in data["cmds"])
                elif kind == "error":
                    errors.append(data["message"])
                elif kind == "queue.updated":
                    snapshots.append(data)
                await send(kind, **data)

            s.emit = record
            await s.receive(event("input.text.append", text="click", pointer={"x": 10, "y": 20}))
            first = s.job
            await s.receive(event("input.text.append", text=text, pointer={"x": 90, "y": 80}))
            await first
            await s.job
            await asyncio.gather(*s.queue_updates)
            assert snapshots[0]["items"] and not snapshots[-1]["items"]
            if text == "then click":
                assert lines == ["click 10 20"]
                assert len(errors) == 1 and "pointer" in errors[0] and snapshots[-1]["paused"]
            else:
                assert lines == ["click 10 20", "scroll 64 48 0 360"] and not errors

    asyncio.run(run())


def test_escape_then_restart_needs_resume(monkeypatch, tmp_path):
    async def run():
        path = tmp_path / "tasks.sqlite"
        async with session(monkeypatch, path) as (s, models):
            s.fresh = asyncio.Event().wait
            await s.start("check mail", user=True)
            await s.start("then check calendar", user=True)
            await s.receive(event("computer.input.nack", scope="escape"))
            assert s.job.cancelled() and s.queue.paused and s.stopped == {1}
            assert len(models) == 1
        async with session(monkeypatch, path) as (s, models):
            assert s.queue.paused and s.job is None
            await s.start("check weather", user=True)
            await s.job
            assert len(models) == 1 and s.queue.paused
            s.resume_queue()
            await s.job
            assert [t.title for t in s.tasks.list("done")] == ["check weather", "check calendar"]
            assert not s.queue.pending()

    asyncio.run(run())


def test_pause_reorder_cancel_and_context_change(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            await s.start("check mail", user=True)
            for item in ("one", "two", "three"):
                await s.start("then " + item, user=True)
            s.queue.paused = True
            await s.job
            a, b, c = s.queue.pending()
            with pytest.raises(ValueError):
                s.queue.reorder([a.id, a.id, b.id])
            s.queue.reorder([c.id, b.id, a.id])
            s.queue.remove(b.id)
            s.target_app = "Different"
            s.resume_queue()
            assert s.queue.paused and len(models) == 1
            assert s.queue.pending() == [c, a]
            s.target_app = None
            s.resume_queue()
            await s.job
            await s.job
            assert [t.title for t in s.tasks.list("done")] == ["check mail", "three", "one"]

    asyncio.run(run())


def test_instant_then_planner(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            await s.start("scroll down", user=True)
            await s.start("then check calendar", user=True)
            assert not models
            await s.job
            await s.job
            assert not s.stopped and len(models) == 1
            assert [t.title for t in s.tasks.list("done")] == ["scroll down", "check calendar"]

    asyncio.run(run())


def test_queued_routine_asks_again_and_denial_pauses_the_queue(monkeypatch, tmp_path):
    async def run(store):
        async with app(tmp_path, monkeypatch, mode="background") as client:
            s = client.session
            s.queue = RequestQueue(store)
            await client.register(send_plan())
            client.approve = None
            await client.receive("input.text.append", text="run weekly report")
            first = s.job
            await asyncio.wait_for(client.blocked.wait(), 2)
            await client.receive("input.text.append", text="then run weekly report")
            await client.receive("input.text.append", text="then check calendar")
            # Approve only the first run. The queued replay must ask for itself.
            client.approve = False
            confirm = client.data("confirm.request")[0]
            await client.receive("confirm.reply", confirm_id=confirm["confirm_id"], approved=True)
            await first
            await s.job
            assert len(client.data("confirm.request")) == 2
            assert client.lines == ["press #3"]
            assert s.stopped == {2} and s.queue.paused
            assert [r.text for r in s.queue.pending()] == ["check calendar"]

    with closing(sqlite3.connect(":memory:")) as store:
        asyncio.run(run(store))


def test_guard_blocks_handoff(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            await s.start("check mail", user=True)
            await s.start("then check calendar", user=True)
            monkeypatch.setattr(s, "guard_tripped", lambda: True)
            await s.job
            assert s.queue.paused and len(models) == 1
            assert [r.text for r in s.queue.pending()] == ["check calendar"]
            with pytest.raises(ValueError):
                s.resume_queue()

    asyncio.run(run())


def test_queued_request_requires_its_own_confirmation(monkeypatch):
    as_brain_host(monkeypatch, "windows")
    # The first task must be verified before the queue can ask about the next one.
    monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", '{"step_done": 1.0}')

    async def run():
        async with session(monkeypatch) as (s, _):
            s.mode = "background"
            s.modes.add(s.mode)
            s.platform = "windows"
            s.target_app = "FixtureApp"
            scripts = iter(['done "ready"\n', "press shift+del\n"])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: FakeProvider(script=next(scripts)))
            confirmations, commands = [], []

            async def reply(kind, **data):
                if kind == "confirm.request":
                    confirmations.append(s.current)
                    await s.receive(event("confirm.reply", confirm_id=data["confirm_id"], approved=False))
                if kind == "computer.commands":
                    for cmd in data["cmds"]:
                        commands.append(cmd["line"])
                        s.resolve(cmd["cmd_id"], dict(ok=True, at=1))

            s.emit = reply
            await s.start("check mail", user=True)
            await s.receive(event("queue.add", text="remove the selection"))
            await s.receive(event("queue.add", text="check news"))
            await s.job
            await s.job
            assert confirmations == [2]
            assert "press shift+del" not in commands
            assert s.queue.paused and [r.text for r in s.queue.pending()] == ["check news"]

    asyncio.run(run())


def test_stop_after_handoff_before_next_planner_runs(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            await s.start("check mail", user=True)
            await s.start("then check calendar", user=True)
            # Stop cancels the next job even if the handoff has already scheduled it.
            await s.job
            await s.stop()
            assert s.queue.paused and s.current is None
            assert len(models) == 2 and not models[1].calls

    asyncio.run(run())


def test_queue_is_opt_in(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            s.queue = None
            await s.start("check mail", user=True)
            with pytest.raises(ValueError, match="busy"):
                await s.start("then check calendar", user=True)
            await s.job
            assert len(models) == 1

    asyncio.run(run())


def test_failed_dequeue_never_runs_request(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            await s.start("check mail", user=True)
            await s.start("then check calendar", user=True)

            def fail(key):
                raise OSError("storage unavailable")

            monkeypatch.setattr(s.queue, "remove", fail)
            await s.job
            await asyncio.gather(s.job, return_exceptions=True)
            assert s.queue.paused and s.current is None
            assert [r.text for r in s.queue.pending()] == ["check calendar"]
            assert not models[1].calls

    asyncio.run(run())


def test_guide_refusal_pauses_following_requests(monkeypatch):
    async def run():
        async with session(monkeypatch) as (s, models):
            s.modes.add("guide")
            s.mode = "guide"
            await s.start("scroll down", user=True)
            await s.start("then check calendar", user=True)
            await s.job
            assert s.stopped == {1} and s.queue.paused and not models
            assert [r.text for r in s.queue.pending()] == ["check calendar"]

    asyncio.run(run())
