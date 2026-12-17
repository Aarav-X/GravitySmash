"""A local model may be given a longer read timeout (public #1225).

A full-screen frame sent to a local vision model could exceed the fixed 60 s
read timeout, and the task failed with `ReadTimeout` while the same question
answered at a smaller frame or a longer wait. `read_timeout_s` raises the read
budget, and only for a loopback base URL: a hosted endpoint that goes quiet for
minutes is a fault, not a slow machine, so it keeps 60 s.

Offline: no model, no network. The timeout objects are inspected directly, and
one test drives the real SSE path against a local server that answers slowly.
"""

import asyncio
import json

import httpx
import pytest

from freefall.config import MAX_READ_TIMEOUT_S, ConfigError, load_config
from freefall.providers import _http
from freefall.providers._http import DEFAULT_TIMEOUT, set_local_read_timeout, timeout_for


@pytest.fixture(autouse=True)
def restore_timeout():
    """Every test starts and ends on the default: the budget is process-wide."""
    set_local_read_timeout(0.0)
    yield
    set_local_read_timeout(0.0)


def test_no_setting_keeps_the_sixty_second_default():
    assert timeout_for("http://127.0.0.1:11434/v1").read == DEFAULT_TIMEOUT.read == 60.0
    assert timeout_for("https://api.openai.com/v1").read == 60.0


def test_a_raised_budget_applies_to_loopback_only():
    set_local_read_timeout(180)
    for local in ("http://127.0.0.1:11434/v1", "http://localhost:1234/v1", "http://[::1]:8000/v1"):
        assert timeout_for(local).read == 180.0, local
        # The rest of the budget is untouched: only the read wait changed.
        t = timeout_for(local)
        assert (t.connect, t.write, t.pool) == (DEFAULT_TIMEOUT.connect, DEFAULT_TIMEOUT.write, DEFAULT_TIMEOUT.pool)
    for remote in ("https://api.openai.com/v1", "https://openrouter.ai/api/v1", "http://192.168.1.10:11434/v1"):
        assert timeout_for(remote).read == 60.0, remote


def test_a_negative_setting_is_treated_as_the_default():
    set_local_read_timeout(-5)
    assert timeout_for("http://127.0.0.1:11434/v1").read == 60.0


def test_the_setting_comes_from_the_config_and_the_environment(monkeypatch):
    assert load_config().read_timeout_s == 0.0
    monkeypatch.setenv("FREEFALL_READ_TIMEOUT_S", "180")
    cfg = load_config()
    assert cfg.read_timeout_s == 180.0
    # Loading the config is what hands it to the HTTP pool.
    assert timeout_for("http://127.0.0.1:11434/v1").read == 180.0
    assert timeout_for("https://api.openai.com/v1").read == 60.0


def test_a_budget_outside_the_bound_is_refused(monkeypatch):
    for bad in ("-1", str(int(MAX_READ_TIMEOUT_S) + 1)):
        monkeypatch.setenv("FREEFALL_READ_TIMEOUT_S", bad)
        with pytest.raises(ConfigError, match="read_timeout_s"):
            load_config()
    # The bound itself is accepted.
    monkeypatch.setenv("FREEFALL_READ_TIMEOUT_S", str(int(MAX_READ_TIMEOUT_S)))
    assert load_config().read_timeout_s == MAX_READ_TIMEOUT_S


def test_a_slow_local_answer_is_not_cut_at_the_old_default(monkeypatch):
    """The real SSE path, against a loopback server that waits before its first
    byte: with a raised budget it completes, where 60 s would have failed. The
    wait is short here; only the budget is what the test is about."""

    async def run():
        async def slow(reader, writer):
            await reader.readuntil(b"\r\n\r\n")
            await asyncio.sleep(0.25)
            body = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\n"
                + b"content-length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            await writer.drain()
            writer.close()

        server = await asyncio.start_server(slow, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        try:
            # A budget far below the server's wait: the request is cut off.
            monkeypatch.setattr(_http, "DEFAULT_TIMEOUT", httpx.Timeout(connect=5, read=0.05, write=5, pool=5))
            set_local_read_timeout(0.0)
            with pytest.raises((httpx.ReadTimeout, httpx.TimeoutException)):
                async for _ in _http.sse_json(
                    f"http://127.0.0.1:{port}/v1/chat/completions",
                    headers={},
                    payload={},
                    base_url=f"http://127.0.0.1:{port}/v1",
                ):
                    pass
            # With the budget raised, the same wait completes.
            set_local_read_timeout(5)
            events = [
                ev
                async for ev in _http.sse_json(
                    f"http://127.0.0.1:{port}/v1/chat/completions",
                    headers={},
                    payload={},
                    base_url=f"http://127.0.0.1:{port}/v1",
                )
            ]
            assert events and events[0]["choices"][0]["delta"]["content"] == "ok"
        finally:
            server.close()
            await server.wait_closed()
            await _http.aclose_all()

    asyncio.run(run())


def test_the_config_file_can_set_it(tmp_path):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("read_timeout_s = 240\n", encoding="utf-8")
    assert load_config(cfg_file).read_timeout_s == 240.0


def test_the_setting_is_json_safe_in_a_saved_config():
    # A float in the config round-trips as a number, never a string.
    cfg = load_config()
    cfg.read_timeout_s = 180.0
    assert json.loads(json.dumps({"read_timeout_s": cfg.read_timeout_s}))["read_timeout_s"] == 180.0
