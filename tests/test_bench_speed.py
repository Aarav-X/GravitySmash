"""scripts/bench_speed.py (make bench-speed): the end-of-speech timing trace
runs offline and reports what it measured. Exported with the public tree."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "bench_speed.py"
pytestmark = pytest.mark.skipif(not SCRIPT.exists(), reason="needs scripts/bench_speed.py")


@pytest.fixture(scope="module")
def bench():
    sys.path.insert(0, str(SCRIPT.parent))
    spec = importlib.util.spec_from_file_location("bench_speed", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bench_speed"] = mod  # its dataclasses look themselves up there
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop("bench_speed", None)
    sys.path.remove(str(SCRIPT.parent))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def args(tmp_path, **kw):
    base = dict(
        runs=1,
        scenario="all",
        label="t",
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
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_every_scenario_has_its_fixture_and_speech_ends_inside_it(bench):
    for name in bench.SCENARIOS:
        pcm = bench.load_pcm(name)
        end = bench.last_voiced_s(pcm)
        assert 0.3 < end <= len(pcm) / 2 / bench.RATE, name


def test_silence_has_no_speech_end(bench):
    assert bench.last_voiced_s(b"\0\0" * bench.RATE) == 0.0


def test_each_trial_counts_only_its_own_finished_log(bench, tmp_path, monkeypatch):
    from freefall.server import Session, dispatch, session

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set(dispatch.SCRIPTED_VENDORS))
    monkeypatch.setattr(session, "make_stt", session.make_stt)
    monkeypatch.setattr(bench, "load_pcm", lambda name: b"\0\x20" * 2880)
    close = Session.close

    async def finish(self):
        # Scroll needs no planner. Give this session one last event and put
        # a different session's log in the same directory during the trial.
        log = self.telemetry
        log.path.with_name(f"other-{self.id}.jsonl").write_text('{"type":"turn_done"}\n' * 3, encoding="utf-8")
        await asyncio.sleep(0.3)  # finish after the old 200 ms grace period
        log.event("turn_done")
        await close(self)

    monkeypatch.setattr(Session, "close", finish)
    a = args(tmp_path, runs=2, scenario="scroll", endpoint="release:40")
    runs = asyncio.run(bench.main_async(a))["scroll"]
    assert [(r["run"], r["ok"], r["planner_turns"]) for r in runs] == [(1, True, 1), (2, True, 1)]
    assert all("session" not in r for r in runs)


def test_missing_session_and_broken_session_log_are_distinct(bench, tmp_path):
    from freefall.telemetry import RunRecordError

    assert bench.planner_turns(tmp_path, None) == 0  # no session.created
    with pytest.raises(ValueError, match="session id"):
        bench.planner_turns(tmp_path, "../other")
    session = "s_" + "a" * 32
    with pytest.raises(FileNotFoundError):
        bench.planner_turns(tmp_path, session)
    (tmp_path / f"{session}.jsonl").write_bytes(b'{"type":"turn_done"}\n{')
    with pytest.raises(RunRecordError, match="line 2"):
        bench.planner_turns(tmp_path, session)


def test_replay_covers_every_fixture_a_fan_and_a_cough(bench, tmp_path):
    results = bench.replay(args(tmp_path, runs=2))
    assert {"pause", "trailing", "scroll+fan", "scroll+cough", *bench.SCENARIOS} <= set(results)
    for name, runs in results.items():
        assert len(runs) == 2
        for r in runs:
            assert r["no_end"] == (r["endpoint_ms"] is None), name
            if not r["no_end"] and not r["cut_off"]:
                assert r["endpoint_ms"] > 0, name
    table = bench.replay_table(results).splitlines()
    assert table[0].startswith("| audio |") and len(table) == 2 + len(results)


def test_table_reports_p50_p95_and_success(bench):
    runs = [
        dict(
            endpoint_ms=500, feedback_ms=800, pointer_ms=None, action_ms=None, answer_ms=2000, planner_turns=1, ok=True
        ),
        dict(
            endpoint_ms=520, feedback_ms=820, pointer_ms=None, action_ms=None, answer_ms=None, planner_turns=1, ok=False
        ),
    ]
    out = bench.table({"answer": runs})
    row = out.splitlines()[-1]
    assert row == "| answer | 510 / 519 | 810 / 819 | - | - | 2000 / 2000 | 1.0 | 1/2 |"


def test_trace_runs_offline_through_the_real_wire(bench, tmp_path, monkeypatch):
    """One run per scenario, fast stand-in latencies: every clock is measured
    from the end of speech and in order; the instant scroll needs no planner."""
    # The bench drops API keys and sets the fake provider's timings for its
    # process: give it a copy so the rest of the suite sees the old values.
    monkeypatch.setattr(os, "environ", os.environ.copy())
    from freefall.server import dispatch, session

    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set(dispatch.SCRIPTED_VENDORS))
    monkeypatch.setattr(session, "make_stt", session.make_stt)
    # On Windows Python 3.12, a ready callback can wake a 10 ms timer on the
    # same 15.625 ms clock tick. Allow two ticks even after the 10% jitter.
    a = args(tmp_path, scenario="all", stt_ms=40)
    results = {}
    for name in ("search", "answer", "scroll", "click"):
        a.scenario = name
        a.port = free_port()
        results.update(asyncio.run(bench.main_async(a)))
    search, answer, scroll = results["search"][0], results["answer"][0], results["scroll"][0]
    for r in (search, answer, scroll):
        assert r["ok"], r
        assert 0 < r["endpoint_ms"] < r["feedback_ms"] <= r["done_ms"], r
    assert search["feedback_ms"] < search["action_ms"] and search["planner_turns"] >= 1
    assert answer["action_ms"] is None and answer["feedback_ms"] <= answer["answer_ms"]
    assert scroll["planner_turns"] == 0 and scroll["action_ms"] is not None
    click = results["click"][0]
    assert click["ok"] and click["pointer_ms"] is not None and click["pointer_ms"] <= click["action_ms"], click


@pytest.mark.skipif(sys.platform == "win32", reason="no Codex is trusted on Windows yet")
def test_codex_stub_planner_runs_a_task_with_its_start_up_delay(bench, tmp_path, monkeypatch):
    """--planner codex-stub: the chatgpt: provider on tests/codex_stub.py, a
    fresh app-server per run that takes --codex-start-ms to answer."""
    monkeypatch.setattr(os, "environ", os.environ.copy())
    from freefall.server import dispatch, session

    monkeypatch.setattr(dispatch, "SCRIPTED_VENDORS", set(dispatch.SCRIPTED_VENDORS))
    monkeypatch.setattr(session, "make_stt", session.make_stt)
    a = args(tmp_path, scenario="search", planner="codex-stub", codex_start_ms=400)
    (run,) = asyncio.run(bench.main_async(a))["search"]
    assert run["ok"] and run["planner_turns"] == 1, run
    assert run["action_ms"] > run["endpoint_ms"]
