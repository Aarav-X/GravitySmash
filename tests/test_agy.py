"""Antigravity owns the microphone. Exercise the launcher and MCP boundary offline."""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from freefall import agy, cli
from freefall.mcp import Bridge, build
from test_server import DELETE, ack, client, send, until
from brain_host import as_brain_host


@pytest.fixture
def terminal(monkeypatch):
    monkeypatch.setattr(agy.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(agy.sys.stdout, "isatty", lambda: True)


@pytest.mark.parametrize("live", [False, True])
def test_launch_scoped_to_voice_workspace(monkeypatch, live, tmp_path, terminal):
    exe = str(tmp_path / "agent folder" / "agy")
    monkeypatch.setattr(agy.accounts, "find", lambda c: exe if c.binary == "agy" else None)
    monkeypatch.setattr(agy, "ask_line", lambda _: "live" if live else "yes")
    monkeypatch.setenv("GEMINI_API_KEY", "not-for-the-cli")
    monkeypatch.setenv("FREEFALL_PORT", "9234")
    seen = []

    def run(args, *, cwd, env):
        assert args == [exe]
        assert "GEMINI_API_KEY" not in env
        seen.append(Path(cwd))
        config = json.loads((seen[-1] / ".agents/mcp_config.json").read_text())
        servers = config["mcpServers"]
        assert list(servers) == ["freefall"]
        spec = servers["freefall"]
        assert spec["command"] == sys.executable
        assert spec["args"][:3] == ["-I", "-m", "freefall.cli"]
        args = cli.build_parser().parse_args(spec["args"][3:])
        assert args.cmd == "mcp" and args.agy == ("control" if live else "observe")
        assert spec["env"] == {"FREEFALL_PORT": "9234"}
        return SimpleNamespace(returncode=7)

    monkeypatch.setattr(agy.subprocess, "run", run)
    assert cli.main(["agy", *(["--live"] if live else [])]) == 7
    assert len(seen) == 1 and not seen[0].exists()


def test_no_implicit_launch(monkeypatch, terminal):
    monkeypatch.setattr(agy.subprocess, "run", lambda *a, **kw: pytest.fail("launched"))
    monkeypatch.setattr(agy.accounts, "find", lambda _: None)
    assert cli.main(["agy"]) != 0
    monkeypatch.setattr(agy.accounts, "find", lambda _: "/test/agy")
    monkeypatch.setattr(agy, "ask_line", lambda _: "yes")
    assert cli.main(["agy", "--live"]) != 0

    def failed_flush(_):
        raise OSError

    monkeypatch.setattr(agy, "ask_line", failed_flush)
    assert cli.main(["agy", "--live"]) != 0
    monkeypatch.setattr(agy.sys.stdin, "isatty", lambda: False)
    assert cli.main(["agy", "--live"]) != 0
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["mcp", "--agy", "control", "--http", "127.0.0.1:8766"])
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["agy", "--li"])


@pytest.mark.parametrize("profile", ["observe", "control"])
def test_voice_tools(profile):
    async def run():
        async with client() as (_, session):
            session.tasks.add("private task from another conversation")
            async with create_connected_server_and_client_session(build(session, agy=profile)) as c:
                allowed = {"freefall_observe"}
                if profile == "control":
                    allowed.update({"freefall_act", "freefall_stop"})
                assert {t.name for t in (await c.list_tools()).tools} == allowed
                result = await c.call_tool("freefall_observe", {})
                assert result.content[1].mimeType == "image/jpeg"
                info = json.loads(result.content[0].text)
                assert set(info) == {"seq", "mode", "label"}
                assert info["mode"] == "dry-run"
                assert (await c.call_tool("freefall_set_mode", {"mode": "drive"})).isError
                clicked = await c.call_tool("freefall_act", {"lines": ["click 500 500"]})
                assert clicked.isError
                if profile == "control":
                    denied = await c.call_tool("freefall_act", {"lines": ['type "sudo test"']})
                    assert not denied.isError and "denied" in denied.content[0].text
                    assert not (await c.call_tool("freefall_stop", {})).isError

    asyncio.run(run())


def test_voice_disconnect_never_starts_local_capture(monkeypatch):
    async def offline(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr("freefall.mcp.socket_path", lambda _: "unused")
    monkeypatch.setattr("freefall.mcp.Session", lambda *_: pytest.fail("unexpected fallback"))
    monkeypatch.setattr("freefall.mcp.sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(asyncio, "open_unix_connection", offline)
    with pytest.raises(ValueError, match="Freefall app"):
        asyncio.run(Bridge(require_app=True).call("observe"))


def test_voice_act_uses_current_mode_and_confirmation(monkeypatch):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with (
            client("background") as (ws, session),
            create_connected_server_and_client_session(build(session, agy="control")) as c,
        ):
            pending = asyncio.create_task(c.call_tool("freefall_act", {"lines": ["click 4 6"]}))
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["mode"] == "background" and cmd["line"] == "click 4 6"
            await ack(ws, cmd)
            assert not (await pending).isError
            pending = asyncio.create_task(c.call_tool("freefall_act", {"lines": [DELETE]}))
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=False)
            assert "denied" in (await pending).content[0].text

    asyncio.run(run())
