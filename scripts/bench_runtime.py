"""Offline A/B probes. Set PYTHONPATH to either checkout's src directory.

No real display, microphone, sockets, account, or wall-clock media pacing.
Python allocation figures exclude native allocations and are not process RSS.
"""

import asyncio
import gc
import json
import platform
import statistics
import sys
import time
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

import freefall
from freefall.capture import encode_jpeg
from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.server.session import Session
from freefall.types import Frame


async def updates(n):
    s = Session(Config(provider="fake", decider="fake"), ws=object())
    sent = []

    async def collect(kind, **data):
        assert kind == "task.updated"
        sent.append(data)

    s.emit = collect
    try:
        for i in range(n):
            s.tasks.done(s.tasks.add(f"task {i}").id)
        await s.publish_tasks()
        assert len(sent) == n
        sent.clear()
        wall, cpu = [], []
        for i in range(112):
            s.tasks.note_for(n, f"note {i}")
            start, tick = time.perf_counter_ns(), time.process_time_ns()
            await s.publish_tasks()
            elapsed = time.process_time_ns() - tick
            if i >= 11:
                wall.append((time.perf_counter_ns() - start) / 1000)
                cpu.append(elapsed / 1000)
            assert len(sent) == 1 and sent[0]["task_id"] == n and sent[0]["notes"][-1] == f"note {i}"
            sent.clear()
        s.tasks.note_for(n, "peak")
        gc.collect()
        tracemalloc.start()
        await s.publish_tasks()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert len(sent) == 1
        return dict(
            p50_us=statistics.median(wall), p95_us=sorted(wall)[95], cpu_us=statistics.median(cpu), peak_bytes=peak
        )
    finally:
        await s.close()


async def trace_memory():
    s = Session(Config(provider="fake"))
    agent = LiveAgent(s, FakeLiveBackend(), None, None)
    gc.collect()
    tracemalloc.start()
    try:
        for i in range(10000):
            await agent._on_event(
                LiveEvent("transcript_in", text=f"test recording {i:05d} sample speech chunk", final=True)
            )
        gc.collect()
        retained = tracemalloc.get_traced_memory()[0]
        assert "09999" in agent.trace[-1]["user"]
        return dict(events=10000, retained_bytes=retained, records=len(agent.trace))
    finally:
        tracemalloc.stop()
        await s.close()


class EndOfFrames(Exception):
    pass


class Replay:
    """Deliver one frame per read; identical JPEG objects mirror Session.media."""

    def __init__(self, frames):
        self.frames = iter(frames)

    async def wait_for(self, predicate, timeout):
        self.current = next(self.frames, None)
        if self.current is None:
            raise EndOfFrames
        assert predicate(self.current)
        return self.current

    def newest(self):
        return self.current


async def frames(change_every):
    size = (1280, 720)
    jpeg = [encode_jpeg(Image.new("RGB", size, color)) for color in ("black", "white")]
    samples = [Frame(jpeg[i // change_every % 2], *size, i / 4, seq=i + 1) for i in range(100)]
    times = []
    for _ in range(6):
        backend = FakeLiveBackend()
        agent = LiveAgent(SimpleNamespace(ring=Replay(samples)), backend, None, None)
        agent.frame_gap = lambda: 0.0
        tick = time.process_time_ns()
        try:
            await agent._frames()
        except EndOfFrames:
            times.append((time.process_time_ns() - tick) / 1e6)
        assert backend.frames_sent == len(samples) // change_every
    return dict(frames=len(samples), sent=backend.frames_sent, cpu_ms=statistics.median(times[1:]))


async def main():
    print(f"Source: {Path(freefall.__file__).resolve()}", file=sys.stderr)
    results = {
        "python": platform.python_version(),
        "updates": {n: await updates(n) for n in (10, 100, 1000, 10000)},
        "trace": await trace_memory(),
        "static": await frames(100),
        "changing": await frames(1),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
