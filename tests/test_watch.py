"""App-session watch protocol with deterministic screen changes, clocks and decisions."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from brain_host import as_brain_host
from freefall.config import Config
from freefall.decide import Answer
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server import session, watch
from freefall.server.session import HEADER, Session
from test_protocol_spec import FakeWS, client_says, confirmed_combo, drive, errors, jpeg

QUESTION = "Is the export done?"


def frame(s, color):
    s.media(HEADER.pack(1, 0, s.ring.seq + 1) + jpeg(color=color))


async def setup(monkeypatch, *, decider="fake", mode="dry-run", caps=("watch",), **opts):
    fake = FakeDecider()
    monkeypatch.setattr(watch, "get_decider", lambda *a: fake)
    s = Session(Config(provider="fake:scripted", decider=decider), FakeWS())
    await s.create(dict(modes=[mode], mode=mode, capabilities=list(caps), **opts))
    frame(s, "white")
    return s, fake


async def start(s, key="one", **kw):
    await client_says(s, "watch.control", [], action="start", id=key, question=QUESTION, **kw)


async def event(s, expected):
    async with asyncio.timeout(2):
        while True:
            e = await s.ws.queue.get()
            assert not errors(e)
            assert e["type"] not in {"computer.commands", "confirm.request", "task.updated"}
            if e["type"] == "watch.state":
                assert e["data"]["state"] == expected
                return e["data"]


def test_only_future_changes_no_no_yes_one_notification_and_no_task(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        try:
            s.start = AsyncMock()
            await start(s)
            assert (await event(s, "active"))["id"] == "one"
            frame(s, "white")
            await asyncio.sleep(0)
            assert not fake.calls
            for color, value in zip(("red", "green", "blue"), (0, 0, 1), strict=True):
                fake.answers["watch"] = value
                frame(s, color)
                await asyncio.sleep(0)
                frame(s, color)
                await asyncio.sleep(0)
            await event(s, "matched")
            frame(s, "yellow")
            await asyncio.sleep(0)
            assert fake.calls == [{"questions": ["watch"], "text": QUESTION, "images": 1}] * 3
            assert not s.turn_busy() and s.watch is None and s.ws.queue.empty()
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_push_to_talk_explains_the_active_watch_and_stop_still_cancels(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        monkeypatch.setattr(session, "heard_speech", lambda *args: True)

        async def speak(words):
            s.cfg.stt = "fake:" + words
            s.media(HEADER.pack(2, 0, 0) + b"\0\0")
            await client_says(s, "input.audio.end", [])
            await s.transcription

        try:
            await start(s)
            await event(s, "active")
            await speak("scroll down")
            response = s.ws.queue.get_nowait()
            assert not errors(response)
            assert response["type"] == "error"
            assert response["data"]["code"] == "audio_busy"
            assert response["data"]["message"] == "Cancel the watch to start another task."
            assert len(response["data"]["message"]) <= 40  # the Mac companion's error bubble
            assert s.watch and s.watch.key == "one" and not s.current
            await speak("stop")
            await event(s, "cancelled")
            assert not s.turn_busy() and s.watch is None and not fake.calls
            assert not any(e["type"] in {"computer.commands", "task.updated"} for e in s.ws.text)
        finally:
            await s.close()

    asyncio.run(run())


def test_guard_stop_reaches_an_idle_watcher(monkeypatch):
    class Tripped:
        tripped = "private frame refused"

        def __call__(self, payload):
            return False

    async def run():
        s, fake = await setup(monkeypatch, target_app="FixtureApp")
        try:
            await start(s)
            await event(s, "active")
            s.frame_guard = Tripped()
            frame(s, "red")
            await s.guard_refresh
            updates = [e["data"]["state"] for e in s.ws.text if e["type"] == "watch.state"]
            assert updates == ["active", "cancelled"]
            assert s.watch is None and not fake.calls
        finally:
            await s.close()

    asyncio.run(run())


def test_withheld_private_frame_invalidates_pending_and_inflight_checks(monkeypatch):
    class Held:
        tripped = False
        unknown = (128, 96)

        def __call__(self, payload):
            return False

    async def run():
        s, fake = await setup(monkeypatch, target_app="FixtureApp")
        try:
            s.refresh_guard = AsyncMock()
            s.start = AsyncMock()
            gate = asyncio.Event()
            decide = fake.decide
            fake.answers["watch"] = 1

            async def slow(*a, **kw):
                await gate.wait()
                return await decide(*a, **kw)

            monkeypatch.setattr(fake, "decide", slow)
            await start(s, follow_up="Open the export")
            await event(s, "active")
            frame(s, "blue")
            await asyncio.sleep(0)
            frame(s, "red")
            s.frame_guard = Held()
            frame(s, "yellow")
            await s.guard_refresh
            gate.set()
            await asyncio.sleep(0)
            assert len(fake.calls) == 1 and s.turn_busy() and s.ws.queue.empty()
            s.start.assert_not_awaited()
            s.frame_guard = None
            frame(s, "green")
            await event(s, "matched")
            s.start.assert_awaited_once_with("Open the export", user=True)
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("stop", ["cancel", "escape", "guard", "disconnect"])
def test_stop_beats_even_a_late_positive_verdict(monkeypatch, stop):
    async def run():
        s, fake = await setup(monkeypatch)
        entered = asyncio.Event()
        decide = fake.decide
        fake.answers["watch"] = 1

        async def late(*a, **kw):
            entered.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return await decide(*a, **kw)

        monkeypatch.setattr(fake, "decide", late)
        try:
            s.start = AsyncMock()
            await start(s, follow_up="Open the export")
            await event(s, "active")
            frame(s, "blue")
            await asyncio.wait_for(entered.wait(), 1)
            if stop == "cancel":
                await client_says(s, "watch.control", [], action="cancel", id="old")
                assert s.turn_busy()
                await client_says(s, "watch.control", [], action="cancel", id="one")
            elif stop == "escape":
                await client_says(s, "computer.input.nack", [], scope="escape", cmd_ids=[], released=[])
            elif stop == "guard":

                class Tripped:
                    tripped = "private frame refused"

                    def __call__(self, payload):
                        return False

                s.frame_guard = Tripped()
                frame(s, "red")
                await s.guard_refresh
                assert s.ring.seq == 2
            else:
                await s.close()
            if stop != "disconnect":
                await event(s, "cancelled")
            assert not any(e["data"].get("state") == "matched" for e in s.ws.text)
            assert not s.turn_busy() and s.watch is None
            s.start.assert_not_awaited()
        finally:
            if stop != "disconnect":
                await s.close()

    asyncio.run(run())


def test_default_expiry_rejects_a_late_match(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        now = 17
        monkeypatch.setattr(s.clock, "now", lambda: now)
        try:
            s.start = AsyncMock()
            await start(s, follow_up="Open the export")
            await event(s, "active")
            assert s.watch.expires == now + 1800
            now += 1800
            frame(s, "blue")
            await event(s, "expired")
            assert not fake.calls and not s.turn_busy()
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


def test_expiry_during_decision_does_not_need_a_new_frame(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        try:
            fake.delay_s = 300
            fake.answers["watch"] = 1
            s.start = AsyncMock()
            await start(s, ttl_s=1, follow_up="Open the export")
            await event(s, "active")
            frame(s, "red")
            await event(s, "expired")
            assert len(fake.calls) == 1 and not s.turn_busy()
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("bad", [None, True, float("nan"), 1.1, -0.1, "broken"])
def test_bad_answer_stops_without_a_match_or_leaking_the_question(monkeypatch, bad):
    async def run():
        s, fake = await setup(monkeypatch)
        try:
            # Pass the raw result through without FakeDecider's float conversion.
            fake.decide = AsyncMock(return_value=[Answer("watch", "predicate", probability=bad)])
            s.start = AsyncMock()
            await start(s, follow_up="Open the export")
            await event(s, "active")
            frame(s, "red")
            await event(s, "error")
            assert not s.turn_busy() and QUESTION not in json.dumps(s.ws.text)
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("options", [{"capture": "app"}, {"mode": "guide"}])
def test_no_target_or_busy_session_cannot_arm(monkeypatch, options):
    async def run():
        s, fake = await setup(monkeypatch, **options)
        try:
            s.acting = s.mode == "guide"
            await start(s)
            await event(s, "error")
            frame(s, "red")
            assert s.watch is None and not fake.calls
        finally:
            await s.close()

    asyncio.run(run())


def test_mutual_exclusion_and_explicit_controls(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        try:
            body = dict(action="start", id="one", question=QUESTION)
            for bad in (
                dict(ttl_s=True),
                dict(ttl_s=0),
                dict(ttl_s=3601),
                dict(follow_up=" "),
                dict(id=None),
                dict(question=None),
                dict(question=""),
                dict(action="cancel"),
                dict(task="wrong field"),
            ):
                with pytest.raises(ValueError):
                    await s.receive(json.dumps({"type": "watch.control", "data": body | bad}))
            await start(s)
            await event(s, "active")
            original = s.watch
            await start(s, follow_up="Bogus replacement")
            assert s.watch is original and original.follow_up is None
            await start(s, key="two")
            assert (await event(s, "error"))["id"] == "two"
            with pytest.raises(ValueError, match="busy"):
                await s.start("another task")
            await client_says(s, "live.start", [], provider="fake")
            assert s.ws.text[-1]["data"]["on"] is False and s.live is None
            assert not fake.calls
        finally:
            await s.close()

    asyncio.run(run())


def test_capability_and_cost_only_for_opted_in_visual_backends(monkeypatch):
    async def run():
        for decider, caps, hourly in (
            ("local", ["watch"], None),
            ("fake", [], None),
            ("fake", ["watch"], 0),
            ("openai:gpt-6-luna", ["watch"], 0.0684),
        ):
            s, _ = await setup(monkeypatch, decider=decider, caps=caps)
            try:
                ev = s.ws.text[0]
                assert not errors(ev)
                if hourly is None:
                    assert "watch_checks_per_minute" not in ev["data"] and "watch_usd_per_hour" not in ev["data"]
                    with pytest.raises(ValueError):
                        await start(s)
                else:
                    assert ev["data"]["watch_checks_per_minute"] == 6
                    assert ev["data"]["watch_usd_per_hour"] == pytest.approx(hourly)
            finally:
                await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("platform", ["macos", "windows"])
def test_follow_up_is_a_user_task_and_a_denied_confirmation_posts_nothing(monkeypatch, platform):
    as_brain_host(monkeypatch, platform)

    async def run():
        s, fake = await setup(
            monkeypatch, mode="background", platform=platform, target_app="FixtureApp", app_notes=False
        )
        try:
            fake.answers["watch"] = 1
            planner = FakeProvider(script=[confirmed_combo(s) + "\n", 'done "OK"\n'])
            monkeypatch.setattr(session, "get_provider", lambda *a: planner)
            s.request_pointer = {"x": 10, "y": 10}
            await start(s, follow_up="Move the export to trash")
            await event(s, "active")
            assert not planner.calls
            frame(s, "red")
            await event(s, "matched")
            assert s.request_pointer is None
            assert fake.calls[0]["text"] == QUESTION
            assert s.current in s.user_tasks and s.tasks.get(s.current).title == "Move the export to trash"
            await drive(s, s.ws, [], lambda e: e["type"] == "confirm.request")
            await asyncio.wait_for(s.job, 3)
            assert all(not errors(e) for e in s.ws.text)
            assert not any(e["type"] == "computer.commands" for e in s.ws.text)
            assert len([e for e in s.ws.text if e["type"] == "confirm.request"]) == 1
        finally:
            await s.close()

    asyncio.run(run())


def test_rate_limit_survives_restart_and_retains_only_the_newest_frame(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        now = 0
        monkeypatch.setattr(s.clock, "now", lambda: now)
        spy = AsyncMock(wraps=fake.decide)
        monkeypatch.setattr(fake, "decide", spy)
        try:
            await start(s)
            await event(s, "active")
            for i in range(watch.CHECKS_PER_MINUTE):
                frame(s, (i * 30, 0, 0))
                await asyncio.sleep(0)
            assert len(fake.calls) == watch.CHECKS_PER_MINUTE
            await client_says(s, "watch.control", [], action="cancel", id="one")
            await event(s, "cancelled")
            await start(s, key="two")
            await event(s, "active")
            now = 59.99
            for i in range(40):
                frame(s, (0, 0, i * 6))
                await asyncio.sleep(0)
            assert len(fake.calls) == watch.CHECKS_PER_MINUTE
            latest = s.ring.newest()
            fake.answers["watch"] = 1
            now = 60
            s.watch.wake.set()  # advance the rate timer without another frame
            await event(s, "matched")
            assert len(fake.calls) == watch.CHECKS_PER_MINUTE + 1
            assert spy.await_args.kwargs["images"] == [latest]
        finally:
            await s.close()

    asyncio.run(run())


def test_newer_frame_supersedes_a_positive_answer_in_flight(monkeypatch):
    async def run():
        s, fake = await setup(monkeypatch)
        gate = asyncio.Event()
        seen = []
        decide = fake.decide

        async def slow(questions, **kw):
            seen.append(kw["images"][0].seq)
            fake.answers["watch"] = int(len(seen) == 1)
            await gate.wait()
            return await decide(questions, **kw)

        monkeypatch.setattr(fake, "decide", slow)
        try:
            s.start = AsyncMock()
            await start(s, follow_up="Open the export")
            await event(s, "active")
            frame(s, "blue")
            await asyncio.sleep(0)
            frame(s, "red")
            frame(s, "green")
            gate.set()
            await asyncio.sleep(0)
            assert seen == [2, 4] and s.ws.queue.empty() and s.turn_busy()
            s.start.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())
