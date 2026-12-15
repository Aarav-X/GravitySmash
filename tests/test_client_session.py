"""The client session against the real brain (Hub and Session), over an
in-memory pipe: no sockets, no capture, no input. Runs on every platform."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from PIL import Image
from websockets.exceptions import ConnectionClosedOK

from freefall.client.frames import Shot
from freefall.client.plan import Rect
from freefall.client.session import HEADER, ClientSession, brain_url, printable
from freefall.config import Config
from freefall.server import Hub
from freefall.server import session as brain_session

EOF = object()


class Pipe:
    """One end of an in-memory WebSocket, with the calls the brain and the client make."""

    def __init__(self):
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.peer: "Pipe | None" = None
        self.sent: list = []
        self.request = SimpleNamespace(path="/v1/session")

    @classmethod
    def pair(cls):
        a, b = cls(), cls()
        a.peer, b.peer = b, a
        return a, b

    async def send(self, msg):
        self.sent.append(msg)
        self.peer.inbox.put_nowait(msg)

    async def recv(self):
        msg = await self.inbox.get()
        if msg is EOF:
            raise ConnectionClosedOK(None, None)
        return msg

    def __aiter__(self):
        return self

    async def __anext__(self):
        msg = await self.inbox.get()
        if msg is EOF:
            raise StopAsyncIteration
        return msg

    async def close(self, *_):
        self.peer.inbox.put_nowait(EOF)

    def events(self, kind):
        return [json.loads(m)["data"] for m in self.sent if isinstance(m, str) and json.loads(m)["type"] == kind]


def shot(color="white", size=(800, 500)):
    """A frame of one 'window' on black, as the capture source would compose it."""
    image = Image.new("RGB", size)
    image.paste(Image.new("RGB", (size[0] - 16, size[1] - 16), color), (8, 8))
    return Shot(image, Rect(300, 200, *size), 2, [[8, 8, size[0] - 16, size[1] - 16]])


class FakeSource:
    def __init__(self, shots=None):
        self.shots = shots if shots is not None else [shot()]
        self.exited = False
        self.closed = False
        self.grabs = 0

    def displays(self):
        return [dict(id=2, width_pt=1920.0, height_pt=1080.0, scale=1.0, origin=[0.0, 0.0])]

    def grab(self):
        self.grabs += 1
        return self.shots[min(self.grabs - 1, len(self.shots) - 1)] if self.shots else None

    def close(self):
        self.closed = True


def client(source=None, **kw):
    return ClientSession(source or FakeSource(), target_app="notepad", fps=30, log=kw.pop("log", lambda _: None), **kw)


async def until(cond, seconds=5.0):
    async with asyncio.timeout(seconds):
        while not cond():
            await asyncio.sleep(0.01)


def brain(provider="fake:demo"):
    hub = Hub(Config(provider=provider, decider="local"))
    here, there = Pipe.pair()
    return hub, here, asyncio.create_task(hub.websocket(there))


def test_demo_task_end_to_end_in_dry_run():
    """Frames of the target go up, the scripted demo's lines come down, each
    is planned and acknowledged, and nothing but dry-run is on offer."""

    async def run():
        hub, ws, serving = brain()
        c = client()
        job = asyncio.create_task(c.run(ws, text="show me a dry run"))
        await until(lambda: hub.sessions and next(iter(hub.sessions)).tasks.list()
                    and next(iter(hub.sessions)).tasks.list()[0].status == "done")
        s = next(iter(hub.sessions))
        assert (s.target_app, s.mode, s.modes) == ("notepad", "dry-run", {"dry-run"})
        frame = s.ring.newest()
        assert (frame.width, frame.height) == (800, 500)
        assert frame.meta["region"] == [300.0, 200.0, 800.0, 500.0] and frame.meta["windows"] == 1 and frame.meta["display"] == 2
        results = [r for d in ws.events("computer.command.results") for r in d["results"]]
        assert [r["ok"] for r in results] == [True] * 5
        assert [r["observed"]["via"] for r in results] == ["noop", "dry-run", "dry-run", "dry-run", "noop"]
        # click 640 360 in an 800x500 frame of the screen area at 300,200: planned at the mapped point, never posted.
        assert results[2]["observed"]["planned"][1] == "mouse_down(940.5,560.5) left"
        assert "dry run finished" in s.tasks.notes(s.tasks.list()[0].id)[-1]
        for mode in ("background", "drive"):  # the brain refuses real input for this client
            with pytest.raises(ValueError):
                await s.call("set_mode", mode=mode)
        assert await s.ax_query() == [] and s.ax_windows == [[8, 8, 784, 484]] and s.ax_frame == [800, 500]
        job.cancel()
        await asyncio.gather(job, return_exceptions=True)
        assert c.source.closed
        await ws.close()
        await serving

    asyncio.run(run())


def test_nothing_to_capture_sends_nothing_and_an_exited_target_ends_the_session():
    async def run():
        hub, ws, serving = brain()
        source = FakeSource(shots=[])
        logs = []
        c = client(source, log=logs.append)
        job = asyncio.create_task(c.run(ws, text="never sent without a frame"))
        await until(lambda: source.grabs >= 5 and hub.sessions)
        s = next(iter(hub.sessions))
        assert s.ring.newest() is None and c.frames_sent == 0  # not a black frame: no frame at all
        assert not [m for m in ws.sent if isinstance(m, bytes)] and not ws.events("input.text.append")
        assert sum("sending nothing" in line for line in logs) == 1
        source.exited = True
        assert "target app exited" in await asyncio.wait_for(job, 5)
        assert source.closed
        await ws.close()
        await serving

    asyncio.run(run())


def test_frames_are_sent_on_change_or_heartbeat_only():
    async def run():
        ws, _ = Pipe.pair()
        c = client()
        assert await c.send_frame(ws, shot())
        assert not await c.send_frame(ws, shot())  # same picture, heartbeat not due
        assert await c.send_frame(ws, shot("red"))
        c.last_sent -= 5  # heartbeat due
        assert await c.send_frame(ws, shot("red"))
        media = [m for m in ws.sent if isinstance(m, bytes)]
        assert [HEADER.unpack_from(m)[0] for m in media] == [1, 1, 1] and [HEADER.unpack_from(m)[2] for m in media] == [1, 2, 3]
        assert media[1][HEADER.size:] == media[2][HEADER.size:]  # the heartbeat repeats the same JPEG
        with Image.open(__import__("io").BytesIO(media[0][HEADER.size:])) as im:
            assert im.format == "JPEG" and im.size == (800, 500)
        meta = ws.events("media.frame.meta")
        assert [m["seq"] for m in meta] == [1, 2, 3] and meta[0]["changed_rect"] == [0, 0, 800, 500]
        assert meta[1]["changed_rect"][2] > 700 and meta[2]["changed_rect"] == []  # an empty rect marks the heartbeat
        assert all(m["scale"] == 1.0 and m["region"] == [300.0, 200.0, 800.0, 500.0] for m in meta)
        # The window moved and looks the same: still a new frame, since points map through its region.
        moved = shot("red")
        moved.region = Rect(900, 40, 800, 500)
        assert await c.send_frame(ws, moved)
        last = ws.events("media.frame.meta")[-1]
        assert last["region"] == [900.0, 40.0, 800.0, 500.0] and last["changed_rect"] == [0, 0, 800, 500]
        assert (await c.execute(dict(cmd_id="c_1", line="click 10 10", mode="dry-run", frame_seq=4)))["observed"]["planned"][0] == "mouse_move(910.5,50.5)"

    asyncio.run(run())
    assert HEADER.format == brain_session.HEADER.format  # one wire format, two definitions


def test_commands_are_validated_planned_and_never_posted():
    async def run():
        ws, _ = Pipe.pair()
        c = client()
        await c.send_frame(ws, shot())

        async def do(line, mode="dry-run", seq=1):
            return await c.execute(dict(cmd_id="c_1", line=line, mode=mode, frame_seq=seq))

        assert (await do("click 10 10", mode="background"))["error"] == "mode_unavailable"
        assert (await do("click 10 10", mode="drive"))["error"] == "mode_unavailable"
        assert (await do("click 5000 10"))["error"].startswith("bad_command: point")
        assert (await do("press #3"))["error"].startswith("bad_command: no element table")
        assert (await do("format the disk"))["error"] == "bad_command: unparsed"
        ok = await do("click 10 10")
        assert ok["ok"] and ok["observed"] == dict(via="dry-run", planned=[
            "mouse_move(310.5,210.5)", "mouse_down(310.5,210.5) left", "mouse_up(310.5,210.5) left"])
        assert (await do("press ctrl+s"))["observed"]["planned"] == ["key_down(control)", "key_down(s)", "key_up(s)", "key_up(control)"]
        assert (await do("wait 1"))["observed"] == dict(via="noop")
        # `open` may only name the target app, and dry-run opens nothing.
        assert (await do('open "Notepad"'))["observed"] == dict(via="dry-run", open="app")
        assert (await do('open "notepad.exe"'))["ok"]
        assert (await do('open "Downloads"'))["error"] == "off_target_app"
        c.source.names = ["Notepad.exe"]  # targeted by window title or pid: its executable still names it
        c.target_app = "Untitled - Notepad"
        assert (await do('open "notepad"'))["ok"] and (await do('open "calc"'))["error"] == "off_target_app"
        assert (await do("hold shift"))["ok"] and c.held.keys == ["shift"]
        c.halt()  # Paused or Listening from the brain: let go of everything
        assert c.held.keys == [] and c.queue.empty()
        # The frame the command was written on is old and the screen changed at its target since.
        c.history.entries[0] = (1, c.clock.now() - 10, [0, 0, 800, 500])
        await c.send_frame(ws, shot("red"))
        assert (await do("click 10 10"))["error"] == "stale_target"
        assert (await do("click 10 10", seq=2))["ok"]

    asyncio.run(run())


def test_confirmations_are_denied_unless_the_user_allowed_them():
    async def run():
        for allowed in (False, True):
            ws, _ = Pipe.pair()
            await client(confirm=allowed).handle(ws, "confirm.request", dict(confirm_id="k1", summary="press #2 (button \"Send\")"))
            assert ws.events("confirm.reply") == [dict(confirm_id="k1", approved=allowed)]

    asyncio.run(run())


def test_a_stop_from_the_brain_drops_queued_commands():
    async def run():
        ws, _ = Pipe.pair()
        c = client()
        await c.handle(ws, "computer.commands", dict(cmds=[dict(cmd_id="c_1", line="click 1 1", mode="dry-run"), "junk", dict(line="x")]))
        assert c.queue.qsize() == 1
        await c.handle(ws, "computer.label.updated", dict(label="Paused"))
        assert c.queue.empty()

    asyncio.run(run())


def test_brain_address_rules():
    assert brain_url(None) == "ws://127.0.0.1:8765/v1/session"
    assert brain_url(" ws://localhost:9000/ ") == "ws://localhost:9000/v1/session"
    assert brain_url("wss://brain.example/v1/session") == "wss://brain.example/v1/session"
    assert brain_url("ws://10.0.0.5:8765", allow_cleartext=True) == "ws://10.0.0.5:8765/v1/session"
    for bad in ("http://localhost:8765", "localhost:8765", "ws://", "ws://localhost:99999", "ws://127.0.0.1:8765/#x"):
        with pytest.raises(ValueError):
            brain_url(bad)
    with pytest.raises(ValueError, match="unencrypted"):  # frames would cross the network in the clear
        brain_url("ws://10.0.0.5:8765")


def test_freefall_client_command_line(capsys):
    from freefall.cli import main

    with pytest.raises(SystemExit) as stop:
        main(["client", "--help"])
    assert stop.value.code == 0 and "connect" in capsys.readouterr().out
    # A bad brain address is refused before anything is captured, on every platform.
    assert main(["client", "connect", "--target-app", "notepad", "--brain", "http://localhost:8765"]) == 2
    assert main(["client", "connect", "--target-app", "notepad", "--brain", "ws://10.0.0.5:8765"]) == 2
    assert "unencrypted" in capsys.readouterr().err
    with pytest.raises(SystemExit):  # no target app, no capture: the flag is required
        main(["client", "connect"])


def test_brain_text_is_made_safe_for_the_terminal():
    assert printable("ok\x1b[2J\r\nnext") == "ok [2J  next"
    assert len(printable("x" * 1000)) == 300
