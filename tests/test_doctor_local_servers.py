import asyncio

import httpx
import pytest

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


ALL_OK = [("Screen Recording", "ok", ""), ("Accessibility", "ok", ""), ("Microphone", "ok", "")]


def _doctor_fixes_for(provider: str, local: list[tuple[str, str]], keys=frozenset()) -> list[str]:
    from freefall.cli import doctor_fixes, local_ready

    return doctor_fixes(ALL_OK, set(keys), local_ready(local), Config(provider=provider, decider="local"))


@pytest.mark.parametrize("vendor", ["ollama", "lmstudio", "vllm"])
@pytest.mark.parametrize("selected_status", [
    "not running (http://localhost:9/v1)",
    "HTTP 503 (http://localhost:9/v1)",
    "unexpected response (http://localhost:9/v1)",
    "reachable at http://localhost:9/v1 (0 models)",
])
def test_doctor_flags_the_selected_local_server_when_it_is_not_ready(vendor, selected_status):
    # Another local server is up and a cloud key is set: neither runs the selected model.
    local = [(v, selected_status if v == vendor else "reachable at http://localhost:9/v1 (2 models)")
             for v in ("ollama", "lmstudio", "vllm")]
    fixes = _doctor_fixes_for(f"{vendor}:fixture", local, keys={"openrouter"})
    assert len(fixes) == 1
    assert f"{vendor}:fixture runs on a local {vendor} server" in fixes[0]


def test_doctor_is_happy_when_the_selected_local_server_lists_models():
    local = [("ollama", "reachable at http://localhost:11434/v1 (1 models)"),
             ("lmstudio", "not running (http://localhost:1234/v1)"),
             ("vllm", "not running (http://localhost:8000/v1)")]
    assert _doctor_fixes_for("ollama:fixture", local) == []


def test_empty_model_list_does_not_count_as_a_usable_server():
    from freefall.cli import local_ready

    assert local_ready([("ollama", "reachable at http://localhost:11434/v1 (0 models)"),
                        ("lmstudio", "reachable at http://localhost:1234/v1 (3 models)")]) == {"lmstudio"}
