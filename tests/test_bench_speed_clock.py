"""Speed benchmark latencies keep their milliseconds on Windows.

Before Python 3.13, time.monotonic on Windows is GetTickCount64, which moves in
15.625 ms steps, while time.perf_counter (QueryPerformanceCounter) resolves
well under a microsecond. Marked with monotonic, every latency the benchmark
reports sits on that 15.6 ms grid, up to a tick away from the event it times.
This runs the benchmark with that pair of clocks on any host.
"""

from __future__ import annotations

import asyncio
import importlib.util
import math
import os
import socket
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from coarse_clock import TICK_S

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bench_speed.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="needs scripts/bench_speed.py")
KEYS = ("endpoint", "feedback", "pointer", "action", "done")


@pytest.fixture
def bench():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("bench_speed_clock", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bench_speed_clock"] = mod  # its dataclasses look themselves up there
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("bench_speed_clock", None)
    sys.path.remove(str(SCRIPT.parent))


class Python312OnWindows:
    """The time module as Python 3.12 on Windows has it: monotonic in timer ticks."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def monotonic() -> float:
        return math.floor(time.perf_counter() / TICK_S) * TICK_S


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_latencies_are_not_rounded_to_the_windows_timer_tick(bench, tmp_path, monkeypatch):
    # Only the benchmark's own name for the module: asyncio and websockets keep the real clock.
    monkeypatch.setattr(bench, "time", Python312OnWindows())
    # The bench drops API keys and sets the fake provider's timings for its
    # process: give it a copy so the rest of the suite sees the old values.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    from freefall.server import dispatch, session

    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set(dispatch.SCRIPTED_VENDORS))
    monkeypatch.setattr(session, "make_stt", session.make_stt)
    args = SimpleNamespace(
        runs=2,
        scenario="search",
        label="clock",
        seed=1,
        port=free_port(),
        endpoint="vad",
        stt_ms=10,
        ttft_ms=50,
        decide_ms=10,
        jitter=0.1,
        exec_ms=5,
        render_ms=20,
        ax_ms=10,
        timeout=20,
        scratch=str(tmp_path),
        planner="fake",
        codex_start_ms=0,
        busy_screen=False,
        busy_ms=250,
    )
    runs = asyncio.run(bench.main_async(args))["search"]
    for r in runs:
        assert r["ok"] and all(r[f"{k}_ms"] is not None for k in KEYS), r
        assert 0 < r["endpoint_ms"] <= r["feedback_ms"] <= r["done_ms"], r
    # Each clock counted from the start of speech, against whole ticks. Read
    # off the tick clock, every one is within rounding (half a millisecond) of
    # a whole tick; timed finely, ten land that close only by rare chance.
    speech_end_ms = bench.last_voiced_s(bench.load_pcm("search")) * 1000
    from_start = [r[f"{k}_ms"] + speech_end_ms for r in runs for k in KEYS]
    tick_ms = TICK_S * 1000
    off_grid = [abs(v - round(v / tick_ms) * tick_ms) for v in from_start]
    assert max(off_grid) > 1.0, list(zip(from_start, off_grid))
