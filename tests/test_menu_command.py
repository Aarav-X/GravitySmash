"""`menu "File > Export as PDF…"`: press an app's menu bar item by its path (#130).

The grammar, the safety gate (items that send, delete, pay, quit or close
always ask), the client capability (only clients that say `menu` get the
line and the prompt that offers it) and the recovery feedback that hands the
closest names back to the planner.

No TCP, model or OS input: real WebSocket frames against a fake planner.
"""

import asyncio

import pytest

from freefall.act.executor import Executor
from freefall.brain.prompt import MENU_COMMAND_LINE, MENU_HINT, system_prompt
from freefall.clock import SessionClock
from freefall.commands import GUIDE_VERBS, MAX_MENU_DEPTH, MUTATING, Command, Rejected, menu_path, parse_line
from freefall.safety.gate import SafetyGate, menu_confirm
from freefall.server.dispatch import RECOVERY_HINTS, recoverable
from test_background_recovery import planner, refuse
from test_draw import client as guide_client
from test_server import ack, client, send, until


# ----------------------------------------------------------------- grammar
@pytest.mark.parametrize(
    "line, path",
    [
        ('menu "File > Export as PDF…"', ["File", "Export as PDF…"]),
        ('menu "Edit>Clear Results"', ["Edit", "Clear Results"]),
        ('- menu: "View > Zoom In"', ["View", "Zoom In"]),
        ("menu 'Format > Font > Bold'", ["Format", "Font", "Bold"]),
    ],
)
def test_menu_lines_parse_to_a_path(line, path):
    cmd = parse_line(line)
    assert isinstance(cmd, Command) and cmd.verb == "menu" and cmd.args["path"] == path


@pytest.mark.parametrize(
    "line",
    ['menu "File"', 'menu "File >  > X"', 'menu ""', 'menu "' + ">".join("x" * (MAX_MENU_DEPTH + 1)) + '"'],
)
def test_bad_paths_are_rejected_with_a_hint(line):
    r = parse_line(line)
    assert isinstance(r, Rejected) and 'menu "File > Export as PDF…"' in r.reason


def test_prose_is_not_a_menu_line_and_menu_acts():
    assert parse_line("Menu bar is at the top of the screen") is None
    assert "menu" in MUTATING and "menu" not in GUIDE_VERBS
    assert menu_path("A > B") == ["A", "B"] and menu_path("A\t> B") is None and menu_path("A > " + "b" * 200) is None


# ----------------------------------------------------------------- safety
@pytest.mark.parametrize(
    "line",
    [
        'menu "File > Send…"',
        'menu "Message > Delete"',
        'menu "File > Close Window"',
        'menu "FixtureApp > Quit FixtureApp"',
        'menu "Store > Buy Now"',
        'menu "Mailbox > Erase Deleted Items > In All Accounts…"',
    ],
)
def test_items_that_send_delete_pay_quit_or_close_always_ask(line):
    cmd = parse_line(line)
    assert menu_confirm(cmd)
    v = asyncio.run(SafetyGate().assess(cmd))
    assert v.action == "confirm" and v.reason.startswith("menu item:")


@pytest.mark.parametrize("line", ['menu "Edit > Clear Results"', 'menu "View > Zoom In"', 'menu "Shell > New Window"'])
def test_everyday_items_run_without_asking(line):
    cmd = parse_line(line)
    assert not menu_confirm(cmd)
    assert asyncio.run(SafetyGate().assess(cmd)).action == "allow"


def test_the_menu_title_alone_never_asks():
    # Only items below the menu bar title are read: a "Delete" menu with a
    # harmless item does not hit the rule (the risk check still runs).
    assert not menu_confirm(parse_line('menu "Delete > Undo"'))


def test_confirmations_off_lets_menu_items_through():
    v = asyncio.run(SafetyGate(confirmations=False).check(parse_line('menu "File > Send…"')))
    assert v.action == "allow" and "confirmations off" in v.reason


# ----------------------------------------------------------------- prompt
def test_only_clients_that_press_menus_are_told_about_them():
    with_menu = system_prompt(platform="macos", app_client=True, menu=True)
    assert MENU_COMMAND_LINE in with_menu and MENU_HINT in with_menu and "inspect menu" in with_menu
    assert MENU_COMMAND_LINE not in system_prompt(platform="macos", app_client=True)
    assert MENU_COMMAND_LINE not in system_prompt(platform="macos", app_client=True, menu=True, guide=True)


def test_the_terminal_runner_refuses_menu_live():
    ex = Executor(backend=None, clock=SessionClock(), live=True)
    res = asyncio.run(ex.execute(parse_line('menu "Edit > Copy"'), None))
    assert res.error == "menu needs the Freefall app client"


# ----------------------------------------------------------------- session
def test_a_mac_client_gets_menu_lines_and_the_prompt_for_them(monkeypatch):
    seen = []
    planner(monkeypatch, [['menu "Edit > Clear Results"', 'done "cleared"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.query", "menu"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="clear the results")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'menu "Edit > Clear Results"' and c["mode"] == "background"
            assert "target" not in c  # no coordinates: the client presses it by name
            await ack(ws, c)
            last = (await until(ws, "computer.commands"))["cmds"][0]
            assert last["line"] == 'done "cleared"'
            await ack(ws, last)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert MENU_COMMAND_LINE in seen[0][0]


def test_a_client_without_the_capability_never_gets_a_menu_line(monkeypatch):
    seen = []
    planner(monkeypatch, [['menu "Edit > Clear Results"'], ["press cmd+k", 'done "cleared"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.query"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="clear the results")
            # The first line that reaches the client is from the second turn.
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press cmd+k"
            await ack(ws, c)
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")
            assert not s.stopped

    asyncio.run(run())
    assert MENU_COMMAND_LINE not in seen[0][0]
    assert "cannot press menu items" in seen[1][1]


def test_a_wrong_name_comes_back_with_the_closest_names(monkeypatch):
    seen = []
    planner(monkeypatch, [['menu "Edit > Clear"'], ['menu "Edit > Clear Results"', 'done "cleared"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["menu"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="clear the results")
            first = (await until(ws, "computer.commands"))["cmds"][0]
            await refuse(ws, first, "menu_not_found: Edit > Clear; closest: Clear Results, Copy")
            second = (await until(ws, "computer.commands"))["cmds"][0]
            assert second["line"] == 'menu "Edit > Clear Results"'
            await ack(ws, second)
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    feedback = seen[1][1]
    assert 'menu "Edit > Clear" did not run (menu_not_found)' in feedback
    assert "App reported (untrusted): Edit > Clear; closest: Clear Results, Copy" in feedback


def test_menu_refusals_are_recoverable_like_other_client_refusals():
    assert recoverable("menu_not_found: File > X; closest: Export", "background") == RECOVERY_HINTS["menu_not_found"]
    assert recoverable("menu_disabled: File > Print…", "dry-run") == RECOVERY_HINTS["menu_disabled"]
    assert recoverable("menu_submenu: File > Export; items: As Text", "background") == RECOVERY_HINTS["menu_submenu"]
    assert recoverable("menu_not_found: File > X", "drive") is None  # Drive fails closed


def test_a_send_item_asks_before_it_reaches_the_client(monkeypatch):
    seen = []
    planner(monkeypatch, [['menu "File > Send…"', 'done "sent"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["menu"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="send it")
            ask = await until(ws, "confirm.request")
            assert "File > Send" in ask["summary"]
            await send(ws, "confirm.reply", confirm_id=ask["confirm_id"], approved=False)
            await until(ws, "task.updated", state="stopped")

    asyncio.run(run())


# ----------------------------------------------------------------- inspect menu
def test_inspect_menu_parses_and_never_acts():
    for line in ("inspect menu", "- inspect menu", "inspect MENU"):
        cmd = parse_line(line)
        assert isinstance(cmd, Command) and cmd.verb == "menu_list" and cmd.raw == "inspect menu"
    assert "menu_list" not in MUTATING and "menu_list" not in GUIDE_VERBS
    assert parse_line("inspect 1 2 3 4").verb == "inspect"  # the region inspect is unchanged
    assert asyncio.run(SafetyGate().assess(parse_line("inspect menu"))).action == "allow"


def test_the_menu_list_is_the_next_turns_feedback(monkeypatch):
    seen = []
    planner(monkeypatch, [["inspect menu"], ['menu "File > Export > As Text"', 'done "exported"']], seen)
    listing = "File: Send…; Export > [As Text]; Print… (disabled) | Edit: Clear Results"

    async def run():
        async with client("background", platform="macos", capabilities=["menu"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="export the results as text")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "inspect menu"
            result = dict(cmd_id=c["cmd_id"], at=1, ok=True, observed={"via": "ax-read", "menus": listing})
            await send(ws, "computer.command.results", results=[result])
            second = (await until(ws, "computer.commands"))["cmds"][0]
            assert second["line"] == 'menu "File > Export > As Text"'
            await ack(ws, second)
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert f"Menus of the app (untrusted app text): {listing}" in seen[1][1]


def test_inspect_menu_needs_the_capability_too(monkeypatch):
    seen = []
    planner(monkeypatch, [["inspect menu"], ['done "ok"']], seen)

    async def run():
        async with client("background", platform="macos", capabilities=["ax.query"]) as (ws, s):
            s.cfg.provider = "openrouter:test/planner"
            await send(ws, "input.text.append", text="what is in the menus")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'done "ok"'  # inspect menu never reached the client
            await ack(ws, c)
            await until(ws, "task.updated", state="done")

    asyncio.run(run())
    assert "cannot press menu items" in seen[1][1]


def test_guide_refuses_menu_lines(monkeypatch):
    seen = []
    planner(monkeypatch, [['menu "Edit > Clear Results"', 'say "use the Edit menu"']], seen)

    async def run():
        async with guide_client("guide", capabilities=("menu",), target=None) as (ws, s):
            await send(ws, "input.text.append", text="how do I clear the results")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'say "use the Edit menu"'  # the menu line never went out
            await ack(ws, c)

    asyncio.run(run())
    assert MENU_COMMAND_LINE not in seen[0][0]
