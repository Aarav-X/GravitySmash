import asyncio
import json

import pytest

from scripts import bench_live_events as events


@pytest.mark.parametrize("scenario", events.SCENARIOS)
@pytest.mark.parametrize("phase", range(4))
def test_replaying_the_same_schedule_is_stable(scenario, phase):
    a = asyncio.run(events.trial(scenario, phase, 4))
    b = asyncio.run(events.trial(scenario, phase, 4))
    assert a == b and a["passed"] and a["fault"] is None
    if scenario == "cancel":
        assert a["changes"] == int(phase >= 2)
    elif scenario == "interrupt":
        assert a["final_replies"] == 1 and a["changes"] == 0
    elif scenario == "frame_burst":
        assert a["frames_sent"] == phase + 2 < a["frames_seen"]
    else:
        assert a["changes"] == 1 and a["repeated"] >= 2 and a["replies"] >= 1
        assert a["dropped_replies"] == int(scenario == "lost_reply")


def test_duplicate_mutation_is_detected(monkeypatch):
    orig = events.Fixture.live_act

    async def faulty(self, lines):
        result = await orig(self, lines)
        self.actions.extend(lines)
        return result

    monkeypatch.setattr(events.Fixture, "live_act", faulty)
    result = asyncio.run(events.trial("lost_reply", 2, 6))
    assert not result["passed"] and result["changes"] == 2


def test_cached_reply_cannot_leak_between_trials():
    async def go():
        stopped = await events.trial("cancel", 0, 1)
        fresh = await events.trial("redelivery", 0, 1)
        return stopped, fresh

    a, b = asyncio.run(go())
    assert a["changes"] == 0 and b["changes"] == 1 and a["passed"] and b["passed"]


def test_cli_can_repeat_one_scenario(capsys):
    assert events.main(["--scenario", "redelivery", "--seed", "8"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["synthetic"] and d["passed"] == d["total"] == 4
    assert not d["failed_by_scenario"]
