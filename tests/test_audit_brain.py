import asyncio

import httpx
import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.audio import FakeSTT, VoicePipeline
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.clock import SessionClock
from freefall.commands import Command, LineParser, Rejected, parse_all
from freefall.decide.fake import FakeDecider
from freefall.providers import _http
from freefall.providers.base import Message, ProviderError, StreamTiming
from freefall.providers.fake import FakeProvider
from freefall.providers.gemini import GeminiProvider
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry, Frame

DISPLAY = DisplayGeometry(1, 0, 0, 1512, 982, 2.0)
MSGS = [Message("system", "sys"), Message("user", "do it")]


def make(script, decider=None, delay=0.0, provider=None, **cfg):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DISPLAY))
    backend = DryRunBackend()
    ks = KillSwitch()
    provider = provider or FakeProvider(script=script, chunk=5, delay_s=delay)
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    brain = Brain(
        provider=provider,
        decider=decider,
        ring=ring,
        executor=Executor(backend, clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, **cfg}),
        printer=lambda msg: None,
    )
    return brain, provider, backend, decider


def clicks(backend):
    return [e for e in backend.posted if e.kind == "mouse_down"]


def test_done_is_terminal_click_after_done_never_runs():
    brain, provider, backend, _ = make(['click 10 10\ndone "ok"\nclick 20 20\n'])
    result = asyncio.run(brain.run("test"))
    assert result.status == "done"
    assert len(clicks(backend)) == 1  # only the click before `done`
    assert [t.command for t in result.timings if t.command.startswith("click")] == ["click 10 10"]


def test_command_cap_truncates_turn():
    brain, provider, backend, _ = make(
        ["click 1 1\n" * 6 + 'done "ok"\n'], max_turns=1, max_commands_per_turn=3
    )
    result = asyncio.run(brain.run("t"))
    assert len(clicks(backend)) == 3
    assert result.commands == 3
    assert any("Command cap" in f for f in brain.feedback)


class TruncatedProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self):
        self.name = "trunc:test"
        self.timing = StreamTiming()
        self.calls = []

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        self.calls.append({"messages": messages})
        yield "click 10 10\n"
        await asyncio.sleep(0.05)  # let the dispatcher execute the complete line
        yield 'type "hel'  # partial line, never terminated
        raise ProviderError("stream truncated")


def test_truncated_stream_does_not_flush_partial_line():
    brain, provider, backend, _ = make(None, provider=TruncatedProvider())
    result = asyncio.run(brain.run("t"))
    assert result.status == "error"
    assert len(clicks(backend)) == 1
    assert [t.command for t in result.timings] == ["click 10 10"]
    assert not any(e.kind == "key_down" for e in backend.posted)


def test_cancelled_run_still_calls_release_all():
    brain, provider, backend, _ = make(["click 1 1\n" * 50], delay=0.01)
    calls = []
    orig = brain.executor.release_all

    def counting_release():
        calls.append(1)
        return orig()

    brain.executor.release_all = counting_release

    async def go():
        task = asyncio.create_task(brain.run("t"))
        await asyncio.sleep(0.08)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert calls, "release_all must run even when the run task is cancelled"


def test_turn_deadline_times_out_run():
    brain, provider, backend, _ = make(
        ["click 1 1\n" * 50], delay=0.02, max_turns=3, max_seconds=0.15
    )
    result = asyncio.run(brain.run("t"))
    assert result.status == "timeout"
    assert len(clicks(backend)) < 50


def test_unterminated_quote_rejected_on_flush():
    out = parse_all('type "hel')
    assert len(out) == 1 and isinstance(out[0], Rejected)
    assert "unterminated" in out[0].reason
    p = LineParser(width=1280, height=800)
    assert p.feed('type "hel') == []
    flushed = p.flush()
    assert len(flushed) == 1 and isinstance(flushed[0], Rejected)
    # Complete quoted lines still parse.
    ok = parse_all('type "hello"\n')
    assert isinstance(ok[0], Command) and ok[0].args["text"] == "hello"


class FailingDecider:
    name = "boom"

    async def decide(self, questions, *, text="", images=(), state=None):
        raise RuntimeError("decider down")


def test_voice_decider_error_rejects_utterance():
    finals, intents = [], []
    pipe = VoicePipeline(
        FakeSTT("open the browser and search for cats please"),
        FailingDecider(),
        on_intent=intents.append,
        on_final=finals.append,
    )
    pipe._fired = False
    pcm = b"\x00\x00" * 32000  # 2 s at 16 kHz
    asyncio.run(pipe._final(pcm, 16000, 0.0))
    assert finals == [] and intents == []
    assert pipe.events and pipe.events[-1].kind == "ignored"


def test_voice_no_decider_still_accepts():
    finals = []
    pipe = VoicePipeline(FakeSTT("open the browser please now"), None, on_final=finals.append)
    pipe._fired = False
    pcm = b"\x00\x00" * 32000
    asyncio.run(pipe._final(pcm, 16000, 0.0))
    assert finals
    assert pipe.events[-1].kind == "final"


def _mock_sse(monkeypatch, body):
    def handler(request):
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    c = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(_http, "client", lambda base_url="": c)


async def _collect(provider):
    return [chunk async for chunk in provider.stream(MSGS, images=(), max_tokens=50)]


def test_openai_truncated_stream_raises(monkeypatch):
    body = 'data: {"choices": [{"delta": {"content": "wait 1"}}]}\n\n'  # no [DONE], no finish_reason
    _mock_sse(monkeypatch, body)
    p = OpenAICompatibleProvider("m", "k", "https://example.invalid")
    with pytest.raises(ProviderError):
        asyncio.run(_collect(p))


def test_gemini_truncated_stream_raises(monkeypatch):
    body = 'data: {"candidates": [{"content": {"parts": [{"text": "wait 1\\n"}]}}]}\n\n'
    _mock_sse(monkeypatch, body)
    p = GeminiProvider("gemini-2.5-flash", "k", "https://example.invalid")
    with pytest.raises(ProviderError):
        asyncio.run(_collect(p))


def test_malformed_sse_json_raises(monkeypatch):
    body = "data: {not json}\n\ndata: [DONE]\n\n"
    _mock_sse(monkeypatch, body)
    p = OpenAICompatibleProvider("m", "k", "https://example.invalid")
    with pytest.raises(ProviderError):
        asyncio.run(_collect(p))
