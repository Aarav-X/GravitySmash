"""Regression tests: hold commands must not bypass SafetyGate confirmations or risk checks."""
import asyncio
from types import SimpleNamespace

import pytest

from freefall.act import keys as keys_mod
from freefall.commands import parse_line
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.safety import gate as gate_mod
from freefall.safety.gate import SafetyGate
from freefall.server.dispatch import WireGate
from freefall.server.session import Session


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def mac(monkeypatch):
    """The macOS delete combos; Windows maps delete to forwarddelete."""
    monkeypatch.setattr(gate_mod, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(keys_mod, "sys", SimpleNamespace(platform="darwin"))


@pytest.mark.parametrize(
    "sequence",
    [
        ["hold cmd", "press delete"],
        ["hold rightcmd", "press delete"],
        ["hold cmd", "hold shift", "press delete"],
        ["hold cmd", "hold option", "press delete"],
        ["hold cmd", "hold delete"],
    ],
)
def test_split_delete_combo_via_hold_still_asks(mac, sequence):
    async def go():
        gate = SafetyGate(FakeDecider({"risk": 0}), live=True, mode="off")
        verdicts = [await gate.check(parse_line(line)) for line in sequence]
        return verdicts

    verdicts = run(go())
    assert all(v.action == "allow" for v in verdicts[:-1])
    assert verdicts[-1].action == "deny"
    assert "deletes:" in verdicts[-1].reason and "not confirmed" in verdicts[-1].reason


def test_release_clears_held_delete_state_and_safe_held_combo_stays_allowed():
    async def go():
        gate = SafetyGate(FakeDecider({"risk": 0}), live=True)
        assert (await gate.check(parse_line("hold cmd"))).action == "allow"
        assert (await gate.check(parse_line("press q"))).action == "allow"
        assert (await gate.check(parse_line("release cmd"))).action == "allow"
        assert (await gate.check(parse_line("press delete"))).action == "allow"

    run(go())


def test_split_delete_combo_caught_when_assessments_overlap(mac):
    async def go():
        gate = SafetyGate(FakeDecider({"risk": 0}), live=True)
        first = parse_line("hold cmd")
        second = parse_line("press delete")
        # Brain._turn assesses streamed lines concurrently before finalizing in order.
        v1, v2 = await asyncio.gather(gate.assess(first), gate.assess(second))
        assert (await gate.finalize(first, v1)).action == "allow"
        final = await gate.finalize(second, v2)
        assert final.action == "deny" and "deletes:" in final.reason

    run(go())


@pytest.mark.parametrize(
    "sequence",
    [
        ["hold shift", "press delete"],
        ["hold rightshift", "press delete"],
        ["hold shift", "hold delete"],
    ],
)
def test_windows_split_shift_delete_still_asks(monkeypatch, sequence):
    monkeypatch.setattr(gate_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(keys_mod, "sys", SimpleNamespace(platform="win32"))

    async def go():
        gate = SafetyGate(FakeDecider({"risk": 0}), live=True, mode="off")
        return [await gate.check(parse_line(line)) for line in sequence]

    verdicts = run(go())
    assert verdicts[0].action == "allow"
    assert verdicts[-1].action == "deny"
    assert "deletes:" in verdicts[-1].reason and "not confirmed" in verdicts[-1].reason


def test_hold_non_modifier_runs_risk_check():
    async def go():
        decider = FakeDecider({"risk": 4})
        gate = SafetyGate(decider, live=True)
        for line in ("hold cmd", "hold shift", "hold up"):
            assert (await gate.check(parse_line(line))).action == "allow"
        assert decider.calls == []

        verdict = await gate.check(parse_line("hold return"), None, "Task: send the email to Bob")
        assert decider.calls and verdict.action == "deny" and "not confirmed" in verdict.reason

        offline = SafetyGate(None, live=True)
        offline_verdict = await offline.check(parse_line("hold return"), None, "Task: send the email to Bob")
        assert offline_verdict.action == "deny" and "not confirmed" in offline_verdict.reason

    run(go())


def test_wire_gate_split_delete_handles_confirmations_flag(mac):
    async def go(confirmations: bool):
        session = Session(Config(decider="fake", confirmations=confirmations))
        try:
            session.mode = "background"
            session.cmd_id = "c_test"
            gate = WireGate(session, FakeDecider({"risk": 0}))
            asked = []

            async def confirm(cmd, verdict):
                asked.append((cmd.raw, verdict.reason))
                return False

            gate.confirm = confirm
            assert (await gate.check(parse_line("hold cmd"))).action == "allow"
            verdict = await gate.check(parse_line("press delete"))
            return verdict, asked
        finally:
            session.tasks.close()

    denied, asked = run(go(True))
    assert denied.action == "deny" and asked == [("press delete", "deletes: cmd+delete")]

    allowed, asked_off = run(go(False))
    assert allowed.action == "allow" and asked_off == []
    assert allowed.reason == "deletes: cmd+delete (confirmations off)"
