"""0G Private Computer provider, trust header and public model catalog.

Every network peer is a fake HTTP server on 127.0.0.1; any other connection
fails the test (`offline`)."""

from __future__ import annotations

import json

import pytest

from freefall import catalog, config
from freefall.cli import main
from freefall.config import Config, load_config
from freefall.providers import get_provider
from freefall.providers.base import ProviderError
from freefall.providers.zerog import BASE_URL, TRUST_HEADER
from test_providers_plus import CLICK, FRAME, collect, offline, server, sse, tool_call_events  # noqa: F401

ZG_KEY = "zg_test0000secret0000value0000"

ZEROG_BODY = {
    "object": "list",
    "data": [
        {
            "id": "glm-5.3-flash",
            "name": "GLM 5.3 Flash",
            "context_length": 131072,
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
            "supported_parameters": ["tools", "stream"],
            "tee_attested": True,
            "verifiability": "TeeML",
        },
        {
            "id": "text-only",
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "supported_parameters": ["tools"],
        },
        {
            "id": "vision-no-tools",
            "architecture": {"input_modalities": ["image"], "output_modalities": ["text"]},
            "supported_parameters": [],
        },
        {
            "id": "image-maker",
            "architecture": {"input_modalities": ["image"], "output_modalities": ["image"]},
            "supported_parameters": ["tools"],
            "tee_attested": True,
        },
        {
            "id": "tee-no-vision",
            "architecture": {"input_modalities": ["text"], "output_modalities": ["text"]},
            "supported_parameters": ["tools"],
            "tee_attested": True,
        },
    ],
}


def zerog_cfg(monkeypatch, srv, tmp_path, trust: str | None = None, key: str | None = ZG_KEY) -> Config:
    if key is None:
        monkeypatch.delenv("ZG_API_KEY", raising=False)
    else:
        monkeypatch.setenv("ZG_API_KEY", key)
    monkeypatch.setenv("FREEFALL_0G_BASE_URL", srv.url + "/v1")
    if trust is None:
        monkeypatch.delenv("FREEFALL_0G_TRUST_MODE", raising=False)
    else:
        monkeypatch.setenv("FREEFALL_0G_TRUST_MODE", trust)
    conf = tmp_path / "freefall.toml"
    conf.write_text(f'data_dir = "{tmp_path.as_posix()}"\nruns_dir = "{(tmp_path / "runs").as_posix()}"\n')
    return load_config(conf)


def lower_headers(req: dict) -> dict[str, str]:
    return {k.lower(): v for k, v in req["headers"].items()}


def test_zerog_chat_with_image_tools_and_private_trust_header(offline, server, monkeypatch, tmp_path):  # noqa: F811
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse(*tool_call_events(args='{"x": 12, "y": 34}'))
    p = get_provider("0g:glm-5.3-flash", zerog_cfg(monkeypatch, server, tmp_path))
    assert p.name == "0g:glm-5.3-flash" and p.base_url == server.url + "/v1"
    out = collect(p, images=[FRAME], tools=[CLICK])
    assert out.splitlines()[-1] == "click 12 34"
    assert p.timing.input_tokens == 900 and p.timing.output_tokens == 12
    (req,) = server.requests
    headers = lower_headers(req)
    assert headers["authorization"] == f"Bearer {ZG_KEY}"
    assert headers[TRUST_HEADER.lower()] == "private"
    body = req["body"]
    assert body["model"] == "glm-5.3-flash" and body["stream"] is True
    parts = body["messages"][-1]["content"]
    assert parts[0]["type"] == "image_url" and parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert parts[1] == {"type": "text", "text": "click Apply"}
    assert body["tools"][0]["function"]["name"] == "click" and body["tool_choice"] == "auto"
    assert offline == []


def test_zerog_trust_modes_and_validation(monkeypatch, tmp_path):
    monkeypatch.setenv("ZG_API_KEY", ZG_KEY)
    conf = tmp_path / "freefall.toml"
    conf.write_text("")
    for mode, expected in [("private", "private"), ("verified", "verified"), ("key", None)]:
        monkeypatch.setenv("FREEFALL_0G_TRUST_MODE", mode)
        cfg = load_config(conf)
        assert cfg.zerog_trust_mode == mode
        p = get_provider("0g:glm-5.3-flash", cfg)
        headers = {k.lower(): v for k, v in p.headers().items()}
        assert headers.get(TRUST_HEADER.lower()) == expected
        assert headers["authorization"].startswith("Bearer ")
    monkeypatch.setenv("FREEFALL_0G_TRUST_MODE", "turbo")
    with pytest.raises(ValueError, match="FREEFALL_0G_TRUST_MODE"):
        load_config(tmp_path / "freefall.toml")
    monkeypatch.delenv("FREEFALL_0G_TRUST_MODE", raising=False)
    conf = tmp_path / "bad.toml"
    conf.write_text('zerog_trust_mode = "public"\n')
    with pytest.raises(ValueError, match="zerog_trust_mode"):
        load_config(conf)
    assert "zerog_trust_mode" in config.CWD_CONFIG_UNTRUSTED


def test_zerog_missing_key_and_error_redaction(offline, server, monkeypatch, tmp_path, caplog):  # noqa: F811
    cfg = zerog_cfg(monkeypatch, server, tmp_path, key=None)
    p = get_provider("0g:glm-5.3-flash", cfg)
    assert p.base_url == server.url + "/v1"
    with pytest.raises(ProviderError, match="ZG_API_KEY"):
        collect(p)

    # The default endpoint is used when no base URL override is configured.
    monkeypatch.delenv("FREEFALL_0G_BASE_URL")
    assert get_provider("0g:glm-5.3-flash", Config()).base_url == BASE_URL

    echo = {"error": {"message": f"invalid key {ZG_KEY} (Authorization: Bearer {ZG_KEY})", "type": "auth"}}
    server.routes[("POST", "/v1/chat/completions")] = lambda body: (401, "application/json", json.dumps(echo).encode())
    p = get_provider("0g:glm-5.3-flash", zerog_cfg(monkeypatch, server, tmp_path))
    with pytest.raises(ProviderError) as exc:
        collect(p)
    assert ZG_KEY not in str(exc.value) and "401" in str(exc.value)
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse({"error": echo["error"]})
    with pytest.raises(ProviderError) as exc:
        collect(p)
    assert ZG_KEY not in str(exc.value) and "0g error" in str(exc.value)
    assert ZG_KEY not in caplog.text


def test_run_dry_run_with_zerog_against_the_fake_gateway(offline, server, monkeypatch, tmp_path, capsys):  # noqa: F811
    from test_voice_local import _fake_capture

    turns = iter(
        [
            tool_call_events(args='{"x": 40, "y": 50}'),
            ({"choices": [{"delta": {"content": 'done "clicked Apply"\n'}}]},),
        ]
    )
    server.routes[("POST", "/v1/chat/completions")] = lambda body: sse(*next(turns))
    zerog_cfg(monkeypatch, server, tmp_path)
    monkeypatch.setattr("freefall.act.backend.live_backend", lambda: pytest.fail("unexpected live input"))
    _fake_capture(monkeypatch)
    conf = tmp_path / "freefall.toml"
    code = main(
        [
            "run",
            "--config",
            str(conf),
            "--provider",
            "0g:glm-5.3-flash",
            "--decider",
            "local",
            "--no-tap",
            "--text",
            "click Apply",
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "dry-run" in out and "cmd 1.1  click 40 50" in out and "would post: mouse_move(40.5,50.5)" in out
    assert "result: done after 2 turn(s)" in out and "clicked Apply" in out
    assert len(server.requests) == 2 and ZG_KEY not in out
    assert all(lower_headers(r)[TRUST_HEADER.lower()] == "private" for r in server.requests)
    assert offline == []


def test_zerog_catalog_marks_private_models_and_models_command(offline, server, monkeypatch, tmp_path, capsys):  # noqa: F811
    server.routes[("GET", "/v1/models")] = lambda _: (200, "application/json", json.dumps(ZEROG_BODY).encode())
    cfg = zerog_cfg(monkeypatch, server, tmp_path)
    t0 = 1_797_000_000.0
    cat = catalog.load("0g", cfg, now=lambda: t0)
    assert [m.id for m in cat.models] == ["glm-5.3-flash", "tee-no-vision", "text-only", "vision-no-tools"]
    assert [m.id for m in cat.filtered(vision=True, tools=True)] == ["glm-5.3-flash"]
    best = cat.models[0]
    assert best.private and best.vision and best.tools and best.context == 131072
    assert not any(m.tested for m in cat.models)  # no 0G model is in tested_models.json yet
    (req,) = server.requests
    assert req["method"] == "GET" and req["body"] is None
    headers = lower_headers(req)
    assert "authorization" not in headers and ZG_KEY not in json.dumps(req)

    # The cache keeps the private-mode flag and is served without another request.
    again = catalog.load("0g", cfg, now=lambda: t0 + 3600)
    assert again.source == "cache" and len(server.requests) == 1
    assert again.models[0].private is True

    conf = tmp_path / "freefall.toml"
    assert main(["models", "--config", str(conf), "--provider", "0g", "--vision", "--tools", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["vendor"] == "0g" and [m["id"] for m in data["models"]] == ["glm-5.3-flash"]
    assert data["models"][0]["private"] is True
    assert main(["models", "--config", str(conf), "--provider", "0g", "--vision", "--tools", "--refresh"]) == 0
    out = capsys.readouterr().out
    assert "0g:glm-5.3-flash" in out and "private" in out and "1 of 4" in out
    assert offline == []
