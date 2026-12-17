"""Closing the console, Ctrl+Break, logoff or shutdown ends a Windows run
without its `finally`: the console handler lets go of held input first
(act/console_exit.py). Fake kernel32 everywhere; one real Ctrl+Break on Windows,
with a recording backend and no input hook, so nothing reaches the OS."""

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from freefall import cli, providers
from freefall.act import backend, console_exit
from freefall.act.console_exit import (
    CTRL_BREAK_EVENT,
    CTRL_C_EVENT,
    CTRL_CLOSE_EVENT,
    CTRL_LOGOFF_EVENT,
    CTRL_SHUTDOWN_EVENT,
    ConsoleExitRelease,
)
from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.capture import backends, displays
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry

ENDS = [
    (CTRL_BREAK_EVENT, "Ctrl+Break"),
    (CTRL_CLOSE_EVENT, "console closed"),
    (CTRL_LOGOFF_EVENT, "logoff"),
    (CTRL_SHUTDOWN_EVENT, "shutdown"),
]


class Kernel32:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def SetConsoleCtrlHandler(self, routine, add):
        self.calls.append((routine, add))
        return self.ok

    @property
    def routine(self):
        return self.calls[0][0]


def holding(*lines):
    """A real executor that has posted `lines` to a recording backend."""
    recorder = DryRunBackend()
    killswitch = KillSwitch()
    executor = Executor(recorder, SessionClock(), killswitch)

    async def go():
        for line in lines:
            await executor.execute(parse_line(line), None)

    asyncio.run(go())
    return executor, recorder, killswitch


def kinds(recorder):
    return [(e.kind, e.key or e.button) for e in recorder.posted]


HELD = [("mouse_down", "left"), ("key_down", "shift")]
LET_GO = [("mouse_up", "left"), ("key_up", "shift")]
# Through the CLI the gate wants a move before `hold mouse`, and letting go
# drags the button back to where it went down.
RUN = "move 10 10\nhold mouse\nhold shift\n"
RUN_EVENTS = ["mouse_move", "mouse_down", "key_down", "mouse_drag", "mouse_up", "key_up"]


def test_start_adds_the_handler_and_close_takes_it_away_once():
    k32 = Kernel32()
    guard = ConsoleExitRelease(lambda: None, lambda _: None, kernel32=k32).start()
    assert [add for _, add in k32.calls] == [True]
    guard.close()
    guard.close()
    assert [add for _, add in k32.calls] == [True, False]
    assert k32.calls[1][0] is k32.routine


def test_ctrl_c_is_left_to_python():
    released, stopped = [], []
    k32 = Kernel32()
    ConsoleExitRelease(lambda: released.append(1), stopped.append, kernel32=k32).start()
    assert k32.routine(CTRL_C_EVENT) == 0
    assert k32.routine(99) == 0
    assert released == stopped == []


@pytest.mark.parametrize("event, reason", ENDS)
def test_each_console_end_stops_the_run_and_lets_go(event, reason):
    executor, recorder, killswitch = holding("hold mouse", "hold shift")
    k32 = Kernel32()
    ConsoleExitRelease(executor.release_all, killswitch.trigger, kernel32=k32, settle_s=0).start()
    # Windows calls the handler on a thread of its own, then ends the process.
    answer = []
    caller = threading.Thread(target=lambda: answer.append(k32.routine(event)))
    caller.start()
    caller.join(5)
    assert answer == [0]  # the next handler still ends the process
    assert killswitch.stopped and killswitch.reason == reason
    assert kinds(recorder) == HELD + LET_GO
    assert not executor.held.keys and executor.held.button is None


def test_the_handler_and_the_runs_finally_let_go_once():
    executor, recorder, killswitch = holding("hold mouse", "hold shift")
    k32 = Kernel32()
    guard = ConsoleExitRelease(executor.release_all, killswitch.trigger, kernel32=k32, settle_s=0).start()
    k32.routine(CTRL_CLOSE_EVENT)
    k32.routine(CTRL_BREAK_EVENT)
    guard.release()
    guard.close()
    assert kinds(recorder) == HELD + LET_GO


def test_the_finally_alone_still_lets_go():
    executor, recorder, killswitch = holding("hold mouse", "hold shift")
    guard = ConsoleExitRelease(executor.release_all, killswitch.trigger, kernel32=Kernel32()).start()
    guard.release()
    guard.close()
    assert kinds(recorder) == HELD + LET_GO
    assert not killswitch.stopped


def test_a_key_going_down_while_the_handler_runs_is_let_go_too():
    # The run's thread was already past its stop check, posting a key, when the
    # console closed. The second pass after the settle catches it.
    executor, recorder, killswitch = holding("hold shift")
    first = threading.Event()

    def release():
        executor.release_all()
        first.set()

    def in_flight():
        first.wait(5)
        recorder.post(SimpleNamespace(kind="key_down", key="control", button=None))
        executor.held.keys.append("control")

    poster = threading.Thread(target=in_flight)
    poster.start()
    k32 = Kernel32()
    ConsoleExitRelease(release, killswitch.trigger, kernel32=k32, settle_s=0.2).start()
    k32.routine(CTRL_CLOSE_EVENT)
    poster.join(5)
    assert kinds(recorder) == [
        ("key_down", "shift"),
        ("key_up", "shift"),
        ("key_down", "control"),
        ("key_up", "control"),
    ]


def test_a_failing_release_does_not_keep_windows_from_ending_the_process():
    def broken():
        raise OSError("input desktop gone")

    k32 = Kernel32()
    ConsoleExitRelease(broken, lambda _: None, kernel32=k32, settle_s=0).start()
    assert k32.routine(CTRL_CLOSE_EVENT) == 0


def test_a_refused_handler_is_not_taken_away():
    k32 = Kernel32(ok=False)
    guard = ConsoleExitRelease(lambda: None, lambda _: None, kernel32=k32).start()
    guard.close()
    assert [add for _, add in k32.calls] == [True]


def test_other_platforms_load_nothing(monkeypatch):
    monkeypatch.setattr(console_exit.sys, "platform", "linux")
    monkeypatch.setattr(console_exit.ctypes, "WinDLL", lambda *_, **__: pytest.fail("kernel32 loaded"), raising=False)
    released = []
    guard = ConsoleExitRelease(lambda: released.append(1), lambda _: None).start()
    guard.release()
    guard.close()
    assert released == [1]


def _run_cli(monkeypatch, tmp_path, stream):
    recorder = DryRunBackend()
    provider = FakeProvider()
    provider.stream = lambda *a, **k: stream(recorder)
    display = DisplayGeometry(1, 0, 0, 64, 48)
    monkeypatch.setattr(providers, "get_provider", lambda *_: provider)
    monkeypatch.setattr(backend, "make_input_backend", lambda live: recorder)
    monkeypatch.setattr(displays, "pick_display", lambda _: display)
    monkeypatch.setattr(displays, "cursor_position", lambda: (0, 0))
    grab = lambda *_: Image.new("RGB", (64, 48))  # noqa: E731
    monkeypatch.setattr(backends, "make_backend", lambda *_: SimpleNamespace(name="fake", grab=grab))
    cfg = Config(provider="fake:demo", decider="local", fps=100, runs_dir=str(tmp_path), data_dir=str(tmp_path))
    monkeypatch.setattr(cli, "load_config", lambda *_: cfg)
    return cli.main(["run", "--text", "test", "--no-tap", "--max-turns", "2"]), recorder


@pytest.fixture
def fake_kernel32(monkeypatch):
    k32 = Kernel32()
    start = ConsoleExitRelease.start

    def with_fake(self):
        self._kernel32 = k32
        return start(self)

    monkeypatch.setattr(ConsoleExitRelease, "start", with_fake)
    return k32


def test_a_console_close_during_a_cli_run_lets_go_once(monkeypatch, tmp_path, capsys, fake_kernel32):
    async def stream(recorder):
        yield RUN
        async with asyncio.timeout(5):
            while len(recorder.posted) < 3:
                await asyncio.sleep(0.005)
        # Windows calls the handler on its own thread while the run waits.
        closer = threading.Thread(target=fake_kernel32.routine, args=(CTRL_CLOSE_EVENT,))
        closer.start()
        await asyncio.to_thread(closer.join, 5)
        yield 'done "never reached"\n'

    rc, recorder = _run_cli(monkeypatch, tmp_path, stream)
    assert [e.kind for e in recorder.posted] == RUN_EVENTS
    assert [add for _, add in fake_kernel32.calls] == [True, False]
    assert rc == 1 and "result: stopped" in capsys.readouterr().out


def test_a_cli_run_that_ends_by_itself_lets_go_once(monkeypatch, tmp_path, fake_kernel32):
    turns = []

    async def stream(recorder):
        turns.append(1)
        yield RUN if len(turns) == 1 else 'done "ok"\n'

    rc, recorder = _run_cli(monkeypatch, tmp_path, stream)
    assert rc == 0
    assert [e.kind for e in recorder.posted] == RUN_EVENTS
    assert [add for _, add in fake_kernel32.calls] == [True, False]


CHILD = r"""
import asyncio, os, sys
from types import SimpleNamespace
from PIL import Image
from freefall import cli, providers
from freefall.act import backend
from freefall.act.quartz import DryRunBackend
from freefall.capture import backends, displays
from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.types import DisplayGeometry

events, ready, tmp = sys.argv[1:4]
fd = os.open(events, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_BINARY)

class Recorder(DryRunBackend):
    def post(self, event):
        super().post(event)
        os.write(fd, f"{event.kind}\n".encode())

recorder = Recorder()
provider = FakeProvider()

async def stream(*args, **kwargs):
    yield "move 10 10\nhold mouse\nhold shift\n"
    while len(recorder.posted) < 3:
        await asyncio.sleep(0.005)
    with open(ready, "w") as f:
        f.write("held")
    await asyncio.sleep(120)
    yield 'done "never"\n'

provider.stream = stream
providers.get_provider = lambda *_: provider
backend.make_input_backend = lambda live: recorder
displays.pick_display = lambda _: DisplayGeometry(1, 0, 0, 64, 48)
displays.cursor_position = lambda: (0, 0)
backends.make_backend = lambda *_: SimpleNamespace(name="fake", grab=lambda *_: Image.new("RGB", (64, 48)))
cfg = Config(provider="fake:demo", decider="local", fps=20, runs_dir=tmp, data_dir=tmp)
cli.load_config = lambda *_: cfg
sys.exit(cli.main(["run", "--text", "test", "--no-tap"]))
"""

# Runs in a console of its own without a window, so Ctrl+Break reaches only
# the child's process group and never the test runner.
LAUNCHER = r"""
import os, signal, subprocess, sys, time
child, events, ready, tmp = sys.argv[1:5]
p = subprocess.Popen(
    [sys.executable, child, events, ready, tmp],
    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    stdout=subprocess.DEVNULL,
)
end = time.monotonic() + 60
while time.monotonic() < end and p.poll() is None and not os.path.exists(ready):
    time.sleep(0.02)
if os.path.exists(ready):
    os.kill(p.pid, signal.CTRL_BREAK_EVENT)
try:
    print(p.wait(30) & 0xFFFFFFFF)
except subprocess.TimeoutExpired:
    p.kill()
    print("timeout")
"""


@pytest.mark.skipif(sys.platform != "win32", reason="Windows console control events")
def test_ctrl_break_in_a_real_windows_console_lets_go_before_the_process_ends(tmp_path):
    child, launcher = tmp_path / "child.py", tmp_path / "launcher.py"
    child.write_text(CHILD, encoding="utf-8")
    launcher.write_text(LAUNCHER, encoding="utf-8")
    events, ready = tmp_path / "events", tmp_path / "ready"
    src = str(Path(cli.__file__).resolve().parents[1])
    done = subprocess.run(
        [sys.executable, str(launcher), str(child), str(events), str(ready), str(tmp_path)],
        creationflags=subprocess.CREATE_NO_WINDOW,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "PYTHONPATH": src},
    )
    assert ready.exists(), done.stderr
    # Ctrl+Break still ends the process as before (STATUS_CONTROL_C_EXIT).
    assert done.stdout.strip() == str(0xC000013A)
    time.sleep(0.1)
    assert events.read_text().split() == RUN_EVENTS
