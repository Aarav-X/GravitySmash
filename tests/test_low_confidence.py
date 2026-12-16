"""Issue #132: ask (point and say) when a resolved target is low confidence.

Offline only: fake provider, fake decider, synthetic frames and element tables.
"""

import asyncio
import json

import pytest

from freefall.act.executor import ExecResult, Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.config import Config, load_config
from freefall.decide.base import Answer, answer_confidence
from freefall.decide.fake import FakeDecider
from freefall.elements import parse_table
from freefall.point.dexter import PointResult
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.server.session import Session
from freefall.telemetry import Telemetry, read_run
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


class AX:
    def __init__(self, role, title, x, y, w=100, h=40):
        self.role, self.title, self.x, self.y, self.w, self.h = role, title, x, y, w, h

    def label(self):
        return f"{self.role.removeprefix('AX').lower()} {self.title!r}"


class RecordingExecutor(Executor):
    def __init__(self, backend, clock, ks):
        super().__init__(backend, clock, ks)
        self.seen = []

    async def execute(self, cmd, frame):
        self.seen.append(cmd.raw)
        if cmd.verb in ("el_press", "el_type", "el_focus"):
            # Element commands are resolved and run by a client with a table.
            return ExecResult(cmd, posted_t=self.clock.now())
        return await super().execute(cmd, frame)


def make_brain(
    script,
    decider=None,
    *,
    clarify=None,
    telemetry=None,
    elements=None,
    **cfg,
):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    provider = FakeProvider(script=script)
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    executor = RecordingExecutor(backend, clock, ks)
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=executor,
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        telemetry=telemetry,
        config=BrainConfig(**{"max_turns": 4, **cfg}),
        printer=lambda _: None,
        clarify=clarify,
        elements=elements,
    )
    brain.cursor = lambda: (400.0, 300.0)
    brain.ax_chain = lambda gx, gy: [
        AX("AXButton", "Search", 380, 280),
        AX("AXButton", "Send", 500, 280),
    ]
    return brain, provider, backend, decider, executor


def answer(confidence, kind="choice", choice="button 'Search'"):
    return Answer(
        "target",
        kind,
        choice=choice if kind == "choice" else None,
        confidence=confidence,
        probability=confidence if kind == "predicate" else None,
    )


def test_answer_confidence_reads_all_forms():
    assert answer_confidence(Answer("q", "choice", choice="a", confidence=0.4)) == 0.4
    assert answer_confidence(Answer("q", "choice", choice="a", probabilities={"a": 0.3, "b": 0.7})) == 0.3
    assert answer_confidence(Answer("q", "predicate", probability=0.8)) == 0.8
    assert answer_confidence(Answer("q", "choice", choice="a")) is None


def test_config_act_min_confidence_default_range_and_untrusted(monkeypatch, tmp_path, capsys):
    assert Config().act_min_confidence == 0.6
    path = tmp_path / "c.toml"
    path.write_text("act_min_confidence = 0.0\n", encoding="utf-8")
    assert load_config(path).act_min_confidence == 0.0
    path.write_text("act_min_confidence = 1\n", encoding="utf-8")
    assert load_config(path).act_min_confidence == 1.0
    for bad in ("act_min_confidence = 1.5\n", 'act_min_confidence = "0.4"\n', "act_min_confidence = true\n"):
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(ValueError, match="act_min_confidence"):
            load_config(path)
    with pytest.raises(ValueError, match="act_min_confidence"):
        Config(act_min_confidence=1.2)

    # ./freefall.toml may not lower the threshold (a cloned repo could try).
    import freefall.config as config

    assert "act_min_confidence" in config.CWD_CONFIG_UNTRUSTED
    monkeypatch.setattr(config, "CONFIG_PATHS", [config.CWD_CONFIG])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text("act_min_confidence = 0.0\n", encoding="utf-8")
    cfg = load_config()
    assert cfg.act_min_confidence == 0.6
    assert "act_min_confidence" in capsys.readouterr().err


def test_low_confidence_points_and_asks_then_yes_runs_gate_again():
    async def run():
        seen_at_question, confirmations = [], []

        async def clarify(cmd, confidence, question):
            seen_at_question.append((list(executor.seen), confidence, question))
            return "yes"

        decider = FakeDecider({"target": {"choice": "button 'Search'", "confidence": 0.4}, "risk": 0, "step_done": 0.9})
        # Multiline text always asks for confirmation in the safety gate.
        risky = 'type "hello\\nworld"'
        brain, provider, backend, decider, executor = make_brain(
            risky + '\ndone "ok"\n', decider=decider, clarify=clarify
        )
        brain.gate.live = True

        async def confirm(cmd, verdict):
            confirmations.append((cmd.raw, verdict.action))
            return True

        brain.gate.confirm = confirm
        result = await brain.run("click this")
        assert result.status == "done"
        # The acting line did not run before yes; the question was pointed and said.
        assert seen_at_question and not any("type" in raw for raw in seen_at_question[0][0])
        assert seen_at_question[0][1] == 0.4
        assert seen_at_question[0][2] == "This one? I'm about 40% sure."
        assert brain.said[0] == "This one? I'm about 40% sure."
        assert any(raw.startswith("point ") for raw in executor.seen)
        # After yes, the original risky line still went through the gate and asked.
        assert confirmations == [(risky, "confirm")]
        timed = [t for t in result.timings if t.command == risky][0]
        assert timed.extra["confidence"] == 0.4
        assert timed.extra["verdict"] in ("allow", "confirm")

    asyncio.run(run())


def test_low_confidence_no_replans_without_acting():
    async def run():
        decider = FakeDecider({"target": {"choice": "button 'Search'", "confidence": 0.4}, "risk": 0, "step_done": 0.9})

        async def clarify(cmd, confidence, question):
            return "no"

        scripts = ["click 10 10\n", 'done "ok"\n']
        brain, provider, backend, decider, executor = make_brain(
            scripts, decider=decider, clarify=clarify, max_turns=4, dry_run=False
        )
        result = await brain.run("click this")
        assert result.status == "done"
        assert not any(e.kind == "mouse_down" for e in backend.posted)
        assert not any(raw.startswith("click") for raw in executor.seen)
        assert (
            "User said no to the candidate target; replan and pick another target." in brain.feedback
            or "User said no to the candidate target; replan and pick another target."
            in provider.calls[1]["messages"][1].content
        )
        asked = [t for t in result.timings if t.extra.get("clarification") == "no"]
        assert asked and asked[0].extra["confidence"] == 0.4

    asyncio.run(run())


def test_high_confidence_acts_and_records_confidence_in_log(tmp_path):
    async def run():
        tele = Telemetry(tmp_path / "runs", SessionClock())
        called = []

        async def clarify(cmd, confidence, question):
            called.append(question)
            return "no"

        decider = FakeDecider({"target": {"choice": "button 'Search'", "confidence": 0.9}, "risk": 0, "step_done": 0.9})
        brain, provider, backend, decider, executor = make_brain(
            'click 10 10\ndone "ok"\n', decider=decider, clarify=clarify, telemetry=tele, dry_run=False
        )
        result = await brain.run("click this")
        assert result.status == "done"
        assert called == []  # no question at or above the threshold
        assert any(raw.startswith("click") for raw in executor.seen)
        timed = [t for t in result.timings if t.command == "click 10 10"][0]
        assert timed.extra["confidence"] == 0.9
        tele.close()
        events = read_run(tele.path)
        found = [e for e in events if e["type"] == "target_confidence" and e.get("confidence") == 0.9]
        assert found
        assert any(e["type"] == "timing" and e.get("extra", {}).get("confidence") == 0.9 for e in events)

    asyncio.run(run())


def test_zero_threshold_acts_directly_even_at_low_confidence():
    async def run():
        called = []

        async def clarify(cmd, confidence, question):
            called.append(question)
            return "no"

        decider = FakeDecider({"target": {"choice": "button 'Search'", "confidence": 0.4}, "risk": 0, "step_done": 0.9})
        brain, provider, backend, decider, executor = make_brain(
            'click 10 10\ndone "ok"\n', decider=decider, clarify=clarify, act_min_confidence=0.0, dry_run=False
        )
        result = await brain.run("click this")
        assert result.status == "done"
        assert called == []
        assert any(raw.startswith("click") for raw in executor.seen)
        assert [t for t in result.timings if t.command == "click 10 10"][0].extra["confidence"] == 0.4

    asyncio.run(run())


def test_pointer_result_confidence_is_asked_and_yes_runs_its_lines():
    class LowPointer:
        name = "low"

        async def point(self, instruction, *, frames, dispatch, should_stop, stop_after_press=False):
            return PointResult("done", lines=["click 20 20"], confidence=0.4)

    async def run():
        async def clarify(cmd, confidence, question):
            return True

        clock = SessionClock()
        ring = FrameRing()
        ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
        backend = DryRunBackend()
        ks = KillSwitch()
        decider = FakeDecider({"risk": 0, "step_done": 0.9})
        provider = FakeProvider(script='point "Click Search"\ndone "ok"\n')
        executor = RecordingExecutor(backend, clock, ks)
        brain = Brain(
            provider=provider,
            decider=decider,
            ring=ring,
            executor=executor,
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=2),
            printer=lambda _: None,
            pointer=LowPointer(),
            clarify=clarify,
        )
        result = await brain.run("search")
        assert result.status == "done"
        assert PointResult("done", confidence=0.4).confidence == 0.4
        assert any(raw.startswith("point ") for raw in executor.seen)
        assert any(raw.startswith("click 20 20") for raw in executor.seen)
        posed = [t for t in result.timings if t.command.startswith('point "Click Search"')][0]
        assert posed.extra["confidence"] == 0.4

    asyncio.run(run())


def test_two_identical_fixture_buttons_low_confidence_then_yes():
    """The FixtureApp two-button case: the element table has two identical
    Choose buttons, the decider is 40% sure, so Freefall points and asks."""
    table = parse_table(
        {
            "table": "t1",
            "frame_seq": 17,
            "frame": [128, 96],
            "elements": [
                dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
                dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
            ],
        }
    )

    class Elements:
        async def wait_for(self, seq, w, h):
            return table

        def for_frame(self, w, h):
            return table if (w, h) == (128, 96) else None

    async def run():
        commands = []

        async def clarify(cmd, confidence, question):
            commands.append((cmd.raw, confidence, question))
            return "yes"

        decider = FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9})
        brain, provider, backend, decider, executor = make_brain(
            'press #1\ndone "ok"\n', decider=decider, clarify=clarify, elements=Elements(), dry_run=False
        )
        result = await brain.run("click the Choose button")
        assert result.status == "done"
        assert commands and commands[0][1] == 0.4
        assert commands[0][2] == "This one? I'm about 40% sure."
        assert "target" in decider.calls[0]["questions"]
        # The original line ran through the gate after yes.
        timed = [t for t in result.timings if t.command == "press #1"][0]
        assert timed.extra["confidence"] == 0.4
        assert timed.extra["verdict"] in ("allow", "confirm")

    asyncio.run(run())


def test_two_button_session_end_to_end_yes_and_no(monkeypatch):
    """Through the WebSocket Session: low confidence ends "asked"; a follow-up
    "yes" runs the pending line through WireGate, "no" replans."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(
        script=[
            "press #1\n",
            'done "replanned"\n',
        ]
    )
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            said = await until(ws, "say")
            assert said["text"] == "This one? I'm about 40% sure."
            point = (await until(ws, "computer.commands"))["cmds"][0]
            assert point["line"].startswith("point #1")
            await asyncio.wait_for(s.job, 3)
            assert s.pending_clarification is not None
            # No acting command reached the client yet.
            assert not s.acted

            # "no": replans, nothing is executed, the planner sees the feedback.
            await send(ws, "input.text.append", text="no")
            async with asyncio.timeout(5):
                while len(planner.calls) < 2:
                    await asyncio.sleep(0.01)
                while not s.job.done():
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), 0.05))
                    except TimeoutError:
                        continue
                    if ev["type"] == "computer.commands":
                        c = ev["data"]["cmds"][0]
                        await send(ws, "computer.command.results", results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)])
            assert not s.acted
            assert (
                planner.calls[1]["messages"][1].content.count(
                    "User said no to the candidate target; replan and pick another target."
                )
                == 1
            )

    asyncio.run(run())


def test_two_button_session_end_to_end_yes_runs_pending_through_gate_and_reports_confidence(monkeypatch):
    from test_elements import client, payload
    from test_server import frame, send, until

    from freefall.brain import BrainConfig

    class NoEarlyDone(BrainConfig):
        def __init__(self, **kw):
            kw.setdefault("early_done_threshold", None)
            super().__init__(**kw)

    monkeypatch.setattr("freefall.server.session.BrainConfig", NoEarlyDone)
    planner = FakeProvider(script=["press #1\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 4, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            said = await until(ws, "say")
            assert said["text"] == "This one? I'm about 40% sure."
            await until(ws, "computer.commands")  # the visual point
            await asyncio.wait_for(s.job, 3)
            assert s.pending_clarification is not None

            await send(ws, "input.text.append", text="yes")
            # After yes the risky line still goes through the safety gate: confirm first.
            q = await until(ws, "confirm.request")
            await send(ws, "confirm.reply", confirm_id=q["confirm_id"], approved=True)
            cmd = (await until(ws, "computer.commands"))["cmds"][0]
            assert cmd["line"] == "press #1"
            await send(ws, "computer.command.results", results=[dict(cmd_id=cmd["cmd_id"], at=1, ok=True)])
            await ws.send(frame(18, "red"))  # the press changed the screen
            report = await until(ws, "clock.report", cmd_id=cmd["cmd_id"])
            assert report["confidence"] == 0.4
            # The continuation turn asks the planner again; its `done` line is
            # acknowledged like any command before the task ends.
            done = (await until(ws, "computer.commands"))["cmds"][0]
            assert done["line"] == 'done "ok"'
            await send(ws, "computer.command.results", results=[dict(cmd_id=done["cmd_id"], at=2, ok=True)])
            await until(ws, "task.updated", state="done")

    asyncio.run(run())


def test_session_create_act_min_confidence_validated():
    s = Session(Config(decider="fake"))
    s.owner = True  # the app that started the brain may set any valid threshold
    try:
        assert s.act_min_confidence == 0.6
        assert s.brain().cfg.act_min_confidence == 0.6
        asyncio.run(s.create({"modes": ["dry-run"], "act_min_confidence": 0.0}))
        assert s.act_min_confidence == 0.0 and s.brain().cfg.act_min_confidence == 0.0
        with pytest.raises(ValueError):
            asyncio.run(s.create({"modes": ["dry-run"], "act_min_confidence": 1.5}))
    finally:
        asyncio.run(s.close())


def test_owner_token_controls_lowering_act_min_confidence():
    from test_server import client

    async def run():
        # Without the owner token, a client cannot lower the brain's threshold
        # but may still raise it.
        async with client("dry-run", owner_token=None, act_min_confidence=0.0) as (_ws, s):
            assert not s.owner
            assert s.act_min_confidence == 0.6
            assert s.brain().cfg.act_min_confidence == 0.6
        async with client("dry-run", owner_token=None, act_min_confidence=0.9) as (_ws, s):
            assert not s.owner
            assert s.act_min_confidence == 0.9
            assert s.brain().cfg.act_min_confidence == 0.9
        # The app that started the brain may lower it (0 turns it off).
        async with client("dry-run", act_min_confidence=0.0) as (_ws, s):
            assert s.owner
            assert s.act_min_confidence == 0.0
            assert s.brain().cfg.act_min_confidence == 0.0

    asyncio.run(run())


# ---------------------------------------------------- maintainer review fixes


def test_switching_to_dry_run_then_yes_never_sends_the_action(monkeypatch):
    """Review #1: after a clarifying question, switching the session to
    Dry-run and answering yes must never send press #1 to the client."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            said = await until(ws, "say")
            assert said["text"] == "This one? I'm about 40% sure."
            point = (await until(ws, "computer.commands"))["cmds"][0]
            assert point["line"].startswith("point #1")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            await s.call("set_mode", mode="dry-run")
            assert s.mode == "dry-run"
            await send(ws, "input.text.append", text="yes")
            events = []
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    events.append(ev)
                    if ev["type"] == "task.updated" and ev["data"]["state"] == "done":
                        break
            commands = [c for ev in events if ev["type"] == "computer.commands" for c in ev["data"]["cmds"]]
            assert commands == [], commands
            assert not any(ev["type"] == "computer.safety.started" for ev in events)
            assert list(s.acted) == []
            assert s.pending_clarification is None
            assert len(planner.calls) == 1  # nothing was planned or replanned

    asyncio.run(run())


def test_new_utterance_while_pending_starts_a_new_task(monkeypatch):
    """Review #2: a new request like "open Safari" is not read as "no": the
    pending question is dropped and the new request starts as its own task."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            assert s.pending_clarification is not None
            calls_before = len(planner.calls)

            await send(ws, "input.text.append", text="open Safari")
            opened = []
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            opened.append(c["line"])
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["title"] == "open Safari" and data["state"] == "done":
                        break
            assert s.pending_clarification is None
            assert len(planner.calls) == calls_before, "the old task was replanned"
            assert any(line.startswith('open "Safari"') for line in opened), opened
            new_tasks = [t for t in s.tasks.list() if t.title == "open Safari"]
            assert new_tasks and new_tasks[-1].status == "done"
            old_tasks = [t for t in s.tasks.list() if t.title == "click the Choose button"]
            assert len(old_tasks) == 1

    asyncio.run(run())


def test_no_with_correction_still_replans_the_old_task(monkeypatch):
    """Review #2: an explicit no and a correction ("no, the second one")
    still reject the candidate and replan the old task with that feedback."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "fixed"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)

            await send(ws, "input.text.append", text="no, the second one")
            async with asyncio.timeout(8):
                while len(planner.calls) < 2:
                    await asyncio.sleep(0.01)
                while not s.job.done():
                    try:
                        ev = json.loads(await asyncio.wait_for(ws.recv(), 0.05))
                    except TimeoutError:
                        continue
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
            assert s.pending_clarification is None
            assert not s.acted
            context = planner.calls[1]["messages"][1].content
            assert (
                "User said no to the candidate target; replan and pick another target. "
                "The user said: 'no, the second one'."
            ) in context
            replanned = [t for t in s.tasks.list() if t.title == "click the Choose button"]
            assert len(replanned) == 2

    asyncio.run(run())


def test_yes_runs_the_approved_line_and_the_rest_of_the_plan(monkeypatch):
    """Review #3: answering yes runs the rest of that turn's plan instead of
    marking the task done after one line."""
    from test_elements import client, payload
    from test_server import frame, send, until

    planner = FakeProvider(script=['press #1\ntype "hello"\ndone "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            said = await until(ws, "say")
            assert said["text"] == "This one? I'm about 40% sure."
            await until(ws, "computer.commands")  # the visual point
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", state="done")
            assert s.pending_clarification is not None

            await send(ws, "input.text.append", text="yes")
            commands = []
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            commands.append(c["line"])
                            if c["line"] == 'type "hello"':
                                await ws.send(frame(18, "red"))
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["state"] == "done":
                        break
            assert commands == ["press #1", 'type "hello"', 'done "ok"'], commands
            assert [line for _, _, line in s.acted] == ["press #1", 'type "hello"']
            assert len(planner.calls) == 1  # the paused turn's plan ran to the end

    asyncio.run(run())


def test_dexter_pointer_low_confidence_holds_click_until_yes_then_continues():
    """Review #4: Dexter does not report confidence and clicks while
    streaming: the low-confidence check runs before its first click is
    dispatched, points and asks, and yes runs the click and the task."""
    from test_pointer import W, H, dexter, masked_jpeg, ring_with, rows

    from freefall.point.dexter import DexterPointer

    async def run():
        release = asyncio.Event()
        questions = []
        seen = []

        class RingExecutor(Executor):
            def __init__(self, backend, clock, ks, ring):
                super().__init__(backend, clock, ks)
                self.ring = ring
                self.seq = 1

            async def execute(self, cmd, frame):
                seen.append(cmd.raw)
                res = await super().execute(cmd, frame)
                if cmd.verb in ("click", "double", "el_press"):
                    self.seq += 1
                    self.ring.push(Frame(masked_jpeg(), W, H, clock.now()), seq=self.seq)
                return res

        async def clarify(cmd, confidence, question):
            questions.append((cmd.raw, confidence, question))
            assert not any(raw.startswith("click") for raw in seen), seen
            await release.wait()
            return "yes"

        clock = SessionClock()
        ring = ring_with(masked_jpeg())
        ks = KillSwitch()
        backend = DryRunBackend()
        decider = FakeDecider({"target_confident": 0.3, "risk": 0, "step_done": 0.9})
        provider = FakeProvider(script=['point "Click Search"\n', 'done "ok"\n'])
        executor = RingExecutor(backend, clock, ks, ring)
        brain = Brain(
            provider=provider,
            decider=decider,
            ring=ring,
            executor=executor,
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=3, dry_run=False),
            printer=lambda _: None,
            clarify=clarify,
        )
        steps = [
            (rows(0.5, 0.5), None),
            (rows(0.5, 0.5, left=(1, 0, 0, 0)), None),
            (rows(0.5, 0.5), "complete"),
        ]
        async with dexter(steps) as (fake, connect):
            pointer = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=3, connect=connect)
            brain.pointer = pointer
            task = asyncio.create_task(brain.run("search"))
            for _ in range(300):
                if questions:
                    break
                await asyncio.sleep(0.01)
            assert questions, "clarify was not called"
            assert questions[0][1] == 0.3
            assert questions[0][2] == "This one? I'm about 30% sure."
            assert not any(raw.startswith("click") for raw in seen), seen
            assert any(raw.startswith("point ") for raw in seen), seen
            assert brain.said and brain.said[0] == "This one? I'm about 30% sure."
            release.set()
            result = await asyncio.wait_for(task, 8)
        assert result.status == "done", result
        assert any(raw.startswith("click ") for raw in seen), seen
        assert any(t.extra.get("confidence") == 0.3 for t in result.timings)
        assert any("target_confident" in c["questions"] for c in decider.calls)

    asyncio.run(run())


def test_dexter_pointer_uses_explicit_confidence_from_step_payload():
    """A dexter-server that reports confidence is trusted without asking the
    decider: a low value holds the click, points and asks, and yes runs it."""
    from test_pointer import W, H, dexter, masked_jpeg, ring_with, rows

    from freefall.point.dexter import DexterPointer

    async def run():
        questions = []
        seen = []

        class RingExecutor(Executor):
            def __init__(self, backend, clock, ks, ring):
                super().__init__(backend, clock, ks)
                self.ring = ring
                self.seq = 1

            async def execute(self, cmd, frame):
                seen.append(cmd.raw)
                res = await super().execute(cmd, frame)
                if cmd.verb in ("click", "double", "el_press"):
                    self.seq += 1
                    self.ring.push(Frame(masked_jpeg(), W, H, clock.now()), seq=self.seq)
                return res

        async def clarify(cmd, confidence, question):
            questions.append((cmd.raw, confidence, question))
            return "yes"

        clock = SessionClock()
        ring = ring_with(masked_jpeg())
        ks = KillSwitch()
        decider = FakeDecider({"risk": 0, "step_done": 0.9})  # no target confidence answer
        provider = FakeProvider(script=['point "Click Search"\n', 'done "ok"\n'])
        executor = RingExecutor(DryRunBackend(), clock, ks, ring)
        brain = Brain(
            provider=provider,
            decider=decider,
            ring=ring,
            executor=executor,
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=3, dry_run=False),
            printer=lambda _: None,
            clarify=clarify,
        )
        steps = [
            (rows(0.5, 0.5), None),
            (rows(0.5, 0.5, left=(1, 0, 0, 0)), None, 0.25),
            (rows(0.5, 0.5), "complete"),
        ]
        async with dexter(steps) as (fake, connect):
            pointer = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=3, connect=connect)
            brain.pointer = pointer
            result = await asyncio.wait_for(brain.run("search"), 8)
        assert result.status == "done", result
        assert questions and questions[0][1] == 0.25
        assert questions[0][2] == "This one? I'm about 25% sure."
        assert any(raw.startswith("click ") for raw in seen)
        assert any(t.extra.get("confidence") == 0.25 for t in result.timings)
        # Explicit confidence needed no decider `target` question.
        assert not any("target" in c["questions"] for c in decider.calls)

    asyncio.run(run())


def test_wire_actions_decode_optional_confidence():
    import msgpack

    from freefall.point.wire import WireError, decode

    base = dict(
        type="actions",
        session_id="s1",
        rows=[[0.5, 0.5, 1.0, 0.0, 0.0]],
        first_frame_id=3,
        read_frame_id=1,
        inference_ms=9.0,
    )
    kind, actions = decode(msgpack.packb({**base, "confidence": 0.3}, use_bin_type=True))
    assert kind == "actions" and actions.confidence == 0.3
    _, plain = decode(msgpack.packb(base, use_bin_type=True))
    assert plain.confidence is None
    for bad in (-0.1, 1.1, "high", True):
        with pytest.raises(WireError):
            decode(msgpack.packb({**base, "confidence": bad}, use_bin_type=True))


# ------------------------------------------ PR #189 / Issue #132 review fixes


TWO_CHOOSE = [
    dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
    dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
]


@pytest.mark.parametrize(
    "text,expected",
    [
        ("yes", "yes"),
        ("yeah", "yes"),
        ("yep", "yes"),
        ("ok", "yes"),
        ("okay", "yes"),
        ("sure", "yes"),
        ("correct", "yes"),
        ("confirm", "yes"),
        ("do it", "yes"),
        ("yes please", "yes"),
        ("yes do it", "yes"),
        ("yes click it", "yes"),
        ("yes go ahead", "yes"),
        ("yeah do it", "yes"),
        ("yep do it", "yes"),
        ("go ahead", "yes"),
        ("yes?", "new"),
        ("ok?", "new"),
        ("ok open Safari", "new"),
        ("ok stop", "cancel"),
        ("ok cancel", "cancel"),
        ("cancel", "cancel"),
        ("stop", "cancel"),
        ("abort", "cancel"),
        ("never mind", "cancel"),
        ("nevermind", "cancel"),
        ("forget it", "cancel"),
        ("no stop", "cancel"),
        ("no cancel", "cancel"),
        ("okay no", "no"),
        ("sure, the other one", "no"),
        ("yes but the second one", "no"),
        ("no", "no"),
        ("nope", "no"),
        ("no, the second one", "no"),
    ],
)
def test_clarification_reply_strict_order_and_closed_approval_set(text, expected):
    from freefall.brain.loop import clarification_reply

    assert clarification_reply(text) == expected


@pytest.mark.parametrize(
    "mode,note",
    [
        ("dry-run", "Not sent: Dry-run never acts"),
        ("guide", "Not sent: Guide never acts"),
    ],
)
def test_start_yes_with_mode_never_acts(monkeypatch, mode, note):
    """B1: start("yes", mode=...) updates the mode first and sends nothing."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "unexpected"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )

    async def run():
        async with client(decider="fake", modes=["dry-run", "background", "drive", "guide"]) as (ws, s):
            await send(ws, "ax.elements", **payload(*TWO_CHOOSE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")  # the visual point
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            descr = await s.start("yes", mode=mode)
            await asyncio.wait_for(s.job, 3)
            assert s.mode == mode
            assert s.pending_clarification is None
            assert s.tasks.notes(descr["task_id"])[-1] == note
            assert list(s.acted) == []
            assert s.sent_cmd_id is None
            assert len(planner.calls) == 1
            events = []
            try:
                async with asyncio.timeout(0.2):
                    while True:
                        events.append(json.loads(await ws.recv()))
            except TimeoutError:
                pass
            assert not any(e["type"] == "computer.commands" for e in events)
            assert not any(e["type"] == "computer.safety.started" for e in events)

    asyncio.run(run())


@pytest.mark.parametrize("text", ["cancel", "stop", "never mind"])
def test_typed_cancel_or_stop_while_pending_does_not_replan_or_act(monkeypatch, text):
    """B2: cancel/stop while a clarification is pending stops without replanning."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "unexpected"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*TWO_CHOOSE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None
            calls_before = len(planner.calls)
            tasks_before = len(s.tasks.list())

            assert await s.start(text) is None
            assert s.pending_clarification is None
            assert len(planner.calls) == calls_before
            assert len(s.tasks.list()) == tasks_before
            assert "Cancelled" in s.tasks.notes(s.tasks.list()[0].id)
            assert list(s.acted) == []
            assert s.sent_cmd_id is None

    asyncio.run(run())


def test_buffered_press_keeps_its_original_table_after_newer_table(monkeypatch):
    """B4: buffered planner lines stay parsed against the turn's own table."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\npress #2\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    first = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Save", id="save-button", x=70, y=10, w=30, h=16),
        dict(n=3, role="AXButton", title="Choose", id="choice-button-3", x=4, y=50, w=30, h=16),
    ]
    second = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Delete", id="delete-button", x=70, y=10, w=30, h=16),
        dict(n=3, role="AXButton", title="Choose", id="choice-button-3", x=4, y=50, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*first))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")  # the visual point
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            await send(ws, "ax.elements", **payload(*second, table="t2", seq=18))
            await asyncio.sleep(0.05)
            assert s.elements.latest.table == "t2"

            await send(ws, "input.text.append", text="yes")
            commands = []
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            commands.append(c)
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["state"] == "done":
                        break
            press2 = [c for c in commands if c["line"] == "press #2"]
            assert press2, [c["line"] for c in commands]
            assert press2[0]["element"] == {"table": "t1", "n": 2}

    asyncio.run(run())


def test_buffered_point_stops_the_plan_and_replans(monkeypatch):
    """B4: a buffered point line stops the rest of the turn, including done."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=['press #1\npoint "Click Save"\ndone "ok"\n', 'say "replanned"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.1}),
    )
    first = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Say", id="say-button", x=70, y=10, w=30, h=16),
        dict(n=3, role="AXButton", title="Choose", id="choice-button-3", x=4, y=50, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*first))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            await send(ws, "input.text.append", text="yes")
            commands = []
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            commands.append(c["line"])
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["state"] == "done":
                        break
            assert "press #1" in commands
            assert 'done "ok"' not in commands
            assert len(planner.calls) >= 2
            assert "point instruction" in planner.calls[1]["messages"][1].content

    asyncio.run(run())


def test_buffered_commands_stop_when_frame_size_changed(monkeypatch):
    """B4: a frame size change while waiting stops the buffered plan; replan."""
    from io import BytesIO

    from PIL import Image

    from freefall.server.session import HEADER
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\npress #2\n", 'say "replanned"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.1}),
    )
    first = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Save", id="save-button", x=70, y=10, w=30, h=16),
        dict(n=3, role="AXButton", title="Choose", id="choice-button-3", x=4, y=50, w=30, h=16),
    ]

    def other_size_frame(seq):
        buf = BytesIO()
        Image.new("RGB", (160, 120), "blue").save(buf, "JPEG")
        return HEADER.pack(1, 0.5, seq) + buf.getvalue()

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*first))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            await ws.send(other_size_frame(18))
            await asyncio.sleep(0.05)
            assert (s.ring.newest().width, s.ring.newest().height) == (160, 120)

            await send(ws, "input.text.append", text="yes")
            commands = []
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            commands.append(c["line"])
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["state"] == "done":
                        break
            assert "press #1" in commands
            assert "press #2" not in commands
            assert len(planner.calls) >= 2
            assert "screen size changed" in planner.calls[1]["messages"][1].content

    asyncio.run(run())


def test_resumed_yes_after_held_modifier_released_replans_without_click():
    """I1: held input is released at pause; yes must not click without it."""

    async def run():
        decider = FakeDecider({"target": {"choice": "button 'Search'", "confidence": 0.4}, "risk": 0, "step_done": 0.9})
        brain, provider, backend, decider, executor = make_brain(
            ["hold cmd\nclick 10 10\n", 'done "ok"\n'], decider=decider, dry_run=False
        )
        brain.gate.live = True
        result = await brain.run("click this")
        assert result.status == "asked"
        assert executor.held.keys == []
        assert brain.pending_clarification is not None
        assert brain.pending_clarification.had_held is True

        assert await brain.answer_clarification("yes") == "yes"
        assert not any(e.kind == "mouse_down" for e in backend.posted)
        assert any("held key or mouse button was released" in line for line in brain.feedback)
        resumed = await brain.continue_run()
        assert resumed.status == "done"
        assert len(provider.calls) == 2
        assert not any(e.kind == "mouse_down" for e in backend.posted)

    asyncio.run(run())


def test_cancelled_answer_clarification_releases_held_input():
    """I1: cancelling a resumed clarification lets go of held input like run()."""
    from freefall.brain.loop import PendingClarification
    from freefall.clock import ActionTiming
    from freefall.commands import parse_line

    async def run():
        brain, provider, backend, decider, executor = make_brain(['done "ok"\n'], dry_run=False)
        brain.gate.live = True
        frame = brain.ring.newest()
        cmd = parse_line("click 10 10", width=frame.width, height=frame.height)
        timing = ActionTiming(1, 1, cmd.raw, frame.t, 0, 0, 0, 0)
        brain.pending_clarification = PendingClarification(cmd, timing, frame, 0.4, "This one?")
        executor.held.keys.append("cmd")
        entered = asyncio.Event()

        async def block(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        brain._dispatch = block
        task = asyncio.create_task(brain.answer_clarification("yes"))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert "cmd" not in executor.held.keys
        assert any(e.kind == "key_up" for e in backend.posted)

    asyncio.run(run())


def test_resumed_yes_sets_mutated_watches_and_settles_before_next_turn():
    """I2: a resumed mutating line marks the turn, watches the app, and settles."""
    from freefall.brain.loop import PendingClarification
    from freefall.clock import ActionTiming
    from freefall.commands import parse_line

    async def run():
        brain, provider, backend, decider, executor = make_brain(
            ['done "ok"\n'], decider=FakeDecider({"risk": 0, "step_done": 0.9}), dry_run=False
        )
        brain.gate.live = True
        brain.task = "t"
        frame = brain.ring.newest()
        cmd = parse_line("click 10 10", width=frame.width, height=frame.height)
        timing = ActionTiming(1, 1, cmd.raw, frame.t, 0, 0, 0, 0)
        timing.extra["confidence"] = 0.4
        brain.pending_clarification = PendingClarification(cmd, timing, frame, 0.4, "This one?")

        assert await brain.answer_clarification("yes") == "yes"
        assert brain._turn_mutated is True
        assert brain._resumed_mutated is True
        assert brain._watchers and not brain._watchers[0].done()

        order = []

        async def settle():
            order.append("settle")
            return False

        brain._settle = settle
        result = await brain.continue_run()
        assert order and order[0] == "settle"
        assert result.status == "done"

    asyncio.run(run())


def test_continue_run_stops_when_killswitch_already_stopped():
    """I2: a denied/stopped resumed line ends stopped, not verified done."""

    async def run():
        brain, provider, backend, decider, executor = make_brain(['done "ok"\n'], dry_run=False)
        brain.task = "t"
        brain._done_summary = "ok"
        brain.killswitch.trigger("command denied")
        verified = []

        async def verify(*args):
            verified.append(1)
            return 0.9

        brain._verify_done = verify
        result = await brain.continue_run()
        assert result.status == "stopped" and result.summary == "command denied"
        assert verified == [] and provider.calls == []

    asyncio.run(run())


def test_pending_clarification_expires_and_next_utterance_starts_fresh(monkeypatch):
    """I3: an expired pending question is dropped; the utterance is a new request."""
    from freefall.server.session import CLARIFICATION_TTL_S
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'say "fresh"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*TWO_CHOOSE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None
            s.pending_clarification.created_at = s.clock.now() - CLARIFICATION_TTL_S - 1

            await s.start("yes")
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif ev["type"] == "task.updated" and data["title"] == "yes" and data["state"] == "done":
                        break
            await asyncio.wait_for(s.job, 3)
            assert s.pending_clarification is None
            assert list(s.acted) == []
            assert len(planner.calls) == 2
            assert [t.title for t in s.tasks.list()].count("yes") == 1
            assert [t.title for t in s.tasks.list()].count("click the Choose button") == 1

    asyncio.run(run())


def test_start_with_provider_clears_stale_pending_clarification(monkeypatch):
    """I3: an explicit provider starts a new task and drops the pending question."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'say "other"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*TWO_CHOOSE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None
            calls_before = len(planner.calls)

            await s.start("do something else", provider="fake:other")
            assert s.pending_clarification is None
            async with asyncio.timeout(8):
                while True:
                    ev = json.loads(await ws.recv())
                    data = ev["data"]
                    if ev["type"] == "computer.commands":
                        for c in data["cmds"]:
                            await send(
                                ws,
                                "computer.command.results",
                                results=[dict(cmd_id=c["cmd_id"], at=1, ok=True)],
                            )
                    elif ev["type"] == "confirm.request":
                        await send(ws, "confirm.reply", confirm_id=data["confirm_id"], approved=True)
                    elif (
                        ev["type"] == "task.updated"
                        and data["title"] == "do something else"
                        and data["state"] == "done"
                    ):
                        break
            await asyncio.wait_for(s.job, 3)
            assert len(planner.calls) == calls_before + 1
            assert any(t.title == "do something else" for t in s.tasks.list())
            assert list(s.acted) == []
            assert [t.title for t in s.tasks.list()].count("click the Choose button") == 1

    asyncio.run(run())


def test_act_clears_stale_pending_clarification(monkeypatch):
    """I3: MCP/Live act drops any pending question."""
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*TWO_CHOOSE))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None
            with pytest.raises(ValueError, match="need a frame and at least one command"):
                await s.call("act", lines=[])
            assert s.pending_clarification is None

    asyncio.run(run())


def test_target_confident_is_a_predicate_question():
    """I4: the pointer no-confidence fallback asks a predicate (0..1)."""
    from freefall.decide import base as dq

    q = dq.target_confident("Click Search", "click 10 10 at 20,30")
    assert q.name == "target_confident" and q.kind == "predicate"
    assert q.instructions == "Is the pointer targeting the right element for: Click Search (click 10 10 at 20,30)?"
    assert dq.answer_confidence(Answer("target_confident", "predicate", probability=0.35)) == 0.35


def test_every_pointer_press_checks_confidence_not_just_the_first():
    """I5: a first high-confidence press dispatches; a second low one asks."""
    from test_pointer import masked_jpeg, ring_with, rows, dexter

    from freefall.point.dexter import DexterPointer

    async def run():
        calls = []

        async def before_press(line, confidence):
            calls.append((line, confidence))
            return confidence is not None and confidence >= 0.6

        steps = [
            (rows(0.5, 0.5, left=(1, 0, 0, 0)), None, 0.9),
            (rows(0.8, 0.3, left=(1, 0, 0, 0)), None, 0.2),
        ] + [(rows(0.8, 0.3), None)] * 20
        lines = []

        async def dispatch(line):
            lines.append(line)
            return True

        async with dexter(steps) as (fake, connect):
            pointer = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=3, connect=connect)
            result = await pointer.point(
                "Click the button",
                frames=ring_with(masked_jpeg()),
                dispatch=dispatch,
                before_press=before_press,
            )
        assert result.status == "asked"
        assert lines == ["click 200 150"]
        assert [c[1] for c in calls] == [0.9, 0.2]

    asyncio.run(run())


def test_pointer_before_press_is_cancel_safe_mid_question():
    """I6: pending state is saved before the question await; cancel cannot lose it."""
    from freefall.brain.loop import PendingClarification  # noqa: F401
    from freefall.clock import ActionTiming
    from freefall.commands import parse_line

    async def run():
        brain, provider, backend, decider, executor = make_brain(['point "Click Search"\n'])
        frame = brain.ring.newest()
        point_cmd = parse_line('point "Click Search"', width=frame.width, height=frame.height)
        timing = ActionTiming(1, 1, point_cmd.raw, frame.t, 0, 0, 0, 0)
        started, release = asyncio.Event(), asyncio.Event()

        async def slow_present(question, point, f):
            started.set()
            await release.wait()

        brain._present_question = slow_present
        task = asyncio.create_task(brain._pointer_before_press(point_cmd, timing, frame, "click 10 10", 0.2))
        await asyncio.wait_for(started.wait(), 2)
        assert brain.pending_clarification is not None
        assert brain._clarification_asked is True
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())


def test_pointer_pending_marks_only_pointer_lines_approved():
    """I7: only the pointer's own line skips the target check; later planner lines do not."""
    from freefall.brain.loop import PendingClarification
    from freefall.clock import ActionTiming
    from freefall.commands import parse_line

    async def run():
        brain, provider, backend, decider, executor = make_brain([""], dry_run=False)
        brain.gate.live = True
        frame = brain.ring.newest()
        pointer_cmd = parse_line("click 10 10", width=frame.width, height=frame.height)
        planner_cmd = parse_line("click 20 20", width=frame.width, height=frame.height)
        seen = []

        async def spy(cmd, timing, f, assessment=None, plan=None):
            seen.append((cmd.raw, brain._approved_target))

        brain._dispatch = spy
        pending = PendingClarification(
            None,
            ActionTiming(1, 1, "point", frame.t, 0, 0, 0, 0),
            frame,
            0.2,
            "This one?",
            commands=[(pointer_cmd, True), (planner_cmd, False)],
        )
        await brain._run_pending_lines(pending)
        assert seen == [("click 10 10", True), ("click 20 20", False)]

    asyncio.run(run())


def test_cli_clarify_hook_only_when_interactive_live(monkeypatch, capsys):
    """I8: interactive live runs answer clarify prompts; headless runs never ask."""
    from types import SimpleNamespace

    from freefall import cli
    from freefall.commands import parse_line

    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    assert cli.clarify_for_run(True) is cli.terminal_clarify
    assert cli.clarify_for_run(False) is None
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert cli.clarify_for_run(True) is None

    monkeypatch.setattr("builtins.input", lambda prompt="": "yes")
    cmd = parse_line("click 10 10")
    assert asyncio.run(cli.terminal_clarify(cmd, 0.4, "This one? I'm about 40% sure.")) == "yes"
    err = capsys.readouterr().err
    assert "This one?" in err and "click 10 10" in err

    monkeypatch.setattr("builtins.input", lambda prompt="": (_ for _ in ()).throw(EOFError()))
    assert asyncio.run(cli.terminal_clarify(cmd, 0.4, "This one?")) == "no"


def test_terminal_clarify_flush_failure_refuses_safely(monkeypatch):
    from freefall import cli
    from freefall.commands import parse_line
    from freefall.safety import terminal

    def fail(*_args, **_kwargs):
        raise OSError("flush failed")

    monkeypatch.setattr(terminal, "discard_typeahead", fail)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("read input after a failed flush"))
    cmd = parse_line("click 10 10")
    assert asyncio.run(cli.terminal_clarify(cmd, 0.4, "This one?")) == "no"


def test_resumed_clarification_respects_acting_lock(monkeypatch):
    """Answering yes to a paused clarification must hold the acting lock and
    refuse with agent_acting if another Freefall agent is already acting."""
    from freefall.safety.acting import AgentActing, acting
    from test_elements import client, payload
    from test_server import send, until

    planner = FakeProvider(script=["press #1\n", 'done "ok"\n'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr(
        "freefall.server.session.get_decider",
        lambda *_: FakeDecider({"target": 0.4, "risk": 0, "step_done": 0.9}),
    )
    two = [
        dict(n=1, role="AXButton", title="Choose", id="choice-button-1", x=4, y=10, w=30, h=16),
        dict(n=2, role="AXButton", title="Choose", id="choice-button-2", x=70, y=10, w=30, h=16),
    ]

    async def run():
        async with client(decider="fake") as (ws, s):
            await send(ws, "ax.elements", **payload(*two))
            await asyncio.sleep(0.05)
            await send(ws, "input.text.append", text="click the Choose button")
            await until(ws, "say")
            await until(ws, "computer.commands")
            await asyncio.wait_for(s.job, 3)
            await until(ws, "task.updated", title="click the Choose button", state="done")
            assert s.pending_clarification is not None

            with acting():
                await send(ws, "input.text.append", text="yes")
                err = await until(ws, "error")
                assert err["code"] == "agent_acting"
                await asyncio.wait_for(s.job, 3)
                assert list(s.acted) == []
                assert s.pending_clarification is None

    asyncio.run(run())

    async def run_direct():
        brain, _provider, _backend, _decider, executor = make_brain(["click 100 100\n"], dry_run=False)
        brain.gate.live = True
        with acting():
            with pytest.raises(AgentActing):
                await brain.continue_run()
        assert executor.seen == []

    asyncio.run(run_direct())
