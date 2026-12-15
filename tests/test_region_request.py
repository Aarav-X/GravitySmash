"""Ask about a selected screen region (`input.text.append.region`).

Offline only: uses FakeProvider, FakeDecider, synthetic PIL images and
in-process / Unix-socket sessions. No network, no real screen capture or input.
"""

import asyncio
import base64
import json
from io import BytesIO

import pytest
from PIL import Image, ImageDraw

from freefall.config import Config
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.server.session import HEADER, Session

from test_elements import FIELD, SEARCH, client as elements_client, payload
from test_protocol_spec import errors as schema_errors
from test_server import ack, client, send, until
from ws_test_server import socket_dir, ws_connection


def make_crop_jpeg(w=160, h=120, *, mark_box=None, blur_box=None, bg=(255, 255, 255)) -> bytes:
    """Synthetic crop JPEG with optional red pen mark and smooth blurred box."""
    img = Image.new("RGB", (w, h), bg)
    draw = ImageDraw.Draw(img)
    if blur_box is not None:
        # Simulate client-blurred area: smooth gray patch (unreadable, zero sharp edges).
        draw.rectangle(blur_box, fill=(128, 128, 128))
    if mark_box is not None:
        draw.rectangle(mark_box, fill=(255, 50, 40))
    buf = BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def region_payload(jpeg_bytes: bytes, *, x=100, y=80, width=160, height=120, display=1, scale=2, frame_seq=2147483649):
    out = {
        "x": x,
        "y": y,
        "width": width,
        "height": height,
        "display": display,
        "scale": scale,
        "jpeg": base64.b64encode(jpeg_bytes).decode("ascii"),
    }
    if frame_seq is not None:
        out["frame_seq"] = frame_seq
    return out


class RecordingProvider(FakeProvider):
    """Records the actual Frame objects passed to stream()."""

    def __init__(self, script):
        super().__init__(script=script)
        self.received_images = []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.received_images.append(list(images))
        async for chunk in super().stream(messages, images=images, tools=tools, max_tokens=max_tokens):
            yield chunk


def test_region_request_sends_only_crop_with_no_full_screen_frame(monkeypatch):
    """Even with zero frames in Session.ring, a region request runs on the crop alone,
    the provider sees pen marks and blurred pixels, and Guide commands carry frame_seq."""
    crop_bytes = make_crop_jpeg(160, 120, mark_box=(20, 20, 45, 45), blur_box=(90, 60, 140, 100))
    planner = RecordingProvider('say "That axis label drops at Q3."\npoint 32 32 "Axis"\ncircle 32 32 14\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        hub = Hub(Config(provider="fake", decider="fake", stt="fake:search", frames_per_turn=3))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await send(
                    ws,
                    "session.create",
                    mode="guide",
                    modes=["dry-run", "guide"],
                    capabilities=["draw"],
                )
                await until(ws, "session.created", brain="freefall/0.2")
                await until(ws, "computer.label.updated", label="Listening")
                s = next(iter(hub.sessions))
                # No full-screen frame was ever sent to this session.
                assert s.ring.newest() is None

                reg = region_payload(
                    crop_bytes,
                    x=240,
                    y=120,
                    width=80,
                    height=60,
                    display=2,
                    scale=2,
                    frame_seq=2147483649,
                )
                await send(ws, "input.text.append", text="why does this drop here?", region=reg)
                said = await until(ws, "say")
                assert "Q3" in said["text"]

                cmds = []
                for _ in range(3):
                    ev = await until(ws, "computer.commands")
                    c = ev["cmds"][0]
                    cmds.append(c)
                    await ack(ws, c)
                await until(ws, "task.updated", state="done")

                # The model saw ONLY the single crop image (never any full-screen frame).
                assert len(planner.received_images) == 1
                imgs = planner.received_images[0]
                assert len(imgs) == 1
                got = imgs[0]
                assert (got.width, got.height) == (160, 120)
                assert got.jpeg == crop_bytes

                # Verify pixel content received by the brain: pen mark visible, blur box uniform.
                with Image.open(BytesIO(got.jpeg)) as im:
                    r, g, b = im.getpixel((32, 32))
                    assert r > 200 and g < 100 and b < 100, (r, g, b)
                    patch = [im.getpixel((px, py)) for px in range(100, 130, 5) for py in range(70, 95, 5)]
                    assert all(abs(c[0] - 128) < 10 and abs(c[1] - 128) < 10 and abs(c[2] - 128) < 10 for c in patch)

                # Commands echo the crop's frame_seq and display so client maps back to real screen.
                point_cmd = next(c for c in cmds if c["line"].startswith("point "))
                circle_cmd = next(c for c in cmds if c["line"].startswith("circle "))
                assert point_cmd["frame_seq"] == 2147483649
                assert point_cmd["target"] == {"x": 32, "y": 32, "display": 2}
                assert circle_cmd["frame_seq"] == 2147483649
                assert circle_cmd["mode"] == "guide"

    asyncio.run(run())


def test_region_request_excludes_existing_fullscreen_ring_and_elements(monkeypatch):
    """When full-screen frames and AX elements already exist in the session,
    a region request still sends ONLY the crop to the model (no full-screen leak)."""
    crop_bytes = make_crop_jpeg(100, 80, bg=(240, 240, 240))
    planner = RecordingProvider('say "Just this box."\npoint 50 40\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with elements_client(mode="guide", target="FixtureApp") as (ws, s):
            s.cfg.frames_per_turn = 3
            # Existing full-screen frame (128x96) and AX element table are in the session.
            assert s.ring.newest() is not None and (s.ring.newest().width, s.ring.newest().height) == (128, 96)
            await send(ws, "ax.elements", **payload(FIELD, SEARCH))
            await asyncio.sleep(0.05)

            reg = region_payload(crop_bytes, x=50, y=50, width=100, height=80, display=7, scale=1, frame_seq=2147483650)
            await send(ws, "input.text.append", text="what is this?", region=reg)
            await until(ws, "say")
            for _ in range(2):
                c = (await until(ws, "computer.commands"))["cmds"][0]
                await ack(ws, c)
            await until(ws, "task.updated", state="done")

            # Only the 100x80 crop reached the provider; no 128x96 full-screen frame, no AX element list.
            assert len(planner.received_images) == 1
            assert len(planner.received_images[0]) == 1
            assert (planner.received_images[0][0].width, planner.received_images[0][0].height) == (100, 80)
            user_ctx = planner.calls[0]["messages"][1].content
            assert "Selected region:" in user_ctx
            assert "Elements (accessibility" not in user_ctx

    asyncio.run(run())


def test_region_request_background_click_not_marked_stale_by_fullscreen_ring(monkeypatch):
    """In Background mode, a click on the crop works even when the session ring holds
    continuous full-screen frames of a different size (never trips stale_target)."""
    crop_bytes = make_crop_jpeg(100, 60)
    planner = RecordingProvider('click 50 30\ndone "clicked Search"\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client(mode="background", target_app="FixtureApp") as (ws, s):
            reg = region_payload(
                crop_bytes,
                x=400,
                y=200,
                width=100,
                height=60,
                display=7,
                scale=1,
                frame_seq=2147483651,
            )
            await send(ws, "input.text.append", text="click this button", region=reg)
            # Push a newer full-screen frame of a different size into the ring while running.
            await ws.send(HEADER.pack(1, 2.0, 99) + make_crop_jpeg(128, 96, bg=(10, 10, 10)))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 50 30"
            assert c["frame_seq"] == 2147483651
            assert c["target"] == {"x": 50, "y": 30, "display": 7}
            await ack(ws, c)
            done_cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert done_cmd["line"].startswith("done ")
            await ack(ws, done_cmd)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_region_request_bypasses_instant_match(monkeypatch):
    """A phrase like 'scroll down' with a region attached asks the model about the crop
    rather than firing a blind instant command."""
    crop_bytes = make_crop_jpeg(80, 60)
    planner = RecordingProvider('say "This area has no scrollbar."\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with elements_client(mode="guide") as (ws, s):
            reg = region_payload(crop_bytes, x=10, y=10, width=80, height=60, display=1, scale=1, frame_seq=2147483652)
            await send(ws, "input.text.append", text="scroll down", region=reg)
            said = await until(ws, "say")
            assert "scrollbar" in said["text"]
            c = (await until(ws, "computer.commands"))["cmds"][0]
            await ack(ws, c)
            await until(ws, "task.updated", state="done")
            assert len(planner.received_images) == 1

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad_region",
    [
        "not-a-dict",
        {"x": 0, "y": 0, "width": 0, "height": 10, "display": 1, "scale": 1, "jpeg": "AAAA"},
        {"x": 0, "y": 0, "width": 10, "height": -5, "display": 1, "scale": 1, "jpeg": "AAAA"},
        {"x": 0, "y": 0, "width": 10, "height": 10, "display": 1, "scale": 0, "jpeg": "AAAA"},
        {"x": 0, "y": 0, "width": 10, "height": 10, "display": -1, "scale": 1, "jpeg": "AAAA"},
        {"x": 0, "y": 0, "width": 10, "height": 10, "display": 1, "scale": 1, "jpeg": "not-base64!!!"},
        {
            "x": 0,
            "y": 0,
            "width": 10,
            "height": 10,
            "display": 1,
            "scale": 1,
            "jpeg": base64.b64encode(b"not a jpeg").decode(),
        },
        {"x": 0, "y": 0, "width": 10, "height": 10, "display": 1, "scale": 1, "jpeg": "AAAA", "frame_seq": 0},
        {"x": 0, "y": 0, "width": 10, "height": 10, "display": 1, "scale": 1, "jpeg": "AAAA", "unknown": 1},
    ],
)
def test_invalid_region_is_rejected_and_never_falls_back(bad_region):
    async def run():
        s = Session(Config(provider="fake:demo", decider="fake"))
        with pytest.raises(ValueError, match="invalid region"):
            await s.receive(
                json.dumps({"type": "input.text.append", "data": {"text": "what is this?", "region": bad_region}})
            )
        assert s.job is None

    asyncio.run(run())


def test_emitted_region_session_frames_validate_against_schema(monkeypatch):
    """Every frame sent by the brain during a region request validates against the JSON Schema."""
    crop_bytes = make_crop_jpeg(120, 90)
    planner = RecordingProvider('say "Look here."\npoint 60 45 "Here"\ncircle 60 45 12\n')
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    class CollectingWS:
        def __init__(self):
            self.events = []
            self.queue = asyncio.Queue()

        async def send(self, msg):
            if isinstance(msg, str):
                ev = json.loads(msg)
                self.events.append(ev)
                await self.queue.put(ev)

    async def run():
        ws = CollectingWS()
        s = Session(Config(provider="fake", decider="fake"), ws)
        await s.create({"mode": "guide", "modes": ["dry-run", "guide"], "capabilities": ["draw"]})
        reg = region_payload(
            crop_bytes,
            x=100,
            y=80,
            width=120,
            height=90,
            display=1,
            scale=2,
            frame_seq=2147483655,
        )
        env = {
            "type": "input.text.append",
            "id": "evt_1",
            "session": s.id,
            "ts": 0.2,
            "data": {"text": "what?", "region": reg},
        }
        assert not schema_errors(env)
        await s.receive(json.dumps(env))
        async with asyncio.timeout(5):
            while True:
                ev = await ws.queue.get()
                if ev["type"] == "computer.commands":
                    results = [{"cmd_id": c["cmd_id"], "ok": True, "at": 1.0} for c in ev["data"]["cmds"]]
                    reply = {
                        "type": "computer.command.results",
                        "id": "evt_r",
                        "session": s.id,
                        "ts": 1.0,
                        "data": {"results": results},
                    }
                    await s.receive(json.dumps(reply))
                if ev["type"] == "task.updated" and ev["data"]["state"] == "done":
                    break
        await s.close()
        bad = [(ev["type"], schema_errors(ev)) for ev in ws.events if schema_errors(ev)]
        assert not bad, bad

    asyncio.run(run())
