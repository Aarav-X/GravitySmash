"""Every line a caller sent gets a result back, even when the batch stops.

`freefall_act` hands its lines to `SessionBrain.raw`, which ends the batch at the
first denied or interrupted line. The lines after it never ran, but they used to
disappear from the answer: the caller got a shorter list, with no line numbers,
and could not tell which of its lines ran or that the rest were skipped. The
reason lived only in the run's timings.

Offline: the real ws harness, a dry-run session and a stubbed dispatch that
records the deny verdict for the middle line. No model, no screen, no input.
"""

import asyncio

from brain_host import as_brain_host
from test_server import client, send


def test_the_lines_after_a_denied_one_are_reported_as_skipped(monkeypatch):
    async def run():
        as_brain_host(monkeypatch, "macos")
        async with client(platform="macos") as (ws, s):
            await send(ws, "client.state", frontmost_app="Finder")
            brain = s.brain()
            dispatched = []

            async def dispatch(cmd, timing, frame):
                dispatched.append(cmd.as_written)
                denied = cmd.as_written == "press cmd+delete"
                timing.extra.update(verdict="deny" if denied else "allow")
                brain.timings.append(timing)
                brain.confirmed.append(
                    f"{cmd.as_written} (denied: deleting asks first)" if denied else f"{cmd.as_written} (ok)"
                )

            monkeypatch.setattr(brain, "_dispatch", dispatch)
            result = await brain.raw(["click 10 10", "press cmd+delete", "click 30 30"])
            # The denied line ends the batch: the third line was never dispatched.
            assert dispatched == ["click 10 10", "press cmd+delete"]
            assert result == [
                "click 10 10 (ok)",
                "press cmd+delete (denied: deleting asks first)",
                "click 30 30 (skipped: an earlier line was refused)",
            ]

    asyncio.run(run())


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
