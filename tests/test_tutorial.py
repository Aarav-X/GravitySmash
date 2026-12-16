"""Guide walkthroughs over the actual session protocol, without a desktop or model."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.decide import Answer
from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider
from freefall.server import session, tutorial
from freefall.server.session import HEADER, Session
from test_protocol_spec import FakeWS, client_says, errors, jpeg

STEPS = [
    dict(say="Open Data", x=250, y=500, effect="Data menu opened", hint="Try the top bar."),
    dict(say="Choose Filter", x=500, y=0, effect="Filter dialog visible", hint="Look below Sort."),
    dict(say="Apply", x=1000, y=1000, effect="Dialog closed", hint="Look in the corner."),
]


def frame(s, color):
    s.media(HEADER.pack(1, 0, s.ring.seq + 1) + jpeg(color=color))


async def control(s, action, key="lesson"):
    args = {"request": "Help with filters"} if action == "start" else {}
    await client_says(s, "tutorial.control", [], id=key, action=action, **args)


async def state(s, expected):
    async with asyncio.timeout(2):
        while True:
            event = await s.ws.queue.get()
            assert not errors(event)
            assert event["type"] not in {"computer.commands", "task.updated", "confirm.request"}
            if event["type"] == "tutorial.state":
                assert event["data"]["state"] == expected
                return event["data"]


async def setup(monkeypatch, *, script=None, mode="guide", caps=("draw", "tutorial"), **opts):
    model = FakeProvider(script=json.dumps(STEPS) if script is None else script)
    decision = FakeDecider()
    monkeypatch.setattr(tutorial, "get_provider", lambda *a: model)
    monkeypatch.setattr(tutorial, "get_decider", lambda *a: decision)
    s = Session(Config(provider="fake:scripted", decider="fake"), FakeWS())
    await s.create(dict(modes=[mode], mode=mode, capabilities=list(caps), **opts))
    frame(s, "white")
    return s, model, decision


def test_changed_frames_verify_one_step_and_hint_without_commands(monkeypatch):
    async def run():
        s, model, decision = await setup(monkeypatch)
        try:
            await control(s, "start")
            await state(s, "planning")
            first = await state(s, "step")
            assert (first["number"], first["total"], first["x"], first["y"]) == (1, 3, 32, 48)
            assert first["text"] == "Open Data" and "Filter" not in json.dumps(first)
            assert len(model.calls) == 1 and model.calls[0]["images"] == 1
            frame(s, "white")
            await asyncio.sleep(0)
            assert not decision.calls
            decision.answers["step_done"] = 0
            frame(s, "red")
            assert (await state(s, "hint"))["text"] == "Try the top bar."
            decision.answers["step_done"] = 1
            frame(s, "blue")
            assert (await state(s, "step"))["number"] == 2
            frame(s, "green")
            last = await state(s, "step")
            assert (last["number"], last["x"], last["y"]) == (3, 127, 95)
            assert [call["text"] for call in decision.calls] == [STEPS[i]["effect"] for i in (0, 0, 1)]
            assert all(call["images"] == 1 for call in decision.calls)
            await control(s, "next")
            await state(s, "completed")
            await s.job
            frame(s, "yellow")
            assert not s.turn_busy() and s.tutorial is None and len(decision.calls) == 3
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("closable,oversized", [(False, False), (True, False), (True, True)])
def test_plan_accepts_an_async_iterator_and_closes_it_when_supported(monkeypatch, closable, oversized):
    class Stream:
        def __aiter__(self):
            raw = "x" * 16385 if oversized else json.dumps(STEPS)
            self.parts = iter([raw[:10], raw[10:]])
            return self

        async def __anext__(self):
            part = next(self.parts, None)
            if part is None:
                raise StopAsyncIteration
            return part

    async def run():
        s, model, _ = await setup(monkeypatch)
        stream = Stream()
        if closable:
            stream.aclose = AsyncMock()
        monkeypatch.setattr(model, "stream", lambda *a, **kw: stream)
        try:
            await control(s, "start")
            await state(s, "planning")
            if oversized:
                await state(s, "error")
            else:
                assert (await state(s, "step"))["text"] == STEPS[0]["say"]
            if closable:
                stream.aclose.assert_awaited_once()
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("bad", [None, True, float("nan")])
def test_invalid_verdict_is_neither_progress_nor_a_miss(monkeypatch, bad):
    async def run():
        s, _, decision = await setup(monkeypatch)
        decision.decide = AsyncMock(return_value=[Answer("step_done", "predicate", probability=bad)])
        try:
            step = tutorial.Step(**STEPS[0])
            assert await tutorial.Tutorial.check(decision, step, s.ring.newest()) is None
        finally:
            await s.close()

    asyncio.run(run())


def test_voice_and_button_navigation_and_stop(monkeypatch):
    async def run():
        s, _, _ = await setup(monkeypatch)
        monkeypatch.setattr(session, "heard_speech", lambda *args: True)

        async def speak(text):
            s.cfg.stt = "fake:" + text
            s.media(HEADER.pack(2, 0, 0) + b"\0\0")
            await client_says(s, "input.audio.end", [])
            await s.transcription

        try:
            await control(s, "start")
            await state(s, "planning")
            await state(s, "step")
            await control(s, "next", "old")
            await control(s, "back")
            await speak("Next.")
            assert (await state(s, "step"))["number"] == 2
            await speak("Back!")
            assert (await state(s, "step"))["number"] == 1
            await control(s, "next")
            assert (await state(s, "step"))["number"] == 2
            await control(s, "back")
            assert (await state(s, "step"))["number"] == 1
            await speak("type a message")
            await state(s, "hint")
            await speak("stop")
            await state(s, "stopped")
            assert not s.turn_busy() and s.tutorial is None
            assert not any(e["type"] in {"computer.commands", "task.updated"} for e in s.ws.text)
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("stop", ["escape", "button", "disconnect", "next"])
def test_navigation_cancels_in_flight_check(monkeypatch, stop):
    async def run():
        s, _, decision = await setup(monkeypatch)
        began = asyncio.Event()
        cancelled = asyncio.Event()

        async def blocked(*args, **kwargs):
            began.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        decision.decide = blocked
        try:
            await control(s, "start")
            await state(s, "planning")
            await state(s, "step")
            frame(s, "red")
            await asyncio.wait_for(began.wait(), 2)
            with pytest.raises(ValueError, match="busy"):
                await s.start("click")
            if stop == "escape":
                await client_says(s, "computer.input.nack", [], scope="escape", cmd_ids=[], released=[])
            elif stop == "disconnect":
                await s.close()
            elif stop == "next":
                await control(s, "next")
                assert (await state(s, "step"))["number"] == 2
                await control(s, "stop")
            else:
                await control(s, "stop")
            assert cancelled.is_set() and s.tutorial is None and not s.turn_busy()
            if stop != "disconnect":
                await state(s, "stopped")
        finally:
            if stop != "disconnect":
                await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("mode,caps", [("drive", ["tutorial", "draw"]), ("guide", ["draw"]), ("dry-run", [])])
def test_server_requires_guide_and_visible_client(monkeypatch, mode, caps):
    async def run():
        s, model, _ = await setup(monkeypatch, mode=mode, caps=caps, drive_consent=True)
        with pytest.raises(ValueError):
            await control(s, "start")
        assert not model.calls and s.tutorial is None
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "bad", ["click 4 2", "[]", json.dumps([dict(STEPS[0], action="click")]), json.dumps([dict(STEPS[0], x=True)])]
)
def test_invalid_or_acting_plan_is_never_run(monkeypatch, bad):
    async def run():
        s, _, _ = await setup(monkeypatch, script=bad)
        await control(s, "start")
        await state(s, "planning")
        await state(s, "error")
        await s.job
        assert s.tutorial is None
        await s.close()

    asyncio.run(run())


def test_guard_refusal_stops_verification_before_another_model_call(monkeypatch):
    class Guard:
        tripped = "lost private window"

        def __call__(self, image):
            return False

    async def run():
        s, _, decision = await setup(monkeypatch, capture="app", target_app="Fixture")
        await control(s, "start")
        await state(s, "planning")
        await state(s, "step")
        s.frame_guard = Guard()
        frame(s, "red")
        await state(s, "stopped")
        assert s.ring.seq == 1 and not decision.calls and s.tutorial is None
        await s.close()

    asyncio.run(run())


def test_late_voice_cannot_skip_a_step_or_start_a_task(monkeypatch):
    async def run():
        s, _, _ = await setup(monkeypatch)
        monkeypatch.setattr(session, "heard_speech", lambda *args: True)
        s.cfg.stt = "fake:next"
        await control(s, "start")
        await state(s, "planning")
        await state(s, "step")
        for expected in (2, 3, None):
            s.media(HEADER.pack(2, 0, 0) + b"\0\0")
            await control(s, "next")
            event = await state(s, "step" if expected else "completed")
            assert event.get("number") == expected
            await client_says(s, "input.audio.end", [])
            await s.transcription
            assert s.current is None
            assert not s.tutorial or s.tutorial.number == expected
        assert not s.turn_busy() and s.ws.queue.empty()
        await s.close()

    asyncio.run(run())


def test_busy_and_unbound_private_sessions_refuse_planning(monkeypatch):
    async def run():
        s, model, _ = await setup(monkeypatch, capture="app")
        await control(s, "start")
        await state(s, "error")
        s.target_app = "Fixture"
        s.acting = True
        await control(s, "start")
        await state(s, "error")
        assert not model.calls and s.job is None
        await s.close()

    asyncio.run(run())


def test_cancel_during_generation_and_ignore_old_control(monkeypatch):
    async def run():
        s, model, _ = await setup(monkeypatch)
        model.first_token_s = 60
        await control(s, "start")
        await state(s, "planning")
        await control(s, "stop", "other")
        assert s.turn_busy()
        await control(s, "stop")
        await state(s, "stopped")
        assert not s.turn_busy()
        await s.close()

    asyncio.run(run())


def test_check_superseded_by_newer_screen_cannot_advance(monkeypatch):
    async def run():
        s, _, fake = await setup(monkeypatch)
        started = asyncio.Event()
        release = asyncio.Event()
        decide = fake.decide
        seen = []

        async def delayed(*args, **kwargs):
            seen.append(kwargs["images"][0].seq)
            started.set()
            await release.wait()
            fake.answers["step_done"] = int(len(seen) == 1)
            return await decide(*args, **kwargs)

        fake.decide = delayed
        try:
            await control(s, "start")
            await state(s, "planning")
            await state(s, "step")
            frame(s, "red")
            await asyncio.wait_for(started.wait(), 2)
            frame(s, "green")
            frame(s, "blue")
            release.set()
            hint = await state(s, "hint")
            assert hint["text"] == STEPS[0]["hint"] and s.tutorial.number == 1
            assert seen == [2, 4]
        finally:
            await s.close()

    asyncio.run(run())


def test_returning_to_same_step_drops_old_speech(monkeypatch):
    async def run():
        s, _, _ = await setup(monkeypatch)
        monkeypatch.setattr(session, "heard_speech", lambda *args: True)
        s.cfg.stt = "fake:next"
        try:
            await control(s, "start")
            await state(s, "planning")
            await state(s, "step")
            s.media(HEADER.pack(2, 0, 0) + b"\0\0")
            await control(s, "next")
            await state(s, "step")
            await control(s, "back")
            await state(s, "step")
            await client_says(s, "input.audio.end", [])
            await s.transcription
            await asyncio.sleep(0)
            assert s.tutorial.number == 1 and s.ws.queue.empty()
        finally:
            await s.close()

    asyncio.run(run())
