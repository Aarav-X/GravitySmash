"""Tests for SafetyGate fallback when a decider returns empty or unscored answers."""

from __future__ import annotations

import asyncio

from freefall.commands import parse_line
from freefall.decide.base import Answer
from freefall.safety.gate import SafetyGate, normalized_score


class _StubDecider:
    name = "stub"

    def __init__(self, result):
        self._result = result

    async def decide(self, questions, *, text="", images=(), state=None):
        return self._result


def test_empty_decider_answers_falls_back_to_local():
    gate = SafetyGate(_StubDecider([]))
    v = asyncio.run(gate.check(parse_line('type "send the payment now"')))
    assert v.action == "confirm"
    assert v.backend.startswith("local")


def test_missing_score_falls_back_to_local():
    gate = SafetyGate(_StubDecider([Answer(name="risk", kind="score", score=None)]))
    v = asyncio.run(gate.check(parse_line("click 500 300"), None, "Task: send the email to Bob"))
    assert v.action == "confirm"
    assert v.backend.startswith("local")


def test_non_finite_score_is_rejected_and_falls_back_to_local():
    assert normalized_score(Answer(name="risk", kind="score", score=float("nan")), 5) is None
    assert normalized_score(Answer(name="risk", kind="score", score=float("inf")), 5) is None
    gate = SafetyGate(_StubDecider([Answer(name="risk", kind="score", score=float("nan"))]))
    v = asyncio.run(gate.check(parse_line("click 500 300"), None, "Task: open the weather app"))
    assert v.action == "allow"
    assert v.backend.startswith("local")
