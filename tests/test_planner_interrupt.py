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
        brain, provider, backend, _ = make(scripts, decider=Delayed({"risk": risk, "step_done": 0.99}),
                                           dry_run=False, app_response_timeout_s=0.01)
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
    brain, _, backend, _ = make('type "sample"\n', decider=FakeDecider({"risk": 4}),
                                 dry_run=False, max_turns=1, app_response_timeout_s=0.01)

    async def confirm(cmd, verdict):
        # The terminal monitor observes the user's own confirmation keystrokes.
        brain.interrupt("user key_down")
        return True

    brain.gate.live = True
    brain.gate.confirm = confirm
    asyncio.run(brain.run("fill the field"))
    assert [e.text for e in backend.posted] == ["sample"]


def test_interrupted_assessment_finishes_the_client_check_without_acting():
    from freefall.config import Config
    from freefall.server.session import Session

    async def run():
        session = Session(Config(provider="fake", decider="fake"))
        session.ring.push(Frame(b"test", 80, 60, 0))
        events = []

        async def emit(kind, **fields):
            events.append((kind, fields))

        session.emit = emit
        brain = session.brain()
        assess = brain.gate.assess

        async def interrupted(*args):
            verdict = await assess(*args)
            brain.interrupt("needs_replan")
            return verdict

        brain.gate.assess = interrupted
        await brain.raw(["click 1 1", "press tab"])
        assert brain.executor.backend.posted == []
        started, = [data for kind, data in events if kind == "computer.safety.started"]
        finished, = [data for kind, data in events if kind == "computer.safety.finished"]
        assert finished["cmd_id"] == started["cmd_id"] and finished["outcome"] == "block"

    asyncio.run(run())
