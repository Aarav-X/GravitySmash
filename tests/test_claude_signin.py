"""Sign in with a Claude Console account (`ant auth login`) instead of a key."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
from pathlib import Path

import httpx
import pytest

from freefall import claude_signin, cli, winkeys
from freefall.config import Config
from freefall.providers import _http, get_provider
from freefall.providers.base import Message, ProviderError

ROOT = Path(__file__).resolve().parents[1]
BUILD = (ROOT / "clients/windows/packaging/build-msi.ps1").read_text(encoding="utf-8")
TOKEN = "sk-ant-oat01-" + "t0k3n" * 8
ANT = Path("C:/Freefall/brain/ant/ant.exe")


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    claude_signin.forget_cached_token()
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY", "ANTHROPIC_AUTH_TOKEN", "FREEFALL_ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    yield
    claude_signin.forget_cached_token()


def fake_ant(stdout=TOKEN, code=0):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")

    return calls, run


def test_token_comes_from_ant_and_is_reused_briefly(monkeypatch):
    monkeypatch.setattr(claude_signin, "ant_path", lambda: ANT)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a-key-that-would-win-inside-ant")
    calls, run = fake_ant(TOKEN + "\n")
    assert claude_signin.access_token(run=run) == TOKEN
    assert claude_signin.access_token(run=run) == TOKEN
    assert len(calls) == 1, "reused within TOKEN_REUSE_SECONDS"
    argv, kw = calls[0]
    assert argv == [str(ANT), "auth", "print-credentials", "--access-token"]
    # The sign-in is asked for, not a key from the environment; no console input.
    assert "ANTHROPIC_API_KEY" not in kw["env"] and kw["stdin"] is subprocess.DEVNULL
    assert claude_signin.access_token(fresh=True, run=run) == TOKEN and len(calls) == 2


@pytest.mark.parametrize("stdout,code", [("", 0), ('{"access_token": "x y"}', 0), (TOKEN, 1), ("short", 0)])
def test_no_sign_in_is_none(monkeypatch, stdout, code):
    monkeypatch.setattr(claude_signin, "ant_path", lambda: ANT)
    assert claude_signin.access_token(run=fake_ant(stdout, code)[1]) is None


def test_without_ant_nothing_runs(monkeypatch):
    monkeypatch.setattr(claude_signin, "ant_path", lambda: None)
    calls, run = fake_ant()
    assert claude_signin.access_token(run=run) is None and claude_signin.login(run=run) == 127
    assert calls == []


def test_login_runs_ant_auth_login(monkeypatch):
    monkeypatch.setattr(claude_signin, "ant_path", lambda: ANT)
    calls, run = fake_ant()
    assert claude_signin.login(run=run) == 0
    assert calls[0][0] == [str(ANT), "auth", "login"]


def test_bare_ant_on_path_is_never_used(monkeypatch):
    # On Windows `ant` can be Apache Ant's ant.bat: only an ant.exe counts.
    looked = []
    monkeypatch.setattr(claude_signin.shutil, "which", lambda name: looked.append(name))
    monkeypatch.setattr(claude_signin.sys, "platform", "win32")
    monkeypatch.setattr(claude_signin.sys, "executable", str(ROOT / "nowhere" / "python" / "python.exe"))
    assert claude_signin.ant_path() is None and looked == ["ant.exe"]


def _stream(provider):
    async def go():
        return [c async for c in provider.stream([Message("user", "hi")], max_tokens=5)]

    return asyncio.run(go())


def _ok(seen):
    def handler(request):
        seen.append(request)
        body = "".join(
            f"data: {json.dumps(e)}\n\n"
            for e in (
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "ok"}},
                {"type": "message_stop"},
            )
        )
        return httpx.Response(200, content=body.encode(), headers={"content-type": "text/event-stream"})

    return handler


def test_the_provider_sends_the_sign_in_token_only_to_anthropic(monkeypatch):
    seen = []
    c = httpx.AsyncClient(transport=httpx.MockTransport(_ok(seen)))
    monkeypatch.setattr(_http, "client", lambda base_url="": c)
    monkeypatch.setattr(claude_signin, "access_token", lambda **_: TOKEN)
    p = get_provider("anthropic:claude-haiku-5-5", Config())
    assert _stream(p) == ["ok"]
    assert seen[0].url.host == "api.anthropic.com"
    assert seen[0].headers["authorization"] == f"Bearer {TOKEN}" and "x-api-key" not in seen[0].headers
    # Another base URL (a proxy, a gateway): the token is never offered to it.
    monkeypatch.setenv("FREEFALL_ANTHROPIC_BASE_URL", "https://gateway.example.com/v1")
    with pytest.raises(ProviderError, match="no Anthropic API key"):
        _stream(get_provider("anthropic:claude-haiku-5-5", Config()))
    assert len(seen) == 1


def test_an_api_key_still_wins(monkeypatch):
    seen = []
    c = httpx.AsyncClient(transport=httpx.MockTransport(_ok(seen)))
    monkeypatch.setattr(_http, "client", lambda base_url="": c)
    monkeypatch.setattr(claude_signin, "access_token", lambda **_: pytest.fail("no sign-in with a key"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-key")
    _stream(get_provider("anthropic:claude-haiku-5-5", Config()))
    assert seen[0].headers["x-api-key"] == "sk-ant-api-key" and "authorization" not in seen[0].headers


def test_on_windows_the_sign_in_counts_as_an_anthropic_key(monkeypatch, tmp_path):
    monkeypatch.setattr(cli.sys, "platform", "win32")
    monkeypatch.setattr(claude_signin, "signed_in", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for name in ("OPENROUTER_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cfg = Config()  # the default planner is OpenRouter, which has no key here
    assert cli._vendor_has_key(cfg, "anthropic:claude-haiku-5-5")
    assert cli.windows_planner_with_a_key(cfg) == cli.DEFAULT_PING_MODELS["anthropic"]
    cfg.provider = "anthropic:claude-opus-5-5"  # an Anthropic model picked on purpose stays
    assert cli.windows_planner_with_a_key(cfg) is None
    monkeypatch.setattr(cli.sys, "platform", "linux")
    assert not cli._vendor_has_key(cfg, "anthropic:claude-haiku-5-5")


def _setup(answers, *, login_code=0, works=True, environ):
    out, logins = [], []
    answers = iter(answers)
    code = winkeys.setup(
        read=lambda _p: next(answers),
        secret=lambda _p: pytest.fail("no key is asked for"),
        write=out.append,
        environ=environ,
        sign_in_available=True,
        login=lambda: logins.append(1) or login_code,
        signed_in=lambda: works,
    )
    return code, "\n".join(out), logins


def test_setup_offers_the_sign_in_first(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path)}
    code, text, logins = _setup([""], environ=env)
    assert code == winkeys.EXIT_SAVED and logins == [1]
    assert re.search(r"^  1  Sign in with your Claude Console account", text, re.M)
    assert "Settings > Billing" in text and "no\ncard or auto-reload" in text
    assert winkeys.preferred(env) == "anthropic" and winkeys.saved(env) == {}


def test_a_sign_in_that_does_not_finish_asks_again(tmp_path):
    env = {"LOCALAPPDATA": str(tmp_path)}
    code, text, logins = _setup(["1", "d"], login_code=1, environ=env)
    assert code == winkeys.EXIT_DEMO and logins == [1] and "did not finish" in text
    code, _, _ = _setup(["1", "d"], works=False, environ=env)
    assert code == winkeys.EXIT_DEMO and winkeys.preferred(env) is None


def test_the_msi_bundles_a_pinned_ant():
    assert '$AntVersion = "2.21.0"' in BUILD
    pins = dict(re.findall(r'"(x64|arm64)"\s*=\s*@\{ Name = "\w+"; Sha256 = "([0-9a-f]{64})" \}', BUILD))
    assert pins == {
        "x64": "73362a2cda390e8754f84fc9dca42d5fa612a208658a54dc8e16bea9986ce849",
        "arm64": "c3503e84beef2afd2402965ddb0807d6bbca27e62196dfd62748936872aa038f",
    }
    assert "https://github.com/anthropics/anthropic-cli/releases/download/v$AntVersion/$AntZipName" in BUILD
    block = BUILD[BUILD.index("$AntActual = ") : BUILD.index("Copy-Item -LiteralPath (Join-Path $AntUnpacked")]
    assert block.index("Get-FileHash") < block.index("throw") < block.index("Expand-Archive")
    # Not on PATH (bin\): Apache Ant is also `ant`.
    assert '$AntDir = Join-Path $Stage "brain\\ant"' in BUILD


def test_credits_used_up_and_an_expired_sign_in_are_said_plainly(monkeypatch):
    from freefall.providers.anthropic import CREDITS_USED_UP, SIGN_IN_EXPIRED

    def answer(status, message):
        def handler(request):
            return httpx.Response(status, json={"type": "error", "error": {"type": "x", "message": message}})

        return handler

    monkeypatch.setattr(claude_signin, "access_token", lambda **_: TOKEN)
    for status, message, want in (
        (400, "Your credit balance is too low to access the Anthropic API.", CREDITS_USED_UP),
        (401, "invalid bearer token", SIGN_IN_EXPIRED),
    ):
        c = httpx.AsyncClient(transport=httpx.MockTransport(answer(status, message)))
        monkeypatch.setattr(_http, "client", lambda base_url="", c=c: c)
        with pytest.raises(ProviderError) as caught:
            _stream(get_provider("anthropic:claude-haiku-5-5", Config()))
        assert str(caught.value) == want
    # With an API key, a 401 is about that key: left as it is.
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api-key")
    c = httpx.AsyncClient(transport=httpx.MockTransport(answer(401, "invalid x-api-key")))
    monkeypatch.setattr(_http, "client", lambda base_url="": c)
    with pytest.raises(ProviderError, match="HTTP 401"):
        _stream(get_provider("anthropic:claude-haiku-5-5", Config()))
