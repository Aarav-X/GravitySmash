import asyncio

import pytest

from freefall.brain.loop import global_shortcut
from freefall.brain.prompt import system_prompt
from freefall.commands import GUIDE_VERBS, MUTATING, Command, parse_line
from freefall.safety.gate import CHECK_VERBS
from test_background_recovery import planner, refuse
from test_server import ack, client, send, until


def test_quit_is_a_mac_client_action():
    assert global_shortcut(parse_line("press cmd+q"), "macos")
    cmd = parse_line('quit "Δ42 🎨"')
    assert isinstance(cmd, Command) and cmd.args["text"] == "Δ42 🎨"
    assert cmd.verb in MUTATING & CHECK_VERBS and cmd.verb not in GUIDE_VERBS
    assert 'quit "Name"' in system_prompt(platform="macos", app_client=True)
    assert 'quit "Name"' not in system_prompt(platform="macos")
    assert 'quit "Name"' not in system_prompt(platform="macos", app_client=True, guide=True)
    assert 'quit "Name"' not in system_prompt(platform="linux", app_client=True)


@pytest.mark.parametrize("arg", ["", "X", '""', '"   "', '"/tmp/X"', r'"X\nY"', '"X'])
def test_invalid_quit(arg):
    assert not isinstance(parse_line(f"quit {arg}"), Command)


@pytest.mark.parametrize("pending", [False, True])
def test_background_quit_waits_for_client(monkeypatch, pending):
    seen = []
    planner(monkeypatch, [['quit "Δ42"', 'done "OK"']], seen)

    async def run():
        async with client("background", platform="macos") as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="Δ42")
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == 'quit "Δ42"' and cmd["mode"] == "background"
            if pending:
                await refuse(ws, cmd, "quit_pending")
                await until(ws, "task.updated", state="stopped")
            else:
                await ack(ws, cmd)
                last = (await until(ws, "computer.commands"))["cmds"][0]
                assert last["line"] == 'done "OK"'
                await ack(ws, last)
                await until(ws, "task.updated", state="done")

    asyncio.run(run())
