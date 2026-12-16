"""Laya command gate (`--decider laya`): only the speech check goes to the
local laya-serve; every other question is the offline check's, so the safety
gate is the same as with `--decider local`. Every request goes to a
MockTransport: no real server, no network."""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from unittest.mock import patch

import httpx
import pytest

from freefall.audio.voice import VoicePipeline
from freefall.cli import _key_vendor
from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide import get_decider
from freefall.decide.base import MalformedDecision, Question, addressed_to_agent, risk, step_done
from freefall.decide.laya import MODEL, TRAINED_QUESTION, LayaDecider
from freefall.decide.local import LocalDecider
from freefall.safety import egress
from freefall.safety.gate import SafetyGate
from brain_host import as_brain_host


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")


def reply(p):
    return httpx.Response(200, json={"answers": {"addressed_to_agent": {"type": "noul", "noul": p}}})


@contextmanager
def server(answer, seen=None):
    """A laya-serve that only exists in this process."""

    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return answer(request) if callable(answer) else answer

    c = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    with patch("freefall.decide.laya.client", return_value=c):
        yield


def decide(questions, text="open safari", decider=None):
    return asyncio.run((decider or LayaDecider()).decide(questions, text=text))


def test_the_speech_check_goes_to_the_server_with_the_trained_question():
    seen: list[httpx.Request] = []
    with server(reply(0.97), seen):
        [a] = decide([addressed_to_agent()], text="open safari and search for flights")
    assert a.name == "addressed_to_agent" and a.kind == "predicate"
    assert a.probability == pytest.approx(0.97)
    assert a.backend == f"laya:{MODEL}"
    [req] = seen
    assert req.url == "http://127.0.0.1:8000/v1/systemone"
    assert "authorization" not in req.headers
    body = json.loads(req.content)
    assert body["model"] == MODEL
    assert body["state"] == "open safari and search for flights"
    # Freefall's own wording is replaced: the checkpoint was tuned on this one.
    assert body["questions"] == {"addressed_to_agent": {"type": "noul", "instructions": TRAINED_QUESTION}}


def test_other_questions_are_the_offline_checks_and_keep_their_order():
    seen: list[httpx.Request] = []
    qs = [risk(5), addressed_to_agent(), step_done()]
    text = "send the report to Bob"
    with server(reply(0.2), seen):
        got = decide(qs, text=text)
    want = asyncio.run(LocalDecider().decide([risk(5), step_done()], text=text))
    assert [a.name for a in got] == ["risk", "addressed_to_agent", "step_done"]
    assert got[0].score == want[0].score and got[2].probability == want[1].probability
    assert got[1].probability == pytest.approx(0.2)
    [req] = seen  # one request, for the speech check only
    assert list(json.loads(req.content)["questions"]) == ["addressed_to_agent"]


def test_without_the_speech_check_nothing_is_sent():
    seen: list[httpx.Request] = []
    with server(reply(0.9), seen):
        got = decide([risk(5)], text="delete the file")
    assert seen == [] and got[0].score == 4.0


def test_the_safety_gate_is_the_same_as_with_local():
    def verdict(decider):
        return asyncio.run(
            SafetyGate(decider, platform="macos").check(parse_line("click 500 300"), None, "Task: pay the bill")
        )

    with server(reply(0.9)):
        laya = verdict(LayaDecider())
    local = verdict(LocalDecider())
    assert (laya.action, laya.risk) == (local.action, local.risk)


MALFORMED = {
    "HTTP 500": httpx.Response(500, text="internal error at http://127.0.0.1:8000"),
    "HTTP 422": httpx.Response(422, json={"detail": "unknown model"}),
    "not JSON": httpx.Response(200, text="<html>gateway</html>"),
    "no answers": httpx.Response(200, json={}),
    "missing noul": httpx.Response(200, json={"answers": {"addressed_to_agent": {"type": "noul"}}}),
    "out of range": reply(1.7),
    "wrong question": httpx.Response(200, json={"answers": {"other": {"type": "noul", "noul": 0.5}}}),
}


@pytest.mark.parametrize("name", sorted(MALFORMED))
def test_a_bad_reply_fails_closed_without_echoing_it(name):
    with server(MALFORMED[name]):
        with pytest.raises(MalformedDecision) as exc:
            decide([addressed_to_agent()])
    message = str(exc.value)
    assert "127.0.0.1" not in message and "gateway" not in message and "unknown model" not in message


def test_a_server_that_is_down_is_an_error_not_a_yes():
    def down(request):
        raise httpx.ConnectError("connection refused")

    with server(down):
        with pytest.raises(httpx.ConnectError):
            decide([addressed_to_agent()])


def test_the_voice_pipeline_skips_speech_when_the_server_is_down():
    def down(request):
        raise httpx.ConnectError("connection refused")

    pipe = VoicePipeline(stt=None, decider=LayaDecider())
    with server(down):
        p, _ = asyncio.run(pipe._addressed("open safari"))
    assert p is None


def test_empty_text_is_not_sent():
    seen: list[httpx.Request] = []
    with server(reply(0.9), seen):
        with pytest.raises(ValueError):
            decide([addressed_to_agent()], text="   ")
    assert seen == []


def test_registry_config_and_no_key():
    d = get_decider("laya", Config())
    assert isinstance(d, LayaDecider) and d.base_url == "http://127.0.0.1:8000/v1" and d.model == MODEL
    named = get_decider("laya:my-gate", Config())
    assert named.model == "my-gate" and named.name == "laya:my-gate"
    assert _key_vendor("laya") is None


def test_base_url_from_the_environment(monkeypatch):
    monkeypatch.setenv("FREEFALL_LAYA_BASE_URL", "http://127.0.0.1:9123/v1")
    assert get_decider("laya", Config()).base_url == "http://127.0.0.1:9123/v1"


def test_egress_local_only_on_loopback():
    cfg = Config(provider="fake:demo", decider="local")
    assert egress.check("decider", "laya", cfg) == "laya"
    cfg.base_urls["laya"] = "https://gate.example.com/v1"
    with pytest.raises(ValueError, match="not allowed"):
        egress.check("decider", "laya", cfg)


def test_a_choice_question_named_like_the_gate_is_not_sent():
    seen: list[httpx.Request] = []
    q = Question("addressed_to_agent", "choice", "Which?", ["a", "b"])
    with server(reply(0.9), seen):
        [a] = decide([q])
    assert seen == [] and a.choice in ("a", "b")
