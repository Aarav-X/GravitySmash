import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from freefall.config import Config
from freefall.server.session import Session


def test_session_timeout_reports_a_stopped_task_with_a_timeout_reason():
    async def run():
        session = Session(Config(max_seconds=0))
        session.emit = AsyncMock()
        task = session.tasks.add("offline test", activate=True)
        session.current = task.id

        async def wait_for_model(_):
            await asyncio.Event().wait()

        try:
            await session.plan(SimpleNamespace(run=wait_for_model), task)
            session.emit.assert_any_await(
                "error", code="timeout", message="Task exceeded its time limit"
            )
            assert session.describe(session.tasks.get(task.id))["state"] == "stopped"
            assert session.tasks.notes(task.id) == ["Task exceeded its time limit"]
            assert session.current is None
            assert session.status == "Listening"
        finally:
            await session.close()

    asyncio.run(run())


def test_missing_frame_error_remains_visible_after_listening_label():
    async def run():
        session = Session(Config())
        session.emit = AsyncMock()
        task = session.tasks.add("check display", activate=True)
        result = SimpleNamespace(status="error", summary="", error="no frames captured")
        brain = SimpleNamespace(run=AsyncMock(return_value=result), cfg=SimpleNamespace(guide=False))
        try:
            await session.plan(brain, task)
            assert session.status == "Listening"
            session.emit.assert_awaited_with(
                "error", code="error", message="No screen frame. Check Screen Recording."
            )
        finally:
            await session.close()

    asyncio.run(run())
