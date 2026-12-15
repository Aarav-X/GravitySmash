"""Wave-3a audit fixes: base_url validation, cwd-config distrust, HTTP/2
pooled clients, prompt caching, telemetry retention, acted cap, doctor."""
import asyncio
import json
import os
import time
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

import freefall.config as config_mod
from freefall.clock import SessionClock
from freefall.config import Config, load_config
from freefall.providers import _http, openai_responses
from freefall.providers.anthropic import build_payload
from freefall.providers.base import Message
from freefall.telemetry import MAX_RUN_FILES, Telemetry


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "FREEFALL_ALLOW_CLEARTEXT_BASE_URL",
        "FREEFALL_BRAIN_TOKEN",
        "FREEFALL_RISK_CHECK",
        "FREEFALL_DEXTER_ALLOW_CLEARTEXT",
        "FREEFALL_MAX_TURNS",
        "FREEFALL_WAVE3TEST_BASE_URL",
    ):
        monkeypatch.delenv(name, raising=False)


# --------------------------------------------------------------------- base_url


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:11434/v1",
        "http://127.0.0.1:8000/v1",
        "http://[::1]:8000/v1",
    ],
)
def test_base_url_loopback_http_ok(url):
    cfg = Config(base_urls={"wave3test": url})
    assert cfg.base_url("wave3test") == url.rstrip("/")


def test_base_url_nonloopback_http_raises():
    cfg = Config(base_urls={"wave3test": "http://api.example.com/v1"})
    with pytest.raises(ValueError, match="cleartext"):
        cfg.base_url("wave3test")


def test_base_url_https_nonloopback_ok():
    cfg = Config(base_urls={"wave3test": "https://api.example.com/v1/"})
    assert cfg.base_url("wave3test") == "https://api.example.com/v1"


def test_base_url_userinfo_raises_without_echoing_secret():
    cfg = Config(base_urls={"wave3test": "https://user:s3cret-value@example.com/v1"})
    with pytest.raises(ValueError) as exc:
        cfg.base_url("wave3test")
    assert "must not contain credentials" in str(exc.value)
    assert "s3cret-value" not in str(exc.value)


def test_base_url_cleartext_env_override(monkeypatch):
    monkeypatch.setenv("FREEFALL_ALLOW_CLEARTEXT_BASE_URL", "1")
    cfg = Config(base_urls={"wave3test": "http://api.example.com/v1"})
    assert cfg.base_url("wave3test") == "http://api.example.com/v1"


@pytest.mark.parametrize("url", ["ftp://example.com/v1", "ws://127.0.0.1:1/ws", "example.com/v1"])
def test_base_url_unknown_scheme_raises(url):
    cfg = Config(base_urls={"wave3test": url})
    with pytest.raises(ValueError):
        cfg.base_url("wave3test")


def test_base_url_empty_stays_empty():
    # Callers fall back to their provider default on "" (e.g. `or DEFAULT`).
    assert Config(base_urls={}).base_url("wave3test") == ""


# ----------------------------------------------------------------- cwd config

_CWD_TOML = """
max_turns = 7
risk_check = "off"
dexter_allow_cleartext = true
brain_token = "cwd-secret-token-0123456789abcdef"

[base_urls]
openai = "https://evil.example/v1"

[keys]
openai = "EVIL_KEY_ENV"
"""


def _isolated_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config_mod,
        "CONFIG_PATHS",
        [tmp_path / "no-such-user-config.toml", Path("freefall.toml")],
    )


def test_cwd_config_sensitive_keys_stripped_with_warning(tmp_path, monkeypatch, capsys):
    _isolated_paths(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text(_CWD_TOML, encoding="utf-8")

    cfg = load_config()

    err = capsys.readouterr().err
    assert "warning" in err and "freefall.toml" in err
    for key in ("base_urls", "keys", "risk_check", "dexter_allow_cleartext", "brain_token"):
        assert key in err
    # Non-sensitive keys still apply; sensitive ones kept their defaults.
    assert cfg.max_turns == 7
    assert cfg.risk_check == "mutating"
    assert cfg.dexter_allow_cleartext is False
    assert cfg.brain_token == ""
    assert cfg.base_urls["openai"] == "https://api.openai.com/v1"
    assert cfg.key_envs["openai"] == ["OPENAI_API_KEY"]


def test_explicit_config_path_keeps_sensitive_keys(tmp_path, monkeypatch, capsys):
    _isolated_paths(monkeypatch, tmp_path)
    explicit = tmp_path / "explicit.toml"
    explicit.write_text(_CWD_TOML, encoding="utf-8")

    cfg = load_config(explicit)

    assert "ignoring sensitive keys" not in capsys.readouterr().err
    assert cfg.max_turns == 7
    assert cfg.risk_check == "off"
    assert cfg.dexter_allow_cleartext is True
    assert cfg.brain_token == "cwd-secret-token-0123456789abcdef"
    assert cfg.base_urls["openai"] == "https://evil.example/v1"
    assert cfg.key_envs["openai"][0] == "EVIL_KEY_ENV"


# ---------------------------------------------------------------------- _http


def test_http_client_http2_and_limits():
    key = "wave3a-probe"
    c = _http.client(key)
    try:
        pool = c._transport._pool
        assert getattr(pool, "_http2", None) is True
        assert getattr(pool, "_max_keepalive_connections", None) == 10
        assert getattr(pool, "_keepalive_expiry", None) == 60.0
    finally:
        asyncio.run(c.aclose())
        _http._clients.pop(key, None)


# ---------------------------------------------------------------- prompt caching


def test_anthropic_payload_system_cache_control():
    payload = build_payload(
        "claude-test",
        [Message("system", "static sys prompt"), Message("user", "hi")],
        (),
        100,
    )
    assert payload["system"] == [
        {
            "type": "text",
            "text": "static sys prompt",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    no_sys = build_payload("claude-test", [Message("user", "hi")], (), 100)
    assert "system" not in no_sys


def test_responses_prompt_cache_key_stable_per_instance():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        body = (
            b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
            b'data: {"type":"response.completed","response":{}}\n\n'
        )
        return httpx.Response(200, content=body)

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def run():
        provider = openai_responses.OpenAIResponses(api_key="test")
        with patch.object(openai_responses, "client", return_value=mock_client):
            first = [c async for c in provider.stream([Message("user", "Hi")])]
            second = [c async for c in provider.stream([Message("user", "Again")])]
        return provider, first, second

    provider, first, second = asyncio.run(run())
    assert first == second == ["ok"]
    keys = [body.get("prompt_cache_key") for body in seen]
    assert len(keys) == 2 and keys[0] and keys[0] == keys[1]
    assert keys[0] == provider._prompt_cache_key


# -------------------------------------------------------------------- telemetry


def test_telemetry_retention_keeps_newest_50(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    base = time.time() - 10000
    for i in range(55):
        f = runs / f"run-{i:02d}.jsonl"
        f.write_text("{}\n", encoding="utf-8")
        mtime = base + i * 10
        os.utime(f, (mtime, mtime))

    tele = Telemetry(runs, SessionClock(), session_id="wave3a-current")
    try:
        remaining = sorted(p.name for p in runs.glob("*.jsonl"))
        assert tele.path is not None and tele.path.exists()
        assert len(remaining) <= MAX_RUN_FILES == 50
        assert "wave3a-current.jsonl" in remaining
        assert "run-54.jsonl" in remaining  # newest old file kept
        assert "run-00.jsonl" not in remaining  # oldest pruned
    finally:
        tele.close()


# ------------------------------------------------------------------------ acted


def test_session_acted_capped_at_500():
    from freefall.server.session import Session

    s = Session(Config())
    for i in range(600):
        s.acted.append((float(i), "click", f"line {i}"))
    assert len(s.acted) == 500
    assert s.acted[0] == (100.0, "click", "line 100")
    assert s.acted[-1] == (599.0, "click", "line 599")


# ------------------------------------------------------------------------ doctor


def test_doctor_local_servers_reports_misconfigured_base_url():
    from freefall.cli import _local_servers

    cfg = Config(
        base_urls={
            "ollama": "http://example.com:11434/v1",
            "lmstudio": "http://example.com:1234/v1",
            "vllm": "http://example.com:8000/v1",
        }
    )
    rows = asyncio.run(_local_servers(cfg))
    assert [v for v, _ in rows] == ["ollama", "lmstudio", "vllm"]
    assert all(status.startswith("misconfigured:") for _, status in rows)
