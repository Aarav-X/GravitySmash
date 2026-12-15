"""Regression tests for high-priority audit fixes (AUD-02..AUD-08, AUD-16..AUD-17, AUD-22)."""

from __future__ import annotations

import asyncio
import json
import sys

import pytest

from freefall.brain.loop import Brain, BrainConfig
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.config import Config, load_config
from freefall.decide.local import LocalDecider
from freefall.elements import ElementStore
from freefall.live.agent import LiveAgent
from freefall.live.resolve import Found
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.server import Hub
from freefall.server.session import Session
from freefall.types import Frame
from ws_test_server import socket_dir, ws_connection


def test_session_brain_raw_populates_element_table_for_risk_floor():
    """AUD-02: pixel click over a risky element in raw() still hits the safety floor."""

    async def run():
        s = Session(Config(provider="fake", decider="local"))
        try:
            s.local = False
            s.target_app = "FixtureApp"
            s.mode = "dry-run"
            s.elements = ElementStore()
            s.elements.receive(
                {
                    "table": "t1",
                    "frame_seq": 1,
                    "frame": [200, 200],
                    "elements": [{"n": 1, "role": "button", "title": "Delete account", "x": 10, "y": 10, "w": 60, "h": 30}],
                }
            )
            s.ring.push(Frame(b"x", 200, 200, 0.1, 1))
            sb = s.brain()
            out = await sb.raw(["click 30 20"])
            assert sb.table is not None
            assert out and "would ask user" in out[-1]
        finally:
            s.tasks.close()

    asyncio.run(run())


def test_held_modifier_combines_with_press_for_delete_confirmation():
    """AUD-03: `hold cmd` + `press delete` (or `hold shift` + `press del` on Win) confirms."""

    async def run():
        gate = SafetyGate(None, platform="windows")
        v1 = await gate.check(parse_line("hold shift"))
        assert v1.action == "allow"
        del_key = "press del" if sys.platform == "win32" else "press forwarddelete"
        v2 = await gate.check(parse_line(del_key))
        assert v2.action == "confirm" and "deletes:" in v2.reason

    asyncio.run(run())


def test_mcp_cannot_weaken_real_decider():
    """AUD-04: MCP run_task cannot downgrade a real decider to fake or local."""

    async def run():
        s = Session(Config(provider="fake", decider="openai:gpt-6-luna"))
        try:
            with pytest.raises(ValueError, match="weaken the safety decider"):
                await s.call("run_task", text="hello", decider="fake")
            with pytest.raises(ValueError, match="weaken the safety decider"):
                await s.call("run_task", text="hello", decider="local")
        finally:
            s.tasks.close()

    asyncio.run(run())


def test_cwd_config_cannot_override_live_provider_grounder_or_dirs(tmp_path, monkeypatch):
    """AUD-05: untrusted repo freefall.toml cannot set live_provider, grounder, or data_dir."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "freefall.toml").write_text(
        'live_provider = "openai-realtime:evil"\n'
        'grounder = "openai:evil"\n'
        f'data_dir = "{(tmp_path / "hijack").as_posix()}"\n'
        f'runs_dir = "{(tmp_path / "hijack_runs").as_posix()}"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(repo)
    cfg = load_config()
    assert cfg.live_provider != "openai-realtime:evil"
    assert cfg.grounder != "openai:evil"
    assert "hijack" not in cfg.data_dir and "hijack" not in cfg.runs_dir


def test_live_start_missing_key_emits_error_without_dropping_ws(monkeypatch):
    """AUD-07: ProviderError during live.start keeps WebSocket alive and emits live.state."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    async def run():
        hub = Hub(Config(provider="fake", decider="fake", live_provider="gemini-live:gemini-4-live"))
        with socket_dir() as tmp:
            async with ws_connection(hub.websocket, tmp + "/ws") as ws:
                await ws.send('{"type":"session.create","data":{"mode":"dry-run","modes":["dry-run"]}}')
                for _ in range(2):
                    await ws.recv()
                await ws.send('{"type":"live.start","data":{}}')
                ev1 = json.loads(await ws.recv())
                assert ev1["type"] == "live.state" and ev1["data"]["on"] is False
                assert "GEMINI_API_KEY" in ev1["data"]["error"]
                # The socket stays open: a second live.start gets the same answer.
                await ws.send('{"type":"live.start","data":{}}')
                ev2 = json.loads(await asyncio.wait_for(ws.recv(), 10))
                assert ev2["type"] == "live.state" and ev2["data"]["on"] is False

    asyncio.run(run())


def test_rejected_done_still_triggers_stuck_detector():
    """AUD-16: repeating the same action + `done` when verifier rejects triggers `stuck`."""

    async def run():
        from io import BytesIO
        from PIL import Image
        from freefall.capture.ring import FrameRing
        from freefall.decide.fake import FakeDecider
        from freefall.act.executor import Executor
        from freefall.act.quartz import DryRunBackend

        buf = BytesIO()
        Image.new("RGB", (100, 100), "white").save(buf, "JPEG")
        ring = FrameRing()
        ring.push(Frame(buf.getvalue(), 100, 100, 0.1, 1))

        script = ['click 10 10\ndone "did it"\n'] * 6
        cfg = BrainConfig(dry_run=False, max_turns=6, verify_done=True)
        clock = SessionClock()
        brain = Brain(
            provider=FakeProvider(script=script),
            decider=FakeDecider({"step_done": 0, "risk": 0}),
            ring=ring,
            executor=Executor(DryRunBackend(), clock, live=False),
            gate=SafetyGate(FakeDecider({"risk": 0}), live=False),
            clock=clock,
            config=cfg,
        )
        res = await brain.run("loop forever")
        assert res.status == "stuck" and res.turns < 6

    asyncio.run(run())


def test_live_resolve_line_replaces_multiple_refs():
    """AUD-22: drag @\"a\" @\"b\" resolves both references and checks drag destination."""

    async def run():
        s = Session(Config(provider="fake", decider="fake"))
        try:
            s.ring.push(Frame(b"x", 500, 500, 0.1, 1))

            class _FakeResolver:
                async def find(self, desc):
                    return Found(10, 20, desc, "ax", 1.0) if desc == "a" else Found(100, 200, desc, "ax", 1.0)

            agent = LiveAgent(s, object(), _FakeResolver(), LocalDecider())
            line, err = await agent._resolve_line('drag @"a" @"b"')
            assert err is None and line == "drag 10 20 100 200"
        finally:
            s.tasks.close()

    asyncio.run(run())
