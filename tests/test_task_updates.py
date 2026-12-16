"""Per-task updates on one connection, using the real in-memory task store."""

import asyncio
import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.server.session import Session


@asynccontextmanager
async def session():
    s = Session(Config(provider="fake", decider="fake"), ws=object())
    s.emit = AsyncMock()
    try:
        yield s
    finally:
        await s.close()


def take_updates(s):
    rows = [call.kwargs for call in s.emit.await_args_list if call.args == ("task.updated",)]
    s.emit.reset_mock()
    return rows


def test_late_client_gets_one_snapshot_then_only_changes():
    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        try:
            first = s.tasks.add("first")
            second = s.tasks.add("second")
            s.user_tasks.add(first.id)
            s.stopped.add(second.id)
            await s.publish_tasks()
            s.local, s.ws, s.emit = False, object(), AsyncMock()
            await s.publish_tasks()
            assert take_updates(s) == [s.describe(first), s.describe(second)]
            with patch.object(s.tasks, "list", side_effect=AssertionError("repeated snapshot")):
                s.stopped.discard(second.id)
                s.user_tasks.add(second.id)
                await s.publish_tasks()
                assert take_updates(s) == [s.describe(second)]
                s.tasks.done(first.id)
                await s.publish_tasks()
                assert take_updates(s) == [s.describe(s.tasks.get(first.id))]
        finally:
            await s.close()

    asyncio.run(run())


def test_new_task_does_not_replay_completed_tasks_or_read_their_notes():
    async def run():
        async with session() as s:
            old = s.tasks.add("first")
            s.tasks.done(old.id)
            await s.publish_tasks()
            assert take_updates(s) == await s.call("tasks")

            new = s.tasks.add("second")
            with patch.object(s.tasks, "notes", wraps=s.tasks.notes) as notes:
                await s.publish_tasks()
                await s.publish_tasks()
                notes.assert_called_once_with(new.id)
            first, second = await s.call("tasks")
            assert first["state"] == "done" and second["state"] == "active"
            assert take_updates(s) == [second]

    asyncio.run(run())


def test_single_update_cost_is_independent_of_completed_history():
    async def run():
        async with session() as s:
            for i in range(1000):
                s.tasks.done(s.tasks.add(str(i)).id)
            await s.publish_tasks()
            assert len(take_updates(s)) == 1000
            # Count VM instructions, including any scans hidden inside SQL.
            steps = 0

            def count():
                nonlocal steps
                steps += 1

            s.tasks.db.set_progress_handler(count, 1)
            s.tasks.note_for(5, "only this task")
            await s.publish_tasks()
            assert take_updates(s) == [s.describe(s.tasks.get(5))]
            await s.publish_tasks()
            assert take_updates(s) == []
            task = s.tasks.add("next", activate=True)
            await s.publish_tasks()
            assert take_updates(s) == [s.describe(task)]
            assert s.tasks.summary() == f"#{task.id} [active] next"
            assert steps < 1500

    asyncio.run(run())


def test_edits_during_successful_send_are_not_acknowledged_too_early():
    async def run():
        async with session() as s:
            first = s.tasks.add("first")
            second = s.tasks.add("second")

            async def changed(kind, **data):
                if data["task_id"] == first.id:
                    s.tasks.activate(second.id)
                    s.tasks.note_for(first.id, "changed in flight")

            s.emit.side_effect = changed
            await s.publish_tasks()
            s.emit.side_effect = None
            delivered = {row["task_id"]: row for row in take_updates(s)}
            await s.publish_tasks()
            delivered.update((row["task_id"], row) for row in take_updates(s))
            assert list(delivered.values()) == await s.call("tasks")
            await s.publish_tasks()
            assert not take_updates(s)

    asyncio.run(run())


def test_updates_include_both_sides_of_a_switch_and_note_and_origin_changes():
    async def run():
        async with session() as s:
            first = s.tasks.add("first")
            second = s.tasks.add("second")
            await s.publish_tasks()
            assert take_updates(s) == await s.call("tasks")
            s.tasks.activate(second.id)
            await s.publish_tasks()
            assert take_updates(s) == await s.call("tasks")

            s.tasks.note_for(first.id, "note on the queued task")
            await s.publish_tasks()
            assert take_updates(s) == [await s.call("task_status", id=first.id)]
            s.user_tasks.add(second.id)
            await s.publish_tasks()
            assert take_updates(s) == [await s.call("task_status", id=second.id)]

            for op, state in [("task.dismiss", "stopped"), ("task.finish", "done")]:
                await s.receive(json.dumps({"type": op, "data": {"task_id": first.id}}))
                row = await s.call("task_status", id=first.id)
                assert row["state"] == state
                assert take_updates(s) == [row]

    asyncio.run(run())


def test_retry_only_the_undelivered_task():
    async def run():
        async with session() as s:
            s.tasks.add("first")
            pending = s.tasks.add("second")
            later = s.tasks.add("third")
            s.emit.side_effect = [None, ConnectionError]
            with pytest.raises(ConnectionError):
                await s.publish_tasks()
            take_updates(s)
            s.emit.side_effect = None
            await s.publish_tasks()
            assert take_updates(s) == [s.describe(pending), s.describe(later)]

    asyncio.run(run())


def test_note_added_during_delivery_survives_cancellation():
    async def run():
        async with session() as s:
            task = s.tasks.add("first")
            await s.publish_tasks()
            take_updates(s)
            s.tasks.note("one")
            entered = asyncio.Event()

            async def blocked(*args, **kwargs):
                entered.set()
                await asyncio.Future()

            s.emit.side_effect = blocked
            async with asyncio.timeout(3):
                sending = asyncio.create_task(s.publish_tasks())
                await entered.wait()
                s.tasks.note("two")
                retry = asyncio.create_task(s.publish_tasks())
                await asyncio.sleep(0)
                assert s.emit.await_count == 1
                s.emit.side_effect = None
                sending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await sending
                await retry
            assert [row["notes"] for row in take_updates(s)] == [["one"], ["one", "two"]]
            assert s.tasks.notes(task.id) == ["one", "two"]

    asyncio.run(run())


def test_live_status_reads_notes_only_for_the_last_eight_in_task_order():
    async def run():
        async with session() as s:
            agent = LiveAgent(s, None, None, None)
            assert await agent.tool_task() == {"ok": True, "tasks": []}
            for i in range(12):
                t = s.tasks.add(str(i))
                s.tasks.note(str(i), t.id)
            expected = (await s.call("tasks"))[-8:]
            with patch.object(s.tasks, "notes", wraps=s.tasks.notes) as notes:
                assert await agent.tool_task() == {"ok": True, "tasks": expected}
                assert notes.call_count == len(expected)

    asyncio.run(run())


def test_routine_payload_goes_out_even_after_done_was_sent():
    # Dev keeps a routine candidate on the completed task's update (#539 port):
    # the delta must not swallow it because "done" was already published.
    from types import SimpleNamespace

    async def run():
        async with session() as s:
            t = s.tasks.add("first")
            s.tasks.done(t.id)
            await s.publish_tasks()
            assert "routine" not in take_updates(s)[0]
            candidate = SimpleNamespace(payload=lambda: {"steps": ["click 1 2"]})
            await s.publish_tasks(t.id, candidate)
            (row,) = take_updates(s)
            assert row["task_id"] == t.id and row["routine"] == {"steps": ["click 1 2"]}
            await s.publish_tasks()
            assert take_updates(s) == []

    asyncio.run(run())
