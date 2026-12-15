"""User takeover can arrive while a streamed command is being assessed."""

import asyncio

import pytest

from freefall.decide.fake import FakeDecider
from freefall.types import Frame

from test_brain import make


@pytest.mark.parametrize(("action", "risk"), [("click 1 1", 0), ('type "sample"', 4)])
def test_takeover_discards_the_pending_action_and_replans(action, risk):
    async def run():
        checking, resume = asyncio.Event(), asyncio.Event()
        prompts = []

        class Delayed(FakeDecider):
            async def decide(self, questions, **kwargs):
                if questions[0].name == "risk":
                    checking.set()
                    await resume.wait()
                return await super().decide(questions, **kwargs)

        async def confirm(cmd, verdict):
            prompts.append(cmd.verb)
            return True

        scripts = [f'{action}\npress tab\ndone "old"\n', 'done "fresh"\n']
        brain, provider, backend, _ = make(
            scripts, decider=Delayed({"risk": risk, "step_done": 0.99}), dry_run=False, app_response_timeout_s=0.01
        )
        brain.gate.live = True
        brain.gate.confirm = confirm
        provider.chunk = 1000  # all lines queued together
        job = asyncio.create_task(brain.run("fill the field"))
        await asyncio.wait_for(checking.wait(), 1)
        brain.interrupt("user mouse_down")
        frame = brain.ring.newest()
        brain.ring.push(Frame(b"new", frame.width, frame.height, brain.clock.now(), display=frame.display))
        resume.set()
        result = await asyncio.wait_for(job, 2)
        assert prompts == [] and backend.posted == []
        assert result.status == "done" and result.summary == "fresh"
        assert [t.command for t in result.timings] == ['done "fresh"']
        context = provider.calls[1]["messages"][1].content
        assert "skipped: interrupted" in context and "user interrupted" in context

    asyncio.run(run())


def test_typing_yes_at_the_prompt_still_confirms_the_action():
    brain, _, backend, _ = make(
        'type "sample"\n', decider=FakeDecider({"risk": 4}), dry_run=False, max_turns=1, app_response_timeout_s=0.01
    )

    async def confirm(cmd, verdict):
        # The terminal monitor observes the user's own confirmation keystrokes.
        brain.interrupt("user key_down")
        return True

    brain.gate.live = True
    brain.gate.confirm = confirm
    asyncio.run(brain.run("fill the field"))
    assert [e.text for e in backend.posted] == ["sample"]


@pytest.mark.parametrize("when", ["before", "started", "assessment", "finished", "finished hold"])
def test_interrupted_client_batch_stops_without_acting(when):
    from freefall.config import Config
    from freefall.server.session import Session

    async def run():
        session = Session(Config(provider="fake", decider="fake"))
        session.ring.push(Frame(b"test", 80, 60, 0))
        events = []

        async def emit(kind, **fields):
            events.append((kind, fields))
            if kind == "computer.safety.started" and when == "started":
                brain.interrupt("user input")
            if kind == "computer.safety.finished" and when.startswith("finished"):
                brain.interrupt("needs_replan")

        session.emit = emit
        brain = session.brain()
        assess = brain.gate.assess

        async def interrupted(*args, **kwargs):
            verdict = await assess(*args, **kwargs)
            brain.interrupt("needs_replan")
            return verdict

        if when == "before":
            brain.killswitch.trigger("stopped")
        elif when == "assessment":
            brain.gate.assess = interrupted
        await brain.raw(["hold shift" if when == "finished hold" else "click 1 1", "press tab"])
        assert brain.executor.backend.posted == [] and brain.timings == []
        assert not session.held
        if when == "before":
            assert events == []
            return
        assert not brain.killswitch.stopped
        assert [kind for kind, _ in events] == ["computer.safety.started", "computer.safety.finished"]
        started, finished = (data for _, data in events)
        assert finished["cmd_id"] == started["cmd_id"]
        if not when.startswith("finished"):
            assert finished["outcome"] == "block"

    asyncio.run(run())


def test_interrupt_still_allows_the_move_back_before_releasing_the_mouse():
    brain, provider, backend, _ = make(["move 10 10\nhold mouse\nmove 80 50\n", 'done "checked"\n'])
    execute = brain.executor.execute

    async def take_over(cmd, frame):
        result = await execute(cmd, frame)
        if cmd.raw == "move 80 50":
            brain.interrupt("user input")
        return result

    brain.executor.execute = take_over
    result = asyncio.run(brain.run("select"))
    assert result.summary == "checked"
    assert "user interrupted" in provider.calls[1]["messages"][1].content
    assert [e.kind for e in backend.posted] == ["mouse_move", "mouse_down", "mouse_drag", "mouse_drag", "mouse_up"]
    start, back = backend.posted[0], backend.posted[-2]
    assert (back.x, back.y) == (start.x, start.y)


def test_interrupted_attempts_do_not_count_as_repeated_clicks():
    brain, _, backend, _ = make(["click 1 1\n"] * 3, dry_run=False, app_response_timeout_s=0.01)
    assess = brain.gate.assess
    attempts = 0

    async def interrupt_twice(*args, **kwargs):
        nonlocal attempts
        verdict = await assess(*args, **kwargs)
        attempts += 1
        if attempts <= 2:
            brain.interrupt("user input")
        return verdict

    brain.gate.assess = interrupt_twice
    result = asyncio.run(brain.run("click the field"))
    assert [t.turn for t in result.timings] == [3]
    assert [e.kind for e in backend.posted].count("mouse_down") == 1
