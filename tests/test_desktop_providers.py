"""Model discovery and inference share a destination. Only synthetic frames and loopback HTTP."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from freefall import windows_session as desktop
from freefall.providers import ProviderError
from freefall.providers._http import _clients
from freefall.providers.discovery import model_id
from test_providers_plus import FakeServer, sse

KEY = "fixture-value-for-desktop"


@pytest.fixture(autouse=True)
def profile(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "profile"))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("freefall.config.CONFIG_PATHS", [])
    for name in (
        "OPENAI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def gateway():
    server = FakeServer()
    try:
        yield server
    finally:
        server.close()


def json_page(body):
    return lambda _: (200, "application/json", json.dumps(body).encode())


def check(cfg, *, models, key=KEY):
    return asyncio.run(desktop.DesktopRun().check(cfg, key, models=models))


@pytest.mark.parametrize(
    "vendor,path,auth,field,image",
    [
        ("openai-compatible", "/chat/completions", "authorization", "messages", "image_url"),
        ("openai", "/responses", "authorization", "input", "input_image"),
        ("anthropic", "/messages", "x-api-key", "messages", "base64"),
        ("gemini", "/models/vision:streamGenerateContent?alt=sse", "x-goog-api-key", "contents", "inline_data"),
        ("deepseek", "/chat/completions", "authorization", "messages", "image_url"),
    ],
)
def test_listing_ping_and_preview_share_the_selected_endpoint(gateway, monkeypatch, vendor, path, auth, field, image):
    from test_voice_local import _fake_capture

    # Wrong environmental URL or proxies must never take precedence over this local address.
    monkeypatch.setenv(f"FREEFALL_{vendor.upper().replace('-', '_')}_BASE_URL", "https://wrong.example/v1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    base = "/tenant/v1beta" if vendor == "gemini" else "/tenant/v1"
    address = gateway.url + base + path
    first = {"data": [{"id": "vision"}, {"id": "vision"}, {"id": ""}, None, {"id": KEY}]}
    expected = ["vision"]
    if vendor == "anthropic":
        first.update(has_more=True, last_id="last-1")
        gateway.routes["GET", base + "/models?after_id=last-1"] = json_page(
            {"data": [{"id": "next"}], "has_more": False}
        )
        expected.append("next")
    if vendor == "gemini":
        first = {
            "models": [
                {"name": "models/vision", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/embedding", "supportedGenerationMethods": ["embedContent"]},
            ],
            "nextPageToken": "cursor",
        }
        gateway.routes["GET", base + "/models?pageToken=cursor"] = json_page({"models": [{"name": "models/next"}]})
        expected.append("next")
    gateway.routes["GET", base + "/models"] = json_page(first)

    def completion(body):
        assert field in body
        text = 'done "preview successful"\n' if image in json.dumps(body) else "ok"
        if vendor == "openai":
            return sse(
                {"type": "response.output_text.delta", "delta": text}, {"type": "response.completed", "response": {}}
            )
        if vendor == "anthropic":
            return sse(
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}, {"type": "message_stop"}
            )
        if vendor == "gemini":
            return sse({"candidates": [{"content": {"parts": [{"text": text}]}}]})
        return sse({"choices": [{"delta": {"content": text}}]})

    gateway.routes["POST", base + path] = completion
    cfg = desktop.connection(vendor + ":", address, has_key=True, listing=True)
    models = check(cfg, models=True)
    assert models == expected
    spec = f"{vendor}:{models[0]}"
    cfg = desktop.connection(spec, address, has_key=True)
    assert check(cfg, models=False) >= 0
    assert not desktop.runs_dir().exists()
    ping = gateway.requests[-1]
    assert "Reply with the single word" in json.dumps(ping["body"]) and image not in json.dumps(ping["body"])
    _fake_capture(monkeypatch)
    monkeypatch.setattr("freefall.act.backend.live_backend", lambda: pytest.fail("live input"))
    monkeypatch.setattr("freefall.act.interrupt.UserInputMonitor.start", lambda monitor: monitor)
    args, cfg = desktop.prepare(spec, "Read this sample", live=False, has_key=True, address=address)
    output = []
    assert asyncio.run(desktop.DesktopRun().run(args, cfg, KEY, output.append, AsyncMock())) == 0, output
    assert any("preview successful" in line for line in output)
    assert image in json.dumps(gateway.requests[-1]["body"])
    assert [req["method"] for req in gateway.requests] == ["GET"] * len(expected) + ["POST", "POST"]
    for req in gateway.requests:
        headers = {k.lower(): v for k, v in req["headers"].items()}
        assert headers[auth] == ("Bearer " if auth == "authorization" else "") + KEY
        assert KEY not in req["path"] and KEY not in str(req["body"])
        if vendor == "anthropic":
            assert headers["anthropic-version"] == "2023-06-01"
        if req["method"] == "POST" and vendor != "gemini":
            assert req["body"]["model"] == models[0]
    assert KEY not in str(output)
    assert all(KEY not in log.read_text(encoding="utf-8") for log in desktop.runs_dir().glob("*.jsonl"))
    assert cfg.api_key(vendor) is None
    assert gateway.url + base not in _clients


@pytest.mark.parametrize(
    "address",
    [
        "http://remote.example/v1",
        "https://name:pw@example.org/v1",
        "file:///tmp",
        "https://bad:invalid/v1",
        "https://a.example/v1?key=hidden",
        "https://a.example/v1#fragment",
        "https://a.example/\\foo",
        "https://a.example/v1/chat/completions",
        "",
        "https://a.example/\r\nfoo",
    ],
)
def test_refuse_invalid_destinations_even_if_cli_allows_http(address, monkeypatch):
    monkeypatch.setenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", "1")
    with pytest.raises(ValueError) as exc:
        desktop.connection("openai:model", address, has_key=True)
    assert "hidden" not in str(exc.value) and "name:pw" not in str(exc.value)


@pytest.mark.parametrize(
    "vendor,address,expected",
    [
        ("openai-compatible", "https://proxy.example/", "https://proxy.example/v1"),
        ("anthropic", "https://proxy.example/prefix/v1/messages/", "https://proxy.example/prefix/v1"),
        ("gemini", "https://proxy.example", "https://proxy.example/v1beta"),
        ("openai", "http://[::1]:9000/v1/responses", "http://[::1]:9000/v1"),
        ("ollama", "http://localhost:11434/v1/models", "http://localhost:11434/v1"),
    ],
)
def test_normalize_endpoints(vendor, address, expected):
    assert desktop.normalize_url(vendor, address) == expected


def test_edited_destinations_do_not_receive_environment_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "example-first-party-key")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "example-old-gateway-key")
    assert desktop.connection("openai:test", None, has_key=False).api_key("openai") == "example-first-party-key"
    with pytest.raises(ValueError, match="API key"):
        desktop.connection("openai:test", "https://elsewhere.example/v1", has_key=False)
    for vendor in ("openai-compatible", "ollama", "lmstudio"):
        cfg = desktop.connection(vendor + ":model", "http://localhost:7001/v1", has_key=False)
        from freefall.providers import get_provider

        assert not get_provider(cfg.provider, cfg).headers().get("authorization")


def test_discovery_failure_allows_manual_ping_and_scrubs_provider_errors(gateway):
    base = gateway.url + "/v1"
    cfg = desktop.connection("openai-compatible:manual", base, has_key=True)
    with pytest.raises(ProviderError, match="404"):
        check(cfg, models=True)
    gateway.routes["POST", "/v1/chat/completions"] = lambda _: sse({"choices": [{"delta": {"content": "ok"}}]})
    assert check(cfg, models=False) >= 0
    body = json.dumps({"error": {"message": "invalid " + KEY}}).encode()
    gateway.routes["POST", "/v1/chat/completions"] = lambda _: (401, "application/json", body)
    with pytest.raises(ProviderError) as exc:
        check(cfg, models=False)
    assert KEY not in str(exc.value) and "401" in str(exc.value)
    gateway.routes["POST", "/v1/chat/completions"] = lambda _: sse({"choices": []})
    with pytest.raises(ProviderError, match="no text"):
        check(cfg, models=False)


def test_paginated_responses_are_bounded_and_never_follow_links(gateway):
    base = gateway.url + "/v1"
    cfg = desktop.connection("anthropic:", base, has_key=True, listing=True)
    page = json_page({"data": [{"id": "one"}], "has_more": True, "last_id": "same", "next": "https://other.example"})
    gateway.routes["GET", "/v1/models"] = gateway.routes["GET", "/v1/models?after_id=same"] = page
    with pytest.raises(ProviderError, match="pagination"):
        check(cfg, models=True)
    assert len(gateway.requests) == 2
    for body in (b"<html>", b'{"data":[]}', b"{}"):
        gateway.routes["GET", "/v1/models"] = lambda _, body=body: (200, "text/html", body)
        with pytest.raises(ProviderError):
            check(cfg, models=True)


def test_model_ids_for_url_paths_are_not_arbitrary_paths():
    assert model_id("gemini", "models/vision-1.0") == "vision-1.0"
    assert not model_id("gemini", "../unsafe?token=secret")
    assert not model_id("openai", "some\nmodel")
    assert model_id("openai-compatible", "other/vision:small") == "other/vision:small"


def test_stop_cancels_a_model_fetch_and_forgets_its_key(monkeypatch):
    async def exercise():
        started = asyncio.Event()
        finished = asyncio.Event()

        async def hang(cfg):
            try:
                started.set()
                await asyncio.Future()
            finally:
                finished.set()

        monkeypatch.setattr(desktop, "fetch_models", hang)
        cfg = desktop.connection("openai:", None, has_key=True, listing=True)
        run = desktop.DesktopRun()
        task = asyncio.create_task(run.check(cfg, KEY, models=True))
        await asyncio.wait_for(started.wait(), 2)
        run.stop.trigger("cancel")
        assert await asyncio.wait_for(task, 2) is None
        assert finished.is_set() and cfg.api_key("openai") is None

    asyncio.run(exercise())


def test_first_party_chat_options_do_not_change_custom_servers():
    from freefall.providers.openai_compatible import OpenAICompatibleProvider

    first = OpenAICompatibleProvider("model", None, "https://api.openai.com/v1").payload([], [], 100)
    custom = OpenAICompatibleProvider("model", None, "https://proxy.example/v1").payload([], [], 100)
    assert first["max_completion_tokens"] == 100 and "max_tokens" not in first and "temperature" not in first
    assert custom["max_tokens"] == 100 and "max_completion_tokens" not in custom


def test_responses_never_falls_back_to_an_unrelated_environment_key(monkeypatch):
    from freefall.providers import get_provider

    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-environment-value")
    cfg = desktop.connection("openai:demo", "https://other.example/v1", has_key=True)
    provider = get_provider(cfg.provider, cfg)

    async def run():
        with pytest.raises(ProviderError, match="no OpenAI API key"):
            await anext(provider.stream([]))

    asyncio.run(run())
