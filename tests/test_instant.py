"""Instant commands: matched before any model call, run through the safety
gate and the session's mode. No TCP, no model, no key, no real input."""

import asyncio
import json
import socket
import statistics
import sys
import time
from contextlib import asynccontextmanager
from io import BytesIO

import pytest
from PIL import Image

from freefall import instant
from freefall.commands import Command, Rejected, parse_line
from freefall.config import Config
from freefall.safety.gate import SafetyGate
from freefall.server import Hub
from freefall.server.session import HEADER, NoModel, Session
from ws_test_server import socket_dir, ws_connection


# ------------------------------------------------------------------ grammar
@pytest.mark.parametrize(
    "text, kind, extra",
    [
        ("scroll down", "scroll", dict(dy=360)),
        ("Scroll up 5", "scroll", dict(dy=-600)),
        ("scroll down by 2 notches", "scroll", dict(dy=240)),
        ("scroll down a bit", "scroll", dict(dy=120)),
        ("scroll up a lot", "scroll", dict(dy=-960)),
        ("please scroll down.", "scroll", dict(dy=360)),
        ("Scroll down a full page", "scroll", dict(pages=1.0, dy=0)),
        ("scroll down a page", "scroll", dict(pages=1.0)),
        ("scroll up one whole screen", "scroll", dict(pages=-1.0)),
        ("scroll down 2 pages", "scroll", dict(pages=2.0)),
        ("scroll down three pages", "scroll", dict(pages=3.0)),
        ("scroll up half a page", "scroll", dict(pages=-0.5)),
        ("page down", "scroll", dict(pages=1.0)),
        ("Page up.", "scroll", dict(pages=-1.0)),
        ("Another page, please", "scroll", dict(pages=1.0)),
        ("one more page", "scroll", dict(pages=1.0)),
        ("next tab", "press", dict(keys=("control", "tab"))),
        ("go to the previous tab", "press", dict(keys=("control", "shift", "tab"))),
        ("zoom in", "press", dict(keys=("cmd", "="))),
        ("zoom out", "press", dict(keys=("cmd", "-"))),
        ("press cmd+t", "press", dict(keys=("cmd", "t"))),
        ("press command shift t", "press", dict(keys=("cmd", "shift", "t"))),
        ("press return", "press", dict(keys=("return",))),
        ("click", "click", dict(count=1, button="left")),
        ("double click", "click", dict(count=2)),
        ("right-click here", "click", dict(button="right")),
        ("type hello world", "type", dict(text="hello world")),
        ('type "see you at 5, ok"', "type", dict(text="see you at 5, ok")),
        ("open Safari", "open", dict(text="Safari")),
        ("open the Downloads folder", "open", dict(text="Downloads")),
        ("open System Settings", "open", dict(text="System Settings")),
        ("open ~/Projects", "open", dict(text="~/Projects")),
    ],
)
def test_grammar_matches(text, kind, extra):
    m = instant.match(text, platform="macos")  # cmd zoom; ctrl off macOS (test_platform.py)
    assert m is not None and m.kind == kind
    for k, v in extra.items():
        assert getattr(m, k) == v


@pytest.mark.parametrize(
    "text",
    [
        "find the cheapest flight to Lisbon",
        "open settings and turn on dark mode",
        "open a new tab",
        "open the file in Preview",
        "type a reply to Anna",
        "type thanks, see you then",
        "press the blue button",
        "scroll down and click buy",
        "scroll down 500",
        "click the Send button",
        "again",  # no scroll yet
        "a little more",
        "",
        "   ",
        "type",
        "open",
    ],
)
def test_everything_else_goes_to_the_model(text):
    assert instant.match(text) is None


def test_again_and_a_little_more_only_within_15_s_of_a_scroll():
    last = (100.0, 0, 360)
    again = instant.match("again", last_scroll=last, now=114.9)
    assert again.kind == "repeat" and again.scale == 1.0
    more = instant.match("a little more", last_scroll=last, now=101)
    assert more.kind == "repeat" and more.scale == 0.5
    assert instant.plan(more, 200, 100) == ["scroll 100 50 0 180"]
    assert instant.plan(again, 200, 100) == ["scroll 100 50 0 360"]
    assert instant.match("again", last_scroll=last, now=115.1) is None
    assert instant.match("keep going", last_scroll=(0, 0, -120), now=3).dy == -120
    # Half of a one-line scroll is still one line, same direction.
    assert instant.plan(instant.match("a bit more", last_scroll=(0, 0, -40), now=1), 10, 10) == ["scroll 5 5 0 -40"]


def test_a_page_is_most_of_the_frame_height_and_another_page_repeats_it():
    """Demo parity: "Scroll down a full page" then "Another page, please" run
    with no model call, so they fit a 3 to 4 second budget."""
    page = instant.match("Scroll down a full page")
    assert instant.plan(page, 1280, 800) == ["scroll 640 400 0 680"]  # 85% of 800
    assert instant.plan(instant.match("scroll up 2 pages"), 1280, 800) == ["scroll 640 400 0 -1360"]
    assert instant.plan(instant.match("scroll down half a page"), 1280, 800, (10, 20)) == ["scroll 10 20 0 340"]
    # Within 15 s of a scroll, "another page" repeats that scroll, direction included.
    up = instant.match("Another page, please", last_scroll=(100.0, 0, -680), now=105.0)
    assert up.kind == "repeat" and instant.plan(up, 1280, 800) == ["scroll 640 400 0 -680"]
    # Later than that, or with no scroll before, it is one page down.
    late = instant.match("another page", last_scroll=(100.0, 0, -680), now=130.0)
    assert late.kind == "scroll" and late.pages == 1.0
    assert instant.match("another one", last_scroll=(100.0, 0, 680), now=101.0).kind == "repeat"
    # Not page scrolls: these still go to the model.
    for text in (
        "another",
        "another one",
        "scroll down 40 pages",
        "scroll down a page and click the link",
        "go to the next page of results",
        "another tab",
    ):
        assert instant.match(text) is None, text


def test_plan_lines_parse_and_pass_through_the_gate():
    lines = []
    for text in ["scroll down", "next tab", "zoom in", "press cmd+t", "type hi", "open Safari"]:
        lines += instant.plan(instant.match(text, platform="macos"), 640, 400)
    assert lines == [
        "scroll 320 200 0 360",
        "press control+tab",
        "press cmd+=",
        "press cmd+t",
        'type "hi"',
        'open "Safari"',
    ]
    for line in lines:
        assert isinstance(parse_line(line, width=640, height=400), Command)
    # The click needs the pointer; outside the frame it is refused.
    click = instant.match("click")
    assert instant.plan(click, 640, 400, (10, 20)) == ["click 10 20"]
    assert instant.plan(instant.match("right click"), 640, 400, (10, 20)) == ["click 10 20 right"]
    assert instant.plan(instant.match("double click"), 640, 400, (10, 20)) == ["double 10 20"]
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, None)
    with pytest.raises(instant.InstantError):
        instant.plan(click, 640, 400, (700, 20))
    # Scrolls land at the pointer when it is over the frame.
    assert instant.plan(instant.match("scroll up"), 640, 400, (5, 6)) == ["scroll 5 6 0 -360"]


def test_open_is_a_gated_command():
    cmd = parse_line('open "Safari"')
    assert isinstance(cmd, Command) and cmd.verb == "open" and cmd.args["text"] == "Safari"
    assert isinstance(parse_line('open ""'), Rejected)
    assert SafetyGate().needs_risk_check(cmd)
    # Scrolls and the tab and zoom combos are navigation: no risk call.
    for text in ["scroll down", "next tab", "previous tab", "zoom in", "zoom out"]:
        line = instant.plan(instant.match(text), 640, 400)[0]
        assert not SafetyGate().needs_risk_check(parse_line(line, width=640, height=400)), line
    # Dangerous text typed instantly is still denied by the gate's rules.
    deny = asyncio.run(SafetyGate().check(parse_line(instant.plan(instant.match('type "sudo rm -rf /"'), 10, 10)[0])))
    assert deny.action == "deny"


def test_pointer_maps_through_region_or_display():
    class F:
        width, height = 128, 96
        meta = {"display": 7}

    displays = {7: {"id": 7, "width_pt": 64, "height_pt": 48, "scale": 2, "origin": [100, 50]}}
    assert instant.pointer_in_frame(110, 60, F, displays) == (20, 20)
    assert instant.pointer_in_frame(99, 60, F, displays) is None
    assert instant.pointer_in_frame(110, 60, F, {}) is None
    F.meta = {"display": 7, "region": [0, 0, 256, 192]}
    assert instant.pointer_in_frame(128, 96, F, displays) == (64, 48)
    assert instant.pointer_in_frame(float("nan"), 1, F, displays) is None


# ------------------------------------------------------------- session wire
def frame(seq=17):
    buf = BytesIO()
    Image.new("RGB", (128, 96), "white").save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


async def send(ws, kind, **data):
    await ws.send(json.dumps(dict(type=kind, data=data)))


async def until(ws, kind, **fields):
    async with asyncio.timeout(3):
        while True:
            event = json.loads(await ws.recv())
            data = event["data"]
            if event["type"] == kind and fields.items() <= data.items():
                return data


class NoNetwork:
    """Fails and counts any attempt to reach the network (unix sockets pass).

    On Windows only, a connection to a socket this process listens on passes
    too: it never leaves the process, asyncio builds its self-pipe that way
    there, and the test server listens on loopback TCP (ws_test_server).
    The Windows proactor connects with ConnectEx, not socket.connect, so there
    an asyncio connection to an IP literal is not seen by this guard."""

    def __init__(self, monkeypatch):
        self.calls = []
        real_connect = socket.socket.connect
        real_connect_ex = socket.socket.connect_ex
        real_listen = socket.socket.listen
        listening = set()
        me = self

        def listen(sock, *args):
            result = real_listen(sock, *args)
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                listening.add(sock.getsockname()[:2])
            return result

        def leaves_process(sock, address):
            return sock.family in (socket.AF_INET, socket.AF_INET6) and tuple(address[:2]) not in listening

        def connect(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect", address))
                raise AssertionError(f"network call to {address}")
            return real_connect(sock, address)

        def connect_ex(sock, address):
            if leaves_process(sock, address):
                me.calls.append(("connect_ex", address))
                raise AssertionError(f"network call to {address}")
            return real_connect_ex(sock, address)

        def getaddrinfo(*args, **kwargs):
            me.calls.append(("getaddrinfo", args[:2]))
            raise AssertionError("DNS lookup")

        def no_model(*args, **kwargs):
            me.calls.append(("model", args[:1]))
            raise AssertionError("a model was built")

        if sys.platform == "win32":
            monkeypatch.setattr(socket.socket, "listen", listen)
        monkeypatch.setattr(socket.socket, "connect", connect)
        monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr("freefall.server.session.get_provider", no_model)


@asynccontextmanager
async def client(mode="dry-run", **cfg):
    # A real provider and decider spec with no key set: instant commands must
    # not need either.
    config = Config(**{"provider": "openai:gpt-6-luna", "decider": "openai:gpt-6-luna", "stt": "fake:search", **cfg})
    hub = Hub(config)
    with socket_dir() as tmp:
        async with ws_connection(hub.websocket, tmp + "/ws") as ws:
            await send(
                ws,
                "session.create",
                mode=mode,
                modes=["dry-run", "background", "drive"],
                drive_consent=True,
                displays=[dict(id=7, width_pt=64, height_pt=48, scale=2, origin=[100, 50])],
            )
            await until(ws, "computer.label.updated", label="Listening")
            await ws.send(frame())
            await send(ws, "media.frame.meta", seq=17, display=7)
            s = next(iter(hub.sessions))
            await s.ring.wait_first()
            yield ws, s


async def ack(ws, c, ok=True, error=None):
    r = dict(cmd_id=c["cmd_id"], at=1, ok=ok)
    if error:
        r["error"] = error
    await send(ws, "computer.command.results", results=[r])


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_no_network_passes_only_this_process_listeners_and_only_on_windows(monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    net = NoNetwork(monkeypatch)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        own = server.getsockname()
        blocked = [("127.0.0.1", 9), ("127.0.0.2", own[1])]  # a local model server; same port, other host
        if platform == "win32":
            with socket.socket() as inside:
                inside.connect(own)
        else:
            blocked.insert(0, own)  # macOS and Linux stay as strict as before
        for address in blocked:
            with socket.socket() as outside, pytest.raises(AssertionError, match="network call"):
                outside.connect(address)
    assert net.calls == [("connect", a) for a in blocked]


def test_done_check_scroll_down_text_to_posted_event_under_50_ms_no_network(monkeypatch):
    """Done check: typed "scroll down" -> `computer.commands` posted to the
    client and acknowledged, under 50 ms, with zero network calls."""
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    net = NoNetwork(monkeypatch)
    to_command, to_ack = [], []

    async def run():
        async with client("dry-run") as (ws, s):
            for _ in range(7):
                t0 = time.perf_counter()
                await send(ws, "input.text.append", text="scroll down")
                c = (await until(ws, "computer.commands"))["cmds"][0]
                to_command.append((time.perf_counter() - t0) * 1000)
                assert c["line"] == "scroll 64 48 0 360" and c["mode"] == "dry-run"
                await ack(ws, c)
                report = await until(ws, "clock.report", cmd_id=c["cmd_id"])
                to_ack.append((time.perf_counter() - t0) * 1000)
                assert report["inf"] is not None
                await until(ws, "computer.label.updated", label="Listening")
                await asyncio.wait_for(s.job, 1)

    asyncio.run(run())
    print(
        f"\ninstant scroll: text->posted median {statistics.median(to_command):.1f} ms "
        f"(max {max(to_command):.1f}), text->acknowledged median {statistics.median(to_ack):.1f} ms "
        f"(max {max(to_ack):.1f}), network calls {len(net.calls)}"
    )
    assert net.calls == []
    assert statistics.median(to_command) < 50
    assert statistics.median(to_ack) < 50


def test_instant_runs_through_gate_and_mode(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("background") as (ws, s):
            await send(ws, "input.text.append", text="next tab")
            safety = await until(ws, "computer.safety.finished")
            assert safety["outcome"] == "allow"  # control+tab is a safe navigation combo
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "press control+tab" and c["mode"] == "background"
            await ack(ws, c)
            done = await until(ws, "task.updated", state="done")
            assert done["title"] == "next tab"
            await asyncio.wait_for(s.job, 1)

            # The gate's rules apply: dangerous text is denied, nothing is sent.
            await send(ws, "input.text.append", text='type "sudo rm -rf ~"')
            assert (await until(ws, "computer.safety.finished"))["outcome"] == "block"
            err = await until(ws, "error", code="instant")
            assert "did not run" in err["message"]
            await asyncio.wait_for(s.job, 1)
            assert not any(v == "type" for _, v, _ in s.acted)

    asyncio.run(run())


def test_again_repeats_the_last_scroll_and_click_uses_the_pointer(monkeypatch):
    NoNetwork(monkeypatch)

    async def run():
        async with client("drive") as (ws, s):
            await send(ws, "input.text.append", text="scroll down 2", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 20 20 0 240" and c["mode"] == "drive"
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # No pointer with this request (typed): the frame centre.
            await send(ws, "input.text.append", text="a little more")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "scroll 64 48 0 120"
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # A typed "click" has no pointer: nothing is clicked.
            await send(ws, "input.text.append", text="click")
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            await send(ws, "input.text.append", text="click", pointer=dict(x=110, y=60))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 20 20" and c["target"] == dict(x=20, y=20, display=7)
            await ack(ws, c)
            await asyncio.wait_for(s.job, 1)
            # Outside the frame: no click, a plain-words error.
            await send(ws, "input.text.append", text="click", pointer=dict(x=10, y=10))
            assert "pointer" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(s.job, 1)
            # A client refusal ends the instant task with its reason.
            await send(ws, "input.text.append", text="open Nonexistent App")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == 'open "Nonexistent"'
            await ack(ws, c, ok=False, error="open_not_found")
            assert "no app or folder" in (await until(ws, "error", code="instant"))["message"]

    asyncio.run(run())


def test_spoken_click_lands_at_the_pointer_from_push_to_talk(monkeypatch):
    """Voice: synthesized PCM and a fake recognizer, never the microphone."""
    NoNetwork(monkeypatch)

    async def run():
        async with client("dry-run", stt="fake:click") as (ws, s):
            await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 1200)  # a square wave, not silence
            await send(ws, "input.audio.end", pointer=dict(x=132, y=74))
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"] == "click 64 48" and c["mode"] == "dry-run"
            await ack(ws, c)
            await until(ws, "task.updated", title="click", state="done")

    asyncio.run(run())


def test_unmatched_text_still_goes_to_the_model(monkeypatch):
    built = []

    class Planner:
        name = "fake:test"
        timing = None

        async def stream(self, *a, **kw):
            yield 'done "ok"\n'

    def provider(*args, **kwargs):
        built.append(args[0])
        return Planner()

    monkeypatch.setattr("freefall.server.session.get_provider", provider)

    async def run():
        async with client("dry-run", decider="fake") as (ws, s):
            await send(ws, "input.text.append", text="find the cheapest flight")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])  # the model's done line
            await asyncio.wait_for(s.job, 3)
            # "again" with no scroll in the last 15 s is not instant either.
            await send(ws, "input.text.append", text="again")
            await until(ws, "computer.label.updated", label="Thinking")
            await ack(ws, (await until(ws, "computer.commands"))["cmds"][0])
            await asyncio.wait_for(s.job, 3)

    asyncio.run(run())
    assert built == ["openai:gpt-6-luna", "openai:gpt-6-luna"]


# ------------------------------------------------------------------ undo
@pytest.mark.parametrize("text", ["undo", "undo that", "take that back", "Please undo that.", "take that back!"])
@pytest.mark.parametrize("plat, chord", [("macos", "cmd+z"), ("linux", "control+z"), ("windows", "control+z")])
def test_undo_phrases_plan_the_platform_shortcut(text, plat, chord):
    m = instant.match(text, platform=plat)
    assert m is not None and m.kind == "undo"
    line = instant.plan(m, 640, 400)[0]
    assert line == "press " + chord
    assert not SafetyGate(platform=plat).needs_risk_check(parse_line(line, width=640, height=400))


@pytest.mark.parametrize(
    "plat, combo, risky",
    [
        ("macos", "press cmd+z", False),
        ("macos", "press control+z", True),
        ("linux", "press control+z", False),
        ("windows", "press control+z", False),
    ],
)
def test_undo_shortcut_risk_check_follows_the_client_platform(plat, combo, risky):
    gate = SafetyGate(platform=plat)
    assert gate.needs_risk_check(parse_line(combo, width=640, height=400)) is risky


@pytest.mark.parametrize(
    "text",
    ["undo the last thing", "undo my last email", "take back that", "undoing", "undo that and open Safari"],
)
def test_undo_like_tasks_go_to_the_model(text):
    assert instant.match(text) is None


class FakeClient:
    """A client double for session logic without sockets: acknowledges every command."""

    def __init__(self):
        self.session = None
        self.commands = []
        self.say = []
        self.via = "pid-events"  # observed.via reported in every acknowledgement
        self.ok = True

    async def send(self, msg):
        event = json.loads(msg)
        if event["type"] == "say":
            self.say.append(event["data"]["text"])
        elif event["type"] == "computer.commands":
            for cmd in event["data"]["cmds"]:
                self.commands.append(cmd)
                reply = {"ok": self.ok}
                if self.via is not None:
                    reply["observed"] = {"via": self.via}
                self.session.resolve(cmd["cmd_id"], reply)


def new_session(mode="background", target_app="FixtureApp", frontmost=None, monkeypatch=None, with_frame=True, platform="macos"):
    def no_model(*args, **kwargs):
        raise AssertionError("a model was built for an instant command")

    if monkeypatch is not None:
        monkeypatch.setattr("freefall.server.session.get_provider", no_model)
    ws = FakeClient()
    s = Session(Config(provider="openai:gpt-6-luna", decider="local"), ws=ws)
    ws.session = s
    s.mode = mode
    s.modes = {"dry-run", "background", "drive", "guide"}
    s.consent = True
    s.platform = platform
    s.target_app = target_app
    s.capture_mode = "app" if target_app else "screen"
    if frontmost:
        s.state["frontmost_app"] = frontmost
    if with_frame:
        s.media(frame())
    return s, ws


async def run_text(s, text):
    await s.start(text)
    await asyncio.wait_for(s.job, 2)


def test_undo_after_typing_targets_the_bound_app_even_when_another_app_is_in_front(monkeypatch):
    chord = "press cmd+z"

    async def run():
        s, ws = new_session("background", "FixtureApp", frontmost="Notes", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert ws.commands[-1]["line"] == 'type "hello"' and ws.commands[-1]["mode"] == "background"
        assert s.journal[-1]["verb"] == "type" and s.journal[-1]["app"] == "FixtureApp"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and ws.commands[-1]["mode"] == "background"
        assert s.journal == []
        # Nothing left to take back: a spoken reply, no command.
        before = len(ws.commands)
        await run_text(s, "undo")
        assert ws.say[-1] == "Nothing to undo yet."
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_undo_after_another_action_says_so_and_does_nothing(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "scroll down")
        assert s.journal[-1]["verb"] == "scroll"
        before = len(ws.commands)
        await run_text(s, "take that back")
        assert "I cannot undo that" in ws.say[-1] and "scroll" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        assert s.journal[-1]["verb"] == "scroll"

    asyncio.run(run())


def test_unbound_session_refuses_to_undo_in_a_different_app(monkeypatch):
    chord = "press cmd+z"

    async def run():
        s, ws = new_session("drive", None, frontmost="Mail", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] == "Mail"
        s.state["frontmost_app"] = "Notes"
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "Mail" in ws.say[-1] and "Notes" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        # Back in Mail it works.
        s.state["frontmost_app"] = "Mail"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and ws.commands[-1]["mode"] == "drive"
        assert s.journal == []

    asyncio.run(run())


def test_unbound_session_refuses_to_undo_when_an_app_is_unknown(monkeypatch):
    async def run():
        # No client.state report yet: the edit's app is unknown.
        s, ws = new_session("drive", None, monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] is None
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "got the last edit" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        assert len(s.journal) == 1

        # The edit went to Mail, but the frontmost app is unknown now.
        s.state["frontmost_app"] = "Mail"
        await run_text(s, "type hi")
        assert s.journal[-1]["app"] == "Mail"
        s.state["frontmost_app"] = None
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "in front now" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        assert s.journal[-1]["app"] == "Mail"

    asyncio.run(run())


def test_undo_refuses_typing_that_contained_a_line_break(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        s.confirmations = False  # the user already accepted the gate's multiline confirmation
        b = s.brain(model=NoModel())
        await b.raw(['type "hello\\nworld"'])  # a model line typed with an escaped newline
        assert s.journal[-1]["verb"] == "type" and s.journal[-1]["undoable"] is False
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "line break" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        assert len(s.journal) == 1

    asyncio.run(run())


def test_dry_run_typing_is_not_journaled_and_dry_run_undo_keeps_the_journal(monkeypatch):
    async def run():
        # Typing planned in dry-run posted nothing, so there is nothing to take back.
        s, ws = new_session("dry-run", "FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert ws.commands[-1]["line"] == 'type "hello"' and ws.commands[-1]["mode"] == "dry-run"
        assert s.journal == []
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert ws.say[-1] == "Nothing to undo yet."
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

        # A real edit undone while in dry-run only plans the press: the entry stays.
        s.mode = "background"
        await run_text(s, "type hello")
        assert s.journal[-1]["verb"] == "type"
        s.mode = "dry-run"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ") and ws.commands[-1]["mode"] == "dry-run"
        assert len(s.journal) == 1
        s.mode = "background"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ") and ws.commands[-1]["mode"] == "background"
        assert s.journal == []

    asyncio.run(run())


def test_drive_undo_follows_the_frontmost_app_even_when_bound_to_a_target(monkeypatch):
    chord = "press cmd+z"

    async def run():
        # Drive posts system input: even with a bound target app the edit went
        # to the app in front, so undo must land there too.
        s, ws = new_session("drive", "FixtureApp", frontmost="Notes", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] == "Notes"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and ws.commands[-1]["mode"] == "drive"
        assert s.journal == []

        # Private mode hides the frontmost app when another app is in front: in
        # drive the edit's app is unknown, so undo refuses (fail closed).
        s.state["frontmost_app"] = None
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] is None
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "got the last edit" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

        # Background stays bound to FixtureApp: known even with the frontmost
        # app hidden, so undo runs there.
        s.journal.clear()
        s.mode = "background"
        await run_text(s, "type hi")
        assert s.journal[-1]["app"] == "FixtureApp"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and ws.commands[-1]["mode"] == "background"
        assert s.journal == []

    asyncio.run(run())


def test_undo_refuses_typing_written_straight_into_the_field(monkeypatch):
    async def run():
        # The AX value path writes the field directly: the app's own undo does
        # not reliably take that back, so undo refuses and sends no key.
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        ws.via = "ax-value"
        await run_text(s, "type hello")
        assert s.journal[-1]["undoable"] is False
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "straight into the field" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

        # AX insert (selected text) is not the AX value path: undo still runs.
        ws.via = "ax-insert"
        await run_text(s, "type hi")
        assert s.journal[-1]["undoable"] is True
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ")
        assert s.journal == []

    asyncio.run(run())


def test_undo_only_works_within_the_time_window(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        s.journal[-1]["t"] -= 46  # older than the 45 s window
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "seconds ago" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

        # A fresh edit inside the window still works.
        await run_text(s, "type hi")
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ")
        assert s.journal == []

    asyncio.run(run())


def test_undo_takes_back_one_step_only(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "type first")
        await run_text(s, "type second")
        # Starting a new acting line invalidates the older entry up front.
        assert len(s.journal) == 1 and s.journal[-1]["line"] == 'type "second"'
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ")
        assert s.journal == []  # no walking back to "type first"
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert ws.say[-1] == "Nothing to undo yet."
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_drive_undo_after_element_typing_needs_the_target_in_front(monkeypatch):
    from types import SimpleNamespace
    chord = "press cmd+z"

    async def run():
        s, ws = new_session("drive", "FixtureApp", frontmost="Notes", monkeypatch=monkeypatch)
        s.note_action(SimpleNamespace(verb="el_type", args={"text": "hello"}, raw='type #3 "hello"'), "ax-insert")
        assert s.journal[-1]["app"] == "FixtureApp"
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "FixtureApp" in ws.say[-1] and "Notes" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []
        s.state["frontmost_app"] = "FixtureApp"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and s.journal == []

    asyncio.run(run())


def test_client_state_without_frontmost_app_clears_the_old_name(monkeypatch):
    async def run():
        s, ws = new_session("drive", None, frontmost="Mail", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] == "Mail"
        # A Private-mode report omits frontmost_app when another app is in front.
        await s.receive(json.dumps({"type": "client.state", "data": {"held": []}}))
        assert s.state.get("frontmost_app") is None
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "in front now" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_unbound_background_typing_records_no_recipient(monkeypatch):
    async def run():
        s, ws = new_session("background", None, frontmost="Mail", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] is None
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "got the last edit" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_dry_run_undo_after_a_drive_edit_uses_the_recorded_mode(monkeypatch):
    async def run():
        s, ws = new_session("drive", "FixtureApp", frontmost="Notes", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert s.journal[-1]["app"] == "Notes"
        s.mode = "dry-run"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"].startswith("press ") and ws.commands[-1]["mode"] == "dry-run"
        assert len(s.journal) == 1  # dry-run only plans; the entry stays

    asyncio.run(run())


def test_a_failed_ack_does_not_leave_an_edit_undoable(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        ws.ok = False  # unacknowledged: the action may still have posted
        await run_text(s, "scroll down")
        assert s.journal == []
        ws.ok = True
        await run_text(s, "undo that")
        assert ws.say[-1] == "Nothing to undo yet."

        # A failed undo acknowledgement also consumes the entry, so the
        # shortcut is never pressed twice.
        await run_text(s, "type hi")
        assert s.journal
        ws.ok = False
        await run_text(s, "undo that")
        assert s.journal == []
        ws.ok = True
        await run_text(s, "undo that")
        assert ws.say[-1] == "Nothing to undo yet."

    asyncio.run(run())


def test_undo_before_the_first_frame_waits_for_one(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", with_frame=False, monkeypatch=monkeypatch)
        await s.start("undo that")
        s.media(frame())
        await asyncio.wait_for(s.job, 2)
        assert ws.say[-1] == "Nothing to undo yet."

    asyncio.run(run())


def test_user_takeover_nack_clears_the_journal(monkeypatch):
    async def run():
        s, ws = new_session("drive", "FixtureApp", frontmost="FixtureApp", monkeypatch=monkeypatch)
        await run_text(s, "type hello")
        assert len(s.journal) == 1
        # The user takes over (typed or moved the pointer into the session):
        # an older edit must not be undone across their input.
        await s.receive(json.dumps({"type": "computer.input.nack",
                                    "data": {"scope": "user-input", "cmd_ids": [], "released": []}}))
        assert s.journal == []
        # The takeover asks for a fresh frame before any further acting line.
        await asyncio.sleep(0.05)  # let the monotonic clock pass the stop time
        s.media(frame(seq=18))
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert ws.say[-1] == "Nothing to undo yet."
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_undo_refuses_typing_when_the_client_did_not_report_via(monkeypatch):
    async def run():
        s, ws = new_session("background", "FixtureApp", monkeypatch=monkeypatch)
        ws.via = None  # no observed.via in the acknowledgement
        await run_text(s, "type hello")
        assert s.journal[-1]["undoable"] is False
        before = len(ws.commands)
        await run_text(s, "undo that")
        assert "did not report how the text was entered" in ws.say[-1]
        assert [c for c in ws.commands[before:] if not c["line"].startswith("say ")] == []

    asyncio.run(run())


def test_drive_undo_matches_a_bundle_id_target_with_its_display_name(monkeypatch):
    from types import SimpleNamespace
    chord = "press cmd+z"

    async def run():
        s, ws = new_session("drive", "com.apple.TextEdit", frontmost="TextEdit", monkeypatch=monkeypatch)
        s.note_action(SimpleNamespace(verb="el_type", args={"text": "hello"}, raw='type #3 "hello"'), "ax-insert")
        assert s.journal[-1]["app"] == "com.apple.TextEdit"
        await run_text(s, "undo that")
        assert ws.commands[-1]["line"] == chord and s.journal == []

    asyncio.run(run())

