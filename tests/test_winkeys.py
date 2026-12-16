"""The Windows Start menu key store: DPAPI-encrypted keys, first-launch setup."""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

from freefall import cli, winkeys
from freefall.config import Config

ROOT = Path(__file__).resolve().parents[1]
START = (ROOT / "clients/windows/packaging/freefall.cmd").read_text(encoding="utf-8")
KEY = "sk-or-v1-" + "a1b2c3d4" * 6
windows_only = pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows only")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """An environment with no keys and a private LOCALAPPDATA."""
    environ = {"LOCALAPPDATA": str(tmp_path)}
    monkeypatch.setattr(winkeys.os, "environ", environ)
    return environ


@pytest.fixture
def plain_dpapi(monkeypatch):
    """A reversible stand-in for DPAPI, so the flows run on every OS."""
    monkeypatch.setattr(winkeys, "protect", lambda b: b"P" + b[::-1])
    monkeypatch.setattr(winkeys, "unprotect", lambda b: b[1:][::-1] if b[:1] == b"P" else b"\xff")


@windows_only
def test_dpapi_round_trip_and_the_file_is_not_the_key(env):
    path = winkeys.save("openrouter", KEY, env)
    assert KEY.encode() not in path.read_bytes()
    assert winkeys.saved(env) == {"openrouter": KEY}
    assert winkeys.unprotect(winkeys.protect(b"x")) == b"x"


@windows_only
def test_a_blob_from_another_program_does_not_decrypt(env):
    folder = winkeys.store_dir(env)
    folder.mkdir(parents=True)
    (folder / "openai.dpapi").write_bytes(b"not a dpapi blob")
    assert winkeys.saved(env) == {}


def test_save_load_and_forget(env, plain_dpapi):
    winkeys.save("anthropic", "sk-ant-" + "x" * 30, env)
    assert winkeys.preferred(env) == "anthropic"
    assert winkeys.load_into_environ(env) == ["anthropic"]
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-" + "x" * 30
    assert winkeys.env_has_key(env)
    assert winkeys.forget(env) == 1
    assert winkeys.saved(env) == {} and winkeys.preferred(env) is None


def test_the_environment_wins_over_a_saved_key(env, plain_dpapi):
    winkeys.save("gemini", KEY, env)
    env["GOOGLE_API_KEY"] = "set-on-purpose-" + "y" * 20
    assert winkeys.load_into_environ(env) == []
    assert "GEMINI_API_KEY" not in env


@pytest.mark.parametrize("bad", ["", "   ", "has space in it 1234567", "short", "é" * 20, "x" * 513])
def test_what_is_not_a_key_is_refused(bad):
    with pytest.raises(winkeys.KeyStoreError):
        winkeys.check_key(bad)


def test_unknown_service_is_refused(env, plain_dpapi):
    with pytest.raises(winkeys.KeyStoreError):
        winkeys.save("evil", KEY, env)


def _run_setup(env, answers, secrets):
    out = []
    answers, secrets = iter(answers), iter(secrets)
    code = winkeys.setup(
        read=lambda _p: next(answers),
        secret=lambda _p: next(secrets),
        write=out.append,
        environ=env,
        sign_in_available=False,
    )
    return code, "\n".join(out)


def test_setup_saves_the_chosen_service(env, plain_dpapi):
    code, text = _run_setup(env, ["2"], ["  " + KEY + "  "])
    assert code == winkeys.EXIT_SAVED
    assert winkeys.saved(env) == {"openai": KEY}
    assert KEY not in text, "the key is never echoed"
    assert "screen images go to the one you pick" in text


def test_setup_retries_a_bad_key_and_enter_cancels(env, plain_dpapi):
    code, text = _run_setup(env, ["", "x", "1"], ["nope", ""])
    assert code == winkeys.EXIT_CANCELLED and "Not saved" in text and "Type a number" not in text
    code, text = _run_setup(env, ["9", "1"], ["nope", KEY])
    assert code == winkeys.EXIT_SAVED and "Type a number" in text
    assert winkeys.saved(env) == {"openrouter": KEY}


def test_setup_offers_the_offline_demo(env, plain_dpapi):
    assert _run_setup(env, ["D"], [])[0] == winkeys.EXIT_DEMO
    assert winkeys.saved(env) == {}


def test_setup_without_a_terminal_cancels(env, plain_dpapi):
    def eof(_p):
        raise EOFError

    assert winkeys.setup(read=eof, secret=eof, write=lambda _s: None, environ=env, sign_in_available=False) == (
        winkeys.EXIT_CANCELLED
    )


def test_planner_falls_back_to_the_service_that_has_a_key(env, plain_dpapi, monkeypatch):
    monkeypatch.setattr(cli.os, "environ", env)
    monkeypatch.setattr(sys.modules["freefall.config"].os, "environ", env)
    cfg = Config()
    assert cli.windows_planner_with_a_key(cfg) is None  # no key anywhere: keep the configured planner
    winkeys.save("anthropic", "sk-ant-" + "z" * 30, env)
    winkeys.load_into_environ(env)
    assert cli.windows_planner_with_a_key(cfg) == cli.DEFAULT_PING_MODELS["anthropic"]
    env["OPENROUTER_API_KEY"] = KEY  # the configured planner has its key: no change
    assert cli.windows_planner_with_a_key(cfg) is None


def test_the_launcher_asks_for_a_key_only_before_starting_a_brain():
    raw = (ROOT / "clients/windows/packaging/freefall.cmd").read_bytes()
    assert raw.isascii() and raw.count(b"\n") == raw.count(b"\r\n"), "cmd.exe needs CRLF"
    body = "\n".join(ln.strip() for ln in START.splitlines() if not ln.strip().lower().startswith(("rem", "echo")))
    # Only on the path that starts a brain: a running brain is never asked again.
    assert body.index("goto running") < body.index("freefall.winkeys status") < body.index('start "Freefall brain"')
    assert '"%PY%" -I -B -m freefall.winkeys status >nul 2>&1\nif not errorlevel 1 goto startbrain' in body
    assert '"%PY%" -I -B -m freefall.winkeys setup\nif errorlevel 4 goto nokey\nif errorlevel 3 goto demo' in body
    assert 'set "BRAIN_ARGS=--provider fake:demo"' in body
    assert 'start "Freefall brain" /min "%HERE%freefall-brain.cmd" %BRAIN_ARGS%' in body
    # The key never crosses the launcher: no variable or argument carries it.
    assert not re.search(r"(?i)api_key|setx|--key", START)
