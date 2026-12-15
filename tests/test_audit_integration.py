"""Integration tests: HTTP retry, token budgets, live supervision/restart,
tool_act limits, ref staleness, telemetry perms."""
import asyncio
import json
import os
import stat
import time

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import ProviderError


def _mock_client(responses):
    calls = {"n": 0}

    def handler(request):
        r = responses[min(calls["n"], len(responses) - 1)]
        calls["n"] += 1
        if isinstance(r, Exception):
            raise r
        return r

    _http._clients[""] = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return calls


def _data(*objs):
    body = "".join(f"data: {json.dumps(o)}\n\n" for o in objs) + "data: [DONE]\n\n"
    return httpx.Response(200, content=body.encode())


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    monkeypatch.setattr(_http, "_backoff_delay", lambda attempt, ra=None: 0)
    yield
    _http._clients.pop("", None)


async def _collect(gen):
    return [x async for x in gen]


def test_sse_retries_503_then_succeeds():
    calls = _mock_client([httpx.Response(503, content=b"busy"), _data({"a": 1})])
    out = asyncio.run(_collect(_http.sse_json("http://x.test/v1", headers={}, payload={})))
    assert out == [{"a": 1}] and calls["n"] == 2


def test_sse_no_retry_after_yield_on_missing_terminal():
    calls = _mock_client([httpx.Response(200, content=b'data: {"a": 1}\n\n')])
    with pytest.raises(_http.IncompleteStream):
        asyncio.run(_collect(_http.sse_json("http://x.test/v1", headers={}, payload={}, require_terminal=True)))
    assert calls["n"] == 1


def test_sse_empty_stream_retries_then_incomplete():
    calls = _mock_client([httpx.Response(200, content=b"")])
    with pytest.raises(_http.IncompleteStream):
        asyncio.run(_collect(_http.sse_json("http://x.test/v1", headers={}, payload={}, require_terminal=True)))
    assert calls["n"] == _http.MAX_ATTEMPTS


def test_sse_retryable_status_exhausted_is_provider_error():
    calls = _mock_client([httpx.Response(429, content=b"slow down")])
    with pytest.raises(ProviderError, match="429"):
        asyncio.run(_collect(_http.sse_json("http://x.test/v1", headers={}, payload={})))
    assert calls["n"] == _http.MAX_ATTEMPTS


def test_sse_400_not_retried():
    calls = _mock_client([httpx.Response(400, content=b'{"error": {"message": "bad"}}')])
    with pytest.raises(ProviderError, match="400"):
        asyncio.run(_collect(_http.sse_json("http://x.test/v1", headers={}, payload={})))
    assert calls["n"] == 1


def test_post_json_retries_503_then_ok():
    calls = _mock_client([httpx.Response(503, content=b"busy"), httpx.Response(200, json={"ok": True})])
    out = asyncio.run(_http.post_json("http://x.test/v1", headers={}, payload={}))
    assert out == {"ok": True} and calls["n"] == 2


def test_post_json_connect_error_retried():
    req = httpx.Request("POST", "http://x.test")
    calls = _mock_client([httpx.ConnectError("refused", request=req), httpx.Response(200, json={"ok": 1})])
    out = asyncio.run(_http.post_json("http://x.test/v1", headers={}, payload={}))
    assert out == {"ok": 1} and calls["n"] == 2


def _brain(script, **cfg):
    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.brain.loop import Brain, BrainConfig
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.decide.fake import FakeDecider
    from freefall.providers.fake import FakeProvider
    from freefall.safety.gate import SafetyGate
    from freefall.safety.killswitch import KillSwitch
    from freefall.types import DisplayGeometry, Frame

    clock = SessionClock()
    ring = FrameRing()
    ring.push(Frame(b"\xff\xd8jpeg", 1280, 831, clock.now(), display=DisplayGeometry(1, 0, 0, 1512, 982, 2.0)))
    provider = FakeProvider(script=script, chunk=64)
    orig_stream = provider.stream

    async def stream(msgs, **kw):
        async for chunk in orig_stream(msgs, **kw):
            yield chunk
        if provider.timing is not None:
            provider.timing.input_tokens = 700
            provider.timing.output_tokens = 100

    provider.stream = stream
    ks = KillSwitch()
    brain = Brain(
        provider=provider,
        decider=FakeDecider({"risk": 0, "step_done": 0.9}),
        ring=ring,
        executor=Executor(DryRunBackend(), clock, ks),
        gate=SafetyGate(FakeDecider({"risk": 0})),
        clock=clock,
        killswitch=ks,
        config=BrainConfig(**{"max_turns": 3, **cfg}),
        printer=lambda msg: None,
    )
    return brain


def test_brain_token_budget_stops_run():
    brain = _brain(["click 10 10\n", "click 10 10\n", "click 10 10\n"], max_total_tokens=500)
    result = asyncio.run(brain.run("test"))
    assert result.status == "budget" and result.tokens >= 800 and result.turns == 1


def test_brain_no_budget_by_default():
    brain = _brain(["click 10 10\n", "click 10 10\n", "click 10 10\n"])
    result = asyncio.run(brain.run("test"))
    assert result.status == "max_turns" and result.tokens >= 800


def test_config_budget_fields_from_env(tmp_path, monkeypatch):
    from freefall.config import load_config

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FREEFALL_MAX_TOTAL_TOKENS", "1234")
    monkeypatch.setenv("FREEFALL_LIVE_TOKEN_BUDGET", "999")
    cfg = load_config()
    assert cfg.max_total_tokens == 1234 and cfg.live_token_budget == 999


def test_telemetry_private_perms_and_batching(tmp_path):
    from freefall.clock import SessionClock
    from freefall.telemetry import Telemetry, read_run

    tele = Telemetry(tmp_path / "runs", SessionClock())
    for i in range(40):
        tele.event("x", i=i)
    tele.close()
    tele.close()
    rows = read_run(tele.path)
    assert [r["i"] for r in rows] == list(range(40))
    if os.name == "posix":
        assert stat.S_IMODE(os.stat(tele.path).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(tmp_path / "runs").st_mode) == 0o700


def test_live_restarts_after_backend_close():
    from test_live import local_session
    from freefall.live.base import LiveEvent

    async def run():
        s, _seen = local_session()
        await s.live_start()
        first = s.live
        await first.backend.q.put(LiveEvent("closed"))
        for _ in range(60):
            if s.live is None:
                break
            await asyncio.sleep(0.05)
        assert s.live is None, "closed backend must clear Session.live"
        await s.live_start()
        assert s.live is not None and s.live is not first
        await s.live_stop()

    asyncio.run(run())


def test_live_pump_failure_shuts_down_and_restarts():
    from test_live import local_session

    async def run():
        s, _seen = local_session()
        await s.live_start()
        first = s.live

        async def boom(frame, note=""):
            raise RuntimeError("socket died")

        first.backend.send_frame = boom
        for _ in range(60):
            if s.live is None:
                break
            await asyncio.sleep(0.05)
        assert s.live is None, "pump failure must clear Session.live"
        await s.live_start()
        assert s.live is not None and s.live is not first
        await s.live_stop()

    asyncio.run(run())


def test_tool_act_rejects_more_than_12_lines():
    from test_live import local_session

    async def run():
        s, _seen = local_session()
        await s.live_start()
        out = await s.live.tool_act(["wait 1"] * 13)
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert not out["ok"] and "max 12" in out["error"] and out["done"] == []


def test_stale_ref_rejected():
    from test_live import local_session

    async def run():
        s, _seen = local_session()
        await s.live_start()
        a = s.live
        found = await a.tool_find("Search button")
        assert found["found"]
        a.refs[found["ref"]].found_at = time.monotonic() - 120
        out = await a.tool_act([f"click @{found['ref']}"])
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert not out["ok"] and "stale" in out["error"]


def test_live_token_budget_flag():
    from test_live import local_session

    async def run():
        s, _seen = local_session()
        await s.live_start()
        a = s.live
        a.token_budget = 10
        over = a._over_budget()
        a.metrics.usage.in_text = 100
        over2 = a._over_budget()
        await s.live_stop()
        return over, over2

    over, over2 = asyncio.run(run())
    assert over is False and over2 is True
