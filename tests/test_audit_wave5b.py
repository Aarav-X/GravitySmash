"""Wave-5b: computer.commands items carry the owning task's id.

AppState.commandDone used to attach every finished step to the first
active task. The brain now stamps each item with ``task_id`` (the
session's current task) so the client can correlate a command with the
task it belongs to when tasks overlap or queue. The key is omitted
entirely when no task is running, for older clients.
"""

import asyncio

from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.server.dispatch import WireSink
from freefall.types import Frame


class FakeRing:
    def __init__(self, frame):
        self.frame = frame

    def newest(self):
        return self.frame


class FakeSession:
    """Minimal stand-in for server.session.Session on the remote path.

    Only what WireSink.execute touches: clock, ring (for stale()), mode,
    local=False, cmd_id, current, acted, label/emit/publish_tasks, and
    request() capturing the computer.commands payload.
    """

    def __init__(self, frame, current):
        self.clock = SessionClock()
        self.ring = FakeRing(frame)
        self.mode = "dry-run"
        self.local = False
        self.cmd_id = "c_000000000001"
        self.current = current
        self.acted = []
        self.requests = []

    def validate_mode(self, mode):
        assert mode == self.mode

    def scripted_ok(self, mode):
        return True

    async def label(self, value):
        pass

    async def emit(self, kind, **data):
        pass

    async def publish_tasks(self):
        pass

    async def request(self, key, kind, timeout, **data):
        self.requests.append((key, kind, data))
        return {"ok": True}


def run_click(current):
    frame = Frame(b"\xff\xd8fake", 128, 96, 0.0, seq=17, meta={"display": 7})
    s = FakeSession(frame, current)
    sink = WireSink(s)
    cmd = parse_line("click 10 20", width=128, height=96)
    assert cmd is not None
    result = asyncio.run(sink.execute(cmd, frame))
    assert result.error is None
    assert len(s.requests) == 1
    key, kind, data = s.requests[0]
    assert key == s.cmd_id
    assert kind == "computer.commands"
    return data["cmds"][0]


def test_command_item_carries_current_task_id():
    item = run_click("task-42")
    assert item["task_id"] == "task-42"
    # Existing fields are untouched.
    assert item["cmd_id"] == "c_000000000001"
    assert item["line"] == "click 10 20"
    assert item["seq"] == 17 and item["frame_seq"] == 17
    assert item["target"] == {"x": 10, "y": 20, "display": 7}


def test_command_item_omits_task_id_without_current_task():
    item = run_click(None)
    assert "task_id" not in item


def test_command_item_stringifies_int_task_id():
    # Real task ids are ints (TaskStore); the client keys tasks by string,
    # matching how TaskUpdated.task_id is stringified there.
    item = run_click(42)
    assert item["task_id"] == "42"
