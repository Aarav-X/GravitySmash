import asyncio

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig, SentenceSplitter, split_sentences
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.decide.fake import FakeDecider
from freefall.providers.base import StreamTiming
from freefall.providers.fake import FakeProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)


def test_sentence_splitter_emits_complete_sentences_and_flushes_tail():
    s = SentenceSplitter()
    assert s.feed("Hello world. How are") == ["Hello world."]
    assert s.feed(" you? Fine") == ["How are you?"]
    assert s.flush() == ["Fine"]
    assert s.flush() == []


def test_sentence_splitter_avoids_abbreviations_decimals_and_urls():
    text = "Dr. Smith paid 3.5 dollars at example.com. It works, e.g. in tests! Really?"
    assert split_sentences(text) == [
        "Dr. Smith paid 3.5 dollars at example.com.",
        "It works, e.g. in tests!",
        "Really?",
    ]


def test_sentence_splitter_streams_decimal_across_chunks():
    s = SentenceSplitter()
    assert s.feed("The price is 3.") == []
    assert s.feed("5 dollars. ") == ["The price is 3.5 dollars."]
    assert s.feed("Done.") == []
    assert s.flush() == ["Done."]


def test_streaming_say_emits_first_sentence_before_line_finishes():
    gate = asyncio.Event()
    first_seen = asyncio.Event()

    class GatedProvider(FakeProvider):
        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            self.timing = StreamTiming()
            self.calls.append({"messages": messages, "images": len(images)})
            yield 'say "First sentence. '
            await gate.wait()
            yield 'Second sentence."\n'
            self.timing.mark_done()

    async def run():
        clock = SessionClock()
        ring = FrameRing()
        ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
        ks = KillSwitch()
        decider = FakeDecider({"risk": 0, "step_done": 0.9})
        seen = []

        async def on_say(text):
            seen.append(text)
            if text == "First sentence.":
                first_seen.set()

        brain = Brain(
            provider=GatedProvider(),
            decider=decider,
            ring=ring,
            executor=Executor(DryRunBackend(), clock, ks),
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=1),
            printer=lambda _: None,
            on_say=on_say,
        )

        async def release():
            await asyncio.wait_for(first_seen.wait(), 2)
            gate.set()

        release_task = asyncio.create_task(release())
        result = await asyncio.wait_for(brain.run("test"), 5)
        await release_task
        assert seen == ["First sentence.", "Second sentence."]
        assert brain.said == ["First sentence. Second sentence."]
        assert result.status == "asked"
        assert result.summary == "First sentence. Second sentence."

    asyncio.run(run())


def test_streaming_say_ignores_lines_after_done_even_in_same_chunk():
    class AfterDoneProvider(FakeProvider):
        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            self.timing = StreamTiming()
            self.calls.append({"messages": messages, "images": len(images)})
            yield 'done "finished"\nsay "Should not speak."\n'
            self.timing.mark_done()

    async def run():
        clock = SessionClock()
        ring = FrameRing()
        ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
        ks = KillSwitch()
        decider = FakeDecider({"risk": 0, "step_done": 0.9})
        seen = []
        brain = Brain(
            provider=AfterDoneProvider(),
            decider=decider,
            ring=ring,
            executor=Executor(DryRunBackend(), clock, ks),
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=1),
            printer=lambda _: None,
            on_say=lambda text: seen.append(text),
        )
        result = await asyncio.wait_for(brain.run("test"), 5)
        assert result.status == "done"
        assert seen == []

    asyncio.run(run())


def test_brain_without_on_say_does_not_mark_commands_streamed():
    class SingleSayProvider(FakeProvider):
        async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
            self.timing = StreamTiming()
            self.calls.append({"messages": messages, "images": len(images)})
            yield 'say "One. Two."\n'
            self.timing.mark_done()

    class CapturingExecutor(Executor):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.seen_cmds = []

        async def execute(self, cmd, frame, **kwargs):
            self.seen_cmds.append(cmd)
            return await super().execute(cmd, frame, **kwargs)

    async def run():
        clock = SessionClock()
        ring = FrameRing()
        ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
        ks = KillSwitch()
        decider = FakeDecider({"risk": 0, "step_done": 0.9})
        ex = CapturingExecutor(DryRunBackend(), clock, ks)
        brain = Brain(
            provider=SingleSayProvider(),
            decider=decider,
            ring=ring,
            executor=ex,
            gate=SafetyGate(decider),
            clock=clock,
            killswitch=ks,
            config=BrainConfig(max_turns=1),
            printer=lambda _: None,
            on_say=None,
        )
        await asyncio.wait_for(brain.run("test"), 5)
        say_cmds = [c for c in ex.seen_cmds if c.verb == "say"]
        assert len(say_cmds) == 1
        assert not getattr(say_cmds[0], "_say_streamed", False)

    asyncio.run(run())
