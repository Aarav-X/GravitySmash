"""Errors that are not ProviderError never show a key either.

A pasted key with a stray space or newline makes the HTTP stack refuse the
header before any request is sent, and its LocalProtocolError quotes the
header value, i.e. the key itself. That error used to reach the terminal and
runs/ untouched. Every key here is synthetic and built at runtime.
"""

import asyncio
import json

import httpx
import pytest

from freefall.act.executor import Executor
from freefall.act.quartz import DryRunBackend
from freefall.brain import Brain, BrainConfig
from freefall.capture.ring import FrameRing
from freefall.cli import _ping
from freefall.clock import SessionClock
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.providers import _http
from freefall.providers.base import StreamTiming
from freefall.decide.base import Question
from freefall.redact import MARK, redact
from freefall.safety.gate import SafetyGate
from freefall.safety.killswitch import KillSwitch
from freefall.telemetry import Telemetry
from freefall.types import DisplayGeometry, Frame

KEY = "AQ." + "Zq7" * 16  # no known token shape: only caught as a configured value
PASTED = " " + KEY + "\r\n"  # what a careless paste leaves in the env var


def illegal_header(value: str) -> httpx.LocalProtocolError:
    # The message h11 raises for a header value with surrounding whitespace.
    return httpx.LocalProtocolError(f"Illegal header value {value.encode()!r}")


@pytest.fixture
def pasted_key(monkeypatch):
    for name in ("GOOGLE_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", PASTED)


class RaisingProvider:
    supports_images = True
    supports_audio_in = False
    name = "raising:test"
    model = "test"

    def __init__(self, exc: Exception):
        self.exc = exc
        self.timing = StreamTiming()

    async def stream(self, messages, *, images=(), tools=(), max_tokens=800):
        self.timing = StreamTiming()
        raise self.exc
        yield  # an async generator, like every provider


def test_escaped_value_with_whitespace_is_scrubbed(pasted_key):
    text = str(illegal_header(PASTED))
    assert KEY in text  # the raw message really carries the key
    assert KEY not in redact(text) and MARK in redact(text)


def test_run_log_never_stores_a_key(pasted_key, tmp_path):
    tel = Telemetry(tmp_path, SessionClock())
    tel.event("provider_error", error=f"echoed {KEY}", nested={"why": [KEY]})
    tel.close()
    body = tel.path.read_text(encoding="utf-8")
    assert KEY not in body and MARK in body
    rec = json.loads(body)  # still one valid JSON record
    assert rec["type"] == "provider_error" and rec["error"] == f"echoed {MARK}"


def make_brain(tmp_path, *, provider=None, decider=None):
    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 720, clock.now(), display=DisplayGeometry(1, 0, 0, 1920, 1080, 1.0)))
    ks = KillSwitch()
    decider = decider or FakeDecider({"risk": 0, "step_done": 0.9})
    shown: list[str] = []
    tel = Telemetry(tmp_path, clock)
    brain = Brain(
        provider=provider or RaisingProvider(illegal_header(PASTED)),
        decider=decider,
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(decider),
        clock=clock,
        telemetry=tel,
        killswitch=ks,
        config=BrainConfig(max_turns=1),
        printer=shown.append,
    )
    return brain, tel, shown


class RaisingDecider(FakeDecider):
    async def decide(self, questions, *, text="", images=(), state=None):
        raise illegal_header(PASTED)


def test_decision_error_is_scrubbed_on_screen_and_in_the_log(pasted_key, tmp_path):
    brain, tel, shown = make_brain(tmp_path, decider=RaisingDecider({}))
    q = Question("addressed_to_agent", "predicate", "Is this for the agent?")
    assert asyncio.run(brain._decide([q], text="open notepad")) is None
    tel.close()
    log = tel.path.read_text(encoding="utf-8")
    for where in ("\n".join(shown), log):
        assert KEY not in where and KEY[:12] not in where
    assert any("decide addressed_to_agent failed" in m and MARK in m for m in shown)
    assert '"decision_error"' in log


def test_planner_error_is_scrubbed_on_screen_in_the_log_and_in_the_result(pasted_key, tmp_path):
    brain, tel, shown = make_brain(tmp_path)
    result = asyncio.run(brain.run("open notepad"))
    tel.close()
    log = tel.path.read_text(encoding="utf-8")
    assert result.status == "error"
    for where in ("\n".join(shown), log, result.error or ""):
        assert KEY not in where and KEY[:12] not in where
    assert any("provider error: LocalProtocolError: Illegal header value" in m and MARK in m for m in shown)
    assert '"provider_error"' in log


def test_doctor_ping_does_not_print_the_key(pasted_key, monkeypatch):
    def refuse(request):
        raise illegal_header(PASTED)

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(_http, "client", lambda base_url="": client)
    ok, line = asyncio.run(_ping("gemini:gemini-3.5-flash-lite", Config()))
    assert not ok and line.startswith("FAIL") and KEY not in line and KEY[:12] not in line
