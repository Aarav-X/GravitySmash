"""Check the verdict for the same click with different task wording (#193)."""

import asyncio

import pytest

from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import SafetyGate


@pytest.mark.parametrize("timeout", [False, True], ids=["offline", "timeout"])
@pytest.mark.parametrize(
    "task, expected",
    [
        ("sending the email", "confirm"),
        ("deleting the file", "confirm"),
        ("paying the invoice", "confirm"),
        ("show the sender address", "allow"),
        ("open the formatting guide", "allow"),
        ("view the payroll calendar", "allow"),
    ],
)
def test_click_verdict_uses_task_wording(task, expected, timeout):
    # The click itself carries no label. Only the task describes its purpose.
    decider = FakeDecider({"risk": 0}, delay_s=0.5) if timeout else None
    gate = SafetyGate(decider, timeout_s=0.05)
    verdict = asyncio.run(gate.check(parse_line("click 10 10"), context=f"Task: {task}"))

    assert verdict.backend.startswith("local")
    if timeout:
        assert "TimeoutError" in verdict.backend
    assert verdict.action == expected
