"""The planner and its screen-change watcher must start from the same frame."""

import asyncio
from types import SimpleNamespace

import pytest

from freefall.brain import loop
from freefall.elements import ElementStore, ElementTable
from freefall.types import Frame
from test_brain import DISPLAY, make


@pytest.mark.parametrize(("width", "table_seq"), [(1280, 2), (1500, 2), (1280, 1)])
def test_a_newer_screenshot_is_used_when_its_table_is_ready(width, table_seq):
    brain, provider, _, _ = make('done "seen"\n', frames_per_turn=2)
    store = brain.elements = ElementStore()
    store.put(ElementTable("old", 0, 1280, 831, {}))
    button = dict(role="AXButton", title="Continue", x=width - 50, y=10, w=40, h=20)
    fresh = ElementTable("new", table_seq, width, 831, {1: button})
    wait, stream = store.wait_for, provider.stream
    waits, seen = [], []

    def update():
        brain.ring.push(Frame(b"new", width, 831, 0, display=DISPLAY))
        store.put(fresh)

    async def wait_for(seq, w, h):
        waits.append(seq)
        asyncio.get_running_loop().call_soon(update)
        return await wait(seq, w, h)

    def record(messages, **kwargs):
        seen.extend(f.seq for f in kwargs["images"])
        return stream(messages, **kwargs)

    store.wait_for = wait_for
    provider.stream = record
    result = asyncio.run(brain.run("Describe the button"))
    assert result.status == "done"
    assert waits == [1]
    assert seen == list(range(1, table_seq + 1))
    assert brain.table is fresh
    assert f'button "Continue" @{width - 30},20' in provider.calls[0]["messages"][1].content


@pytest.mark.parametrize("change", ["duplicate", "caret", "dialog", "clock tie"])
def test_replan_uses_the_latest_image_before_a_stale_click(change):
    brain, provider, backend, decider = make(["click 20 50\n", 'done "updated"\n'], replan_check=True)
    brain.clock.now = lambda: 0.0
    decider.answers["needs_replan"] = 0.95
    stream, decide = provider.stream, decider.decide
    shown, checked = [], []

    async def record(questions, **kwargs):
        if questions[0].name == "needs_replan":
            checked.append(kwargs["images"][0].seq)
        return await decide(questions, **kwargs)

    async def reply(messages, **kwargs):
        shown.append(kwargs["images"][-1].seq)
        if len(shown) == 1:
            # The provider starts before the watcher has even run. A clock
            # reading can tie, and a caret or duplicate can hide a large change.
            if change == "clock tie":
                brain.ring.push(Frame(b"moved", 1280, 831, 0))
            elif change == "dialog":
                brain.ring.push(Frame(b"dialog", 1280, 831, 1, meta={"windows": 2, "changed_rect": [0, 0, 1, 1]}))
            else:
                brain.ring.push(Frame(b"moved", 1280, 831, 1))
                caret = change == "caret"
                brain.ring.push(
                    Frame(
                        b"caret" if caret else b"moved",
                        1280,
                        831,
                        2,
                        changed=caret,
                        meta={"changed_rect": [0, 0, 1, 1]},
                    )
                )
            await asyncio.wait_for(brain.interrupted.wait(), timeout=2)
        async for chunk in stream(messages, **kwargs):
            yield chunk

    provider.stream, decider.decide = reply, record
    result = asyncio.run(brain.run("Select the blue square"))
    latest = brain.ring.newest().seq
    assert checked == [latest]
    assert shown == [1, latest]
    assert result.status == "done" and not backend.posted


@pytest.mark.parametrize("restored", [False, True])
def test_replan_skips_expected_restored_and_already_checked_changes(monkeypatch, restored):
    brain, _, _, decider = make("")
    brain.task = "Select the blue square"
    base = brain.ring.newest()
    brain._last_dispatch_t = 1
    if restored:
        brain.ring.push(Frame(b"brief", 1280, 831, 2))
        brain.ring.push(Frame(base.jpeg, 1280, 831, 2.5))
        brain.ring.push(Frame(base.jpeg, 1280, 831, 3, changed=False))
    else:
        # The response is inside the grace period, even though the
        # duplicate after it is outside.
        brain.ring.push(Frame(b"response", 1280, 831, 1.5))
        brain.ring.push(Frame(b"response", 1280, 831, 2.5, changed=False))
        brain.ring.push(Frame(b"caret", 1280, 831, 3, meta={"changed_rect": [0, 0, 1, 1]}))
    polls = iter([None, b"new", b"new", None])

    async def tick(_):
        image = next(polls, False)
        if image is False:
            raise asyncio.CancelledError
        if image:
            brain.ring.push(Frame(image, 1280, 831, 4, changed=image != brain.ring.newest().jpeg))

    monkeypatch.setattr(loop, "asyncio", SimpleNamespace(sleep=tick, wait_for=asyncio.wait_for))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(brain._replan_watch(base))
    assert [c["questions"] for c in decider.calls] == [["needs_replan"]]
    assert not brain.interrupted.is_set()
