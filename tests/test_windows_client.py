"""Windows client protocol tests use in-memory frames, no OS input or network."""

import argparse
import asyncio
import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from freefall.elements import parse_table
from freefall.windows.__main__ import parse_target
from freefall.windows.capture import (
    Latest,
    Target,
    TargetLost,
    WindowCapture,
    copy_bgra,
)
from freefall.windows.client import Client, Offline, element_table, event, session_info


def test_target_requires_hwnd_and_pid():
    assert parse_target("0xAB:12") == Target(171, 12)
    for raw in ("0:0", "-1:42", "42:0", "12", "0x123:7:1", "title", "0x100000000:1"):
        with pytest.raises(argparse.ArgumentTypeError):
            parse_target(raw)


def test_bound_capture_never_requests_a_monitor(monkeypatch):
    constructor = Mock()
    monkeypatch.setitem(sys.modules, "windows_capture", SimpleNamespace(WindowsCapture=constructor))
    target = Target(19, 81)
    monkeypatch.setattr(Target, "check", lambda self: None)
    control = constructor.return_value.start_free_threaded.return_value
    control.is_finished.return_value = False
    with WindowCapture(target):
        constructor.assert_called_once_with(
            window_hwnd=19, cursor_capture=False, secondary_window=False
        )
    control.stop.assert_called_once()


def test_invalid_target_does_not_start_capture(monkeypatch):
    constructor = Mock()
    monkeypatch.setitem(sys.modules, "windows_capture", SimpleNamespace(WindowsCapture=constructor))
    monkeypatch.setattr(Target, "check", Mock(side_effect=TargetLost()))
    with pytest.raises(TargetLost), WindowCapture(Target(19, 81)):
        pytest.fail("capture started")
    constructor.assert_not_called()


def test_frame_owns_pixels_and_hides_transparent_rgb():
    buf = bytearray([3, 2, 1, 255, 220, 100, 90, 0])
    image = copy_bgra(memoryview(buf), 2, 1)
    buf[:] = bytes(8)
    assert image.getpixel((0, 0)) == (1, 2, 3)
    assert image.getpixel((1, 0)) == (0, 0, 0)
    with pytest.raises(TargetLost):
        copy_bgra(memoryview(buf), 2, 1)


def test_only_latest_frame_survives_and_close_invalidates_it():
    pending = Latest(lambda: None)
    a, b = Image.new("RGB", (2, 1)), Image.new("RGB", (3, 1))
    pending.put(a)
    pending.put(b)
    assert pending.take() is b
    with pytest.raises(TargetLost):
        pending.take(timeout=0)
    pending.put(a)
    pending.close()
    pending.put(b)
    with pytest.raises(TargetLost):
        pending.take()


def test_element_numbers_clipping_and_password_omission():
    el = dict(role="AXButton", title="Search", enabled=True, x=10, y=20, w=40, h=30)
    raw = dict(
        width=100,
        height=60,
        elements=[
            dict(el, role="AXTextField", password=True, title="private"),
            dict(el, value="must never be sent"),
            dict(el, x=-5),
            dict(el, y=57),
            dict(el, role="AXUnknown"),
            dict(el, title="Cancel", enabled=False),
        ],
    )
    wire = element_table(raw, (100, 60), 7)
    assert "private" not in str(wire) and "never" not in str(wire)
    assert parse_table(wire).lines() == [
        '#1 button "Search" @30,35',
        '#2 button "Cancel" (disabled) @30,35',
    ]
    assert not element_table(raw, (101, 60), 8)["elements"]


def test_frame_target_rechecked_after_uia(monkeypatch):
    async def run():
        sent = []

        async def send(data):
            sent.append(data)

        client = Client(send, Mock())
        client.target.check.side_effect = TargetLost()
        monkeypatch.setattr("freefall.windows.client.read_uia", lambda *_: {})
        with pytest.raises(TargetLost):
            await client.frame(Image.new("RGB", (10, 10)), Mock())
        assert sent == []

    asyncio.run(run())


def test_real_session_accepts_binary_frames_and_matching_tables(monkeypatch):
    async def run():
        dst = Mock(pid=987)
        demo = Offline(dst)
        async with demo as client:
            monkeypatch.setattr(
                "freefall.windows.client.read_uia",
                lambda *_: {
                    "width": 1280,
                    "height": 720,
                    "elements": [
                        dict(role="AXButton", title="Save", enabled=True, x=5, y=5, w=40, h=20)
                    ],
                },
            )
            for _ in range(2):
                await client.frame(Image.new("RGB", (1280, 720), "blue"), Mock())
            brain = demo.brain
            assert brain.mode == "dry-run" and brain.modes == {"dry-run"}
            assert brain.target_app == "pid:987"
            assert brain.ring.newest().seq == brain.elements.latest.frame_seq == 2
            assert brain.elements.latest.lines() == ['#1 button "Save" @25,15']
            await client.send(event("input.text.append", text="Preview"))
            await asyncio.wait_for(client.done.wait(), timeout=8)
            assert client.commands > 0 and not client.failed

    asyncio.run(run())


def test_refuses_live_commands_and_confirmation():
    async def run():
        sent = []

        async def send(raw):
            sent.append(json.loads(raw))

        client = Client(send, None)
        await client.receive(
            event(
                "computer.commands",
                cmds=[
                    {"cmd_id": "d", "mode": "drive"},
                    {"cmd_id": "b", "mode": "background"},
                    {"cmd_id": "missing"},
                    {"cmd_id": "preview", "mode": "dry-run"},
                ],
            )
        )
        assert [r["ok"] for r in sent[0]["data"]["results"]] == [False, False, False, True]
        await client.receive(event("confirm.request", confirm_id="c"))
        assert sent[1]["data"] == {"confirm_id": "c", "approved": False}
        assert session_info(Target(123, 1))["modes"] == ["dry-run"]
    assert session_info(Target(123, 1))["capture"] == "app"

    asyncio.run(run())
