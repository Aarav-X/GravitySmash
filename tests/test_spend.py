import asyncio
from datetime import date
from unittest.mock import AsyncMock

from freefall.config import Config
from freefall.server.session import Session
from freefall.spend import DailySpend
from freefall.types import Frame


def test_reservation_restart_rollover_and_unknown(tmp_path):
    day = date(2026, 12, 31)
    meter = DailySpend(tmp_path, lambda: day)
    other = DailySpend(tmp_path, lambda: day)
    ticket = meter.reserve(0.6, 1)
    assert ticket and not other.reserve(0.5, 1)
    assert meter.finish(ticket, 0.4)[1] == 0.4
    assert not other.reserve(None, 1)
    second = other.reserve(0.6, 1)
    assert second
    day = date(2027, 1, 1)
    assert meter.finish(second, 0.5) == ("2026-12-31", 0.9)
    assert meter.finish(meter.reserve(0.1, 1), None)[1] is None
    assert not other.reserve(0.01, 1)
    assert other.finish(other.reserve(None, 1, approved=True), 0.05)[1] is None
    day = date(2027, 1, 2)
    assert meter.reserve(0.99, 1)


def test_budget_denial_never_starts_provider(tmp_path):
    async def run():
        s = Session(Config(data_dir=str(tmp_path), daily_budget_usd=0.01, decider="local"))
        s.emit = AsyncMock()
        s.request = AsyncMock(return_value=False)
        b = s.brain("fake:demo", planning=True)
        b.provider.name = "openai:unpriced"
        s.ring.push(Frame(b"jpeg", 100, 100, s.clock.now()))
        s.held.add("shift")
        try:
            result = await b.run("offline")
            assert not b.provider.calls
            assert not s.held
            assert result.status == "stopped"
            assert s.request.await_args.args[1] == "confirm.request"
        finally:
            await s.close()

    asyncio.run(run())


def test_approval_is_one_turn_only(tmp_path):
    async def run():
        s = Session(Config(data_dir=str(tmp_path), daily_budget_usd=0.000001, decider="local"))
        s.emit = AsyncMock()
        s.request = AsyncMock(side_effect=[True, None])
        b = s.brain("fake:demo", planning=True)
        b.provider.name = "openai:gpt-6-luna"
        b.provider.scripts = ['note "first"\n', 'done "last"\n']
        s.current = s.tasks.add("offline", activate=True).id
        s.ring.push(Frame(b"jpeg", 100, 100, s.clock.now()))
        try:
            result = await b.run("offline")
            assert result.status == "stopped", result.error
            assert s.request.await_count == 2
            assert len(b.provider.calls) == 1
            record = s.describe(s.tasks.get(s.current))
            assert record["daily_usd"] is None
            assert record["planner_usd"] is None
            assert record["spend_day"] == date.today().isoformat()
        finally:
            await s.close()

    asyncio.run(run())


def test_concurrent_turns_cannot_both_spend_the_last_allowance(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    def reserve(_):
        return DailySpend(tmp_path).reserve(0.51, 1)

    with ThreadPoolExecutor(max_workers=4) as pool:
        tickets = list(pool.map(reserve, range(4)))
    assert sum(bool(t) for t in tickets) == 1


def test_free_turn_preserves_the_daily_total(tmp_path):
    meter = DailySpend(tmp_path)
    meter.finish(meter.reserve(0.5, 0), 0.25)
    assert meter.current()[1] == 0.25
