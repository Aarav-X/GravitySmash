"""Every line a caller sent gets a result back, even when the batch stops.

`freefall_act`, Live `act` and `insert` all hand their lines to
`SessionBrain.raw`, which ends the batch at the first line that is refused,
fails or is interrupted. The lines after it never ran, but they used to
disappear from the answer: the caller got a shorter list, with no line numbers,
so it could not tell which of its lines ran or that the rest were skipped, and
the reason lived only in the run's timings. Now each of them is named with the
reason the batch stopped.

Offline: the real ws harness, a dry-run session and a stubbed dispatch that
produces each kind of stop. No model, no screen, no input.
"""

import asyncio

import pytest
from brain_host import as_brain_host
from test_server import client, send

LINES = ["click 10 10", "press cmd+delete", "click 30 30"]


def brain_of(monkeypatch, stop):
    """A session's brain whose dispatch stops the batch at the second line in
    the way `stop` names: a denied verdict, a client error, or an interrupt."""

    async def build():
        as_brain_host(monkeypatch, "macos")
        async with client(platform="macos") as (ws, s):
            await send(ws, "client.state", frontmost_app="Finder")
            brain = s.brain()
            dispatched = []

            async def dispatch(cmd, timing, frame):
                dispatched.append(cmd.as_written)
                if cmd.as_written == "click 10 10":
                    timing.extra.update(verdict="allow")
                    brain.confirmed.append("click 10 10 (ok)")
                elif stop == "deny":
                    timing.extra.update(verdict="deny")
                    brain.confirmed.append("press cmd+delete (denied: deleting asks first)")
                    brain.interrupt("command rejected")
                elif stop == "error":
                    timing.extra.update(verdict="allow", error="no acknowledgement")
                    brain.confirmed.append("press cmd+delete (error: no acknowledgement)")
                    brain.interrupt("command rejected")
                else:  # the user stops the run while the second line is gated
                    timing.extra.update(verdict="allow")
                    brain.confirmed.append("press cmd+delete (skipped: interrupted)")
                    brain.interrupt("user input")
                brain.timings.append(timing)

            monkeypatch.setattr(brain, "_dispatch", dispatch)
            result = await brain.raw(LINES)
            return dispatched, result

    return asyncio.run(build())


def test_a_denied_line_names_the_lines_it_stopped(monkeypatch):
    dispatched, result = brain_of(monkeypatch, "deny")
    assert dispatched == ["click 10 10", "press cmd+delete"]  # the third line never ran
    assert result == [
        "click 10 10 (ok)",
        "press cmd+delete (denied: deleting asks first)",
        "click 30 30 (skipped: an earlier line was refused)",
    ]


def test_a_line_the_client_refused_names_the_lines_it_stopped(monkeypatch):
    dispatched, result = brain_of(monkeypatch, "error")
    assert dispatched == ["click 10 10", "press cmd+delete"]
    assert result == [
        "click 10 10 (ok)",
        "press cmd+delete (error: no acknowledgement)",
        "click 30 30 (skipped: an earlier line failed)",
    ]


def test_an_interrupted_batch_names_the_lines_it_stopped(monkeypatch):
    dispatched, result = brain_of(monkeypatch, "interrupt")
    assert dispatched == ["click 10 10", "press cmd+delete"]
    assert result == [
        "click 10 10 (ok)",
        "press cmd+delete (skipped: interrupted)",
        "click 30 30 (skipped: interrupted)",
    ]


def test_a_batch_that_runs_to_the_end_keeps_one_result_per_line(monkeypatch):
    async def run():
        as_brain_host(monkeypatch, "macos")
        async with client(platform="macos") as (ws, s):
            await send(ws, "client.state", frontmost_app="Finder")
            brain = s.brain()

            async def dispatch(cmd, timing, frame):
                timing.extra.update(verdict="allow")
                brain.timings.append(timing)
                brain.confirmed.append(f"{cmd.as_written} (ok)")

            monkeypatch.setattr(brain, "_dispatch", dispatch)
            lines = ["click 10 10", "click 20 20"]
            assert await brain.raw(lines) == ["click 10 10 (ok)", "click 20 20 (ok)"]

    asyncio.run(run())


def test_a_batch_with_a_line_that_cannot_be_read_is_refused_by_line(monkeypatch):
    """Nothing runs when one line is unreadable, and the refusal names which
    line and why, instead of failing the whole batch with no detail."""

    async def run():
        as_brain_host(monkeypatch, "macos")
        async with client(platform="macos") as (ws, s):
            await send(ws, "client.state", frontmost_app="Finder")
            brain = s.brain()
            dispatched = []

            async def dispatch(cmd, timing, frame):
                dispatched.append(cmd.as_written)

            monkeypatch.setattr(brain, "_dispatch", dispatch)
            with pytest.raises(ValueError) as refused:
                await brain.raw(["click 10 10", "click 200 200 200", "click 30 30"])
            assert "line 2 of 3" in str(refused.value)
            assert "could not be read" in str(refused.value)
            assert dispatched == []  # a batch is refused whole: no line ran

    asyncio.run(run())


def test_a_line_break_inside_a_line_is_refused_by_line(monkeypatch):
    async def run():
        as_brain_host(monkeypatch, "macos")
        async with client(platform="macos") as (ws, s):
            await send(ws, "client.state", frontmost_app="Finder")
            brain = s.brain()

            async def dispatch(cmd, timing, frame):
                raise AssertionError("nothing may run")

            monkeypatch.setattr(brain, "_dispatch", dispatch)
            with pytest.raises(ValueError) as refused:
                await brain.raw(["click 10 10", 'type "two\nlines"'])
            assert "line 2 of 2" in str(refused.value) and "line break" in str(refused.value)

    asyncio.run(run())
