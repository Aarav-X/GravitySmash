import asyncio

import httpx
import pytest

from freefall import cli

from freefall.cli import _local_servers
from freefall.config import Config


def test_local_servers_requires_200_openai_json_and_skips_loopback_proxy(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")

    def handler(request: httpx.Request) -> httpx.Response:
        port = request.url.port
        if port == 11434:
            return httpx.Response(200, json={"object": "list", "data": [{"id": "llama3"}]})
        if port == 1234:
            return httpx.Response(403, text="proxy denied")
        if port == 8000:
            return httpx.Response(200, text="<html>not an openai server</html>")
        raise AssertionError(f"unexpected port {port}")

    cfg = Config()
    status = dict(asyncio.run(_local_servers(cfg, transport=httpx.MockTransport(handler))))
    assert status["ollama"] == f"reachable at {cfg.base_url('ollama')} (1 models)"
    assert status["lmstudio"] == f"HTTP 403 ({cfg.base_url('lmstudio')})"
    assert status["vllm"] == f"unexpected response ({cfg.base_url('vllm')})"


def test_local_servers_loopback_does_not_hit_proxy(monkeypatch):
    seen_trust_env = []
    real_client = httpx.AsyncClient

    class SpyClient(real_client):
        def __init__(self, *args, **kwargs):
            seen_trust_env.append(kwargs.get("trust_env", True))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", SpyClient)
    status = dict(asyncio.run(_local_servers(Config(), transport=httpx.MockTransport(
        lambda request: httpx.Response(503, text="Service Unavailable")
    ))))
    assert seen_trust_env == [False, True]
    assert all(not msg.startswith("reachable") for msg in status.values())


@pytest.mark.parametrize("vendor", ["ollama", "lmstudio", "vllm"])
@pytest.mark.parametrize("result", ["refused", "503", "empty", "null", "ready"])
def test_doctor_checks_selected_local_server(monkeypatch, capsys, vendor, result):
    cfg = Config(provider=f"{vendor}:fixture")

    def handler(request):
        if str(request.url) == f"{cfg.base_url(vendor)}/models":
            if result == "refused":
                raise httpx.ConnectError("connection refused")
            if result == "503":
                return httpx.Response(503)
            if result in {"empty", "null"}:
                return httpx.Response(200, json={"data": [] if result == "empty" else None})
        return httpx.Response(200, json={"data": [{"id": "fixture"}]})

    monkeypatch.setattr(cli, "_config_from_args", lambda args: cfg)
    monkeypatch.setattr(cli, "_local_servers", lambda cfg: _local_servers(cfg, httpx.MockTransport(handler)))
    monkeypatch.setattr(cli, "_perm_checks", lambda: [])
    monkeypatch.setattr(cli, "_port_open", lambda *args: False)
    monkeypatch.setattr(cli, "app_selection", lambda: (None, None))
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda cfg: ("off", None))
    monkeypatch.setattr("freefall.capture.displays.list_displays", lambda: [])
    monkeypatch.setattr("freefall.capture.displays.cursor_position", lambda: (0, 0))

    cli.cmd_doctor(cli.build_parser().parse_args(["doctor"]))
    output = capsys.readouterr().out
    if result == "ready":
        assert "All good" in output
    else:
        assert "All good" not in output
        assert cfg.provider in output.partition("To fix")[2]


@pytest.mark.parametrize("keys", [set(), {"openai"}])
def test_doctor_names_unavailable_provider_when_all_local_servers_are_down(keys):
    cfg = Config(provider="ollama:fixture")
    fixes = cli.doctor_fixes([], keys, set(), cfg)
    assert len(fixes) == 1
    assert cfg.provider in fixes[0]
