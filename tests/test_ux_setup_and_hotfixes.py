"""Offline tests for v0.3.1 hotfixes and seamless setup/usage UX features."""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
import time
import types
from pathlib import Path

from freefall import chat, cli, datadir, keyring, platforms, redact, setup_wizard
from freefall.config import Config, load_config
from freefall.live.agent import live_prompt


def _load_gate_module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "gate.py"
    spec = importlib.util.spec_from_file_location("ci_gate", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ------------------------------------------------------------------ CI gate.py
def test_gate_email_regex_is_linear_on_huge_lines():
    gate = _load_gate_module()
    huge_no_at = "a" * 100_000
    huge_with_at = "a" * 50_000 + "@" + "b" * 50_000
    t0 = time.perf_counter()
    assert list(gate.EMAIL.finditer(huge_no_at)) == []
    assert list(gate.EMAIL.finditer(huge_with_at)) == []
    assert time.perf_counter() - t0 < 0.25

    # Build synthetic test strings dynamically so ci-leaks never flags the test file itself.
    non_example = "alice" + "@" + "company.test"
    example = "bob" + "@" + "example.com"
    matches = [m.group(0) for m in gate.EMAIL.finditer(f"contact {non_example} and {example}")]
    assert matches == [non_example, example]
    assert not gate.EMAIL_OK.search(non_example)
    assert gate.EMAIL_OK.search(example)


def test_gate_machine_path_allows_me_placeholder_and_flags_real_paths():
    gate = _load_gate_module()
    assert gate.MACHINE_PATH.search(r"C:\Users\me\new.txt") is None
    assert gate.MACHINE_PATH.search(r"C:\Users\runneradmin\repo") is None
    sample_user_path = "C:" + "\\Users\\" + "alice" + "\\secret.txt"
    assert gate.MACHINE_PATH.search(sample_user_path) is not None


# ------------------------------------------------------ Linux & platform fixes
def test_local_platform_recognizes_linux_windows_macos(monkeypatch):
    monkeypatch.setattr(platforms, "sys", types.SimpleNamespace(platform="linux"))
    assert platforms.local_platform() == "linux"
    monkeypatch.setattr(platforms, "sys", types.SimpleNamespace(platform="win32"))
    assert platforms.local_platform() == "windows"
    monkeypatch.setattr(platforms, "sys", types.SimpleNamespace(platform="darwin"))
    assert platforms.local_platform() == "macos"


def test_live_prompt_tailors_to_client_platform():
    lin = live_prompt("linux")
    assert "Linux computer" in lin and "press ctrl+a" in lin and "cmd+a" not in lin
    win = live_prompt("windows")
    assert "Windows PC" in win and "press ctrl+a" in win
    mac = live_prompt("macos")
    assert "Mac" in mac and "press cmd+a" in mac


def test_doctor_perm_checks_linux_does_not_call_macos_quartz(monkeypatch):
    monkeypatch.setattr(cli, "sys", types.SimpleNamespace(platform="linux"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    rows = cli._perm_checks()
    names = [name for name, _, _ in rows]
    assert "Display server" in names
    assert "Screen Recording" not in names
    assert "Quartz" not in names


def test_bench_live_refused_on_linux(monkeypatch, capsys):
    monkeypatch.setattr(cli, "sys", types.SimpleNamespace(platform="linux", stderr=sys.stderr))
    rc = cli.cmd_bench(argparse.Namespace(target="live"))
    assert rc == 2
    assert "macOS app" in capsys.readouterr().err


# --------------------------------------------------------- datadir formatting
def test_datadir_missing_folder_does_not_repeat_missing(tmp_path):
    missing = tmp_path / "does-not-exist"
    text = "\n".join(datadir.report(missing))
    assert "(missing; not created yet)" in text
    assert "missing, missing" not in text


# -------------------------------------------------- OS keyring & secret redact
def test_config_reads_keyring_fallback_and_env_wins(monkeypatch):
    vault: dict[str, str] = {"OPENAI_API_KEY": "sk-keyring-secret-value-12345"}
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("FREEFALL_DISABLE_KEYRING", raising=False)
    monkeypatch.setattr(keyring, "get_secret", lambda name: vault.get(name))

    cfg = Config()
    assert cfg.api_key("openai") == "sk-keyring-secret-value-12345"
    assert cfg.api_key_origin("openai") == ("OPENAI_API_KEY", "keyring")
    assert cfg.api_key_source("openai") == "OPENAI_API_KEY"

    # Environment variable always takes precedence over keyring.
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-override-98765")
    assert cfg.api_key("openai") == "sk-env-override-98765"
    assert cfg.api_key_origin("openai") == ("OPENAI_API_KEY", "env")


def test_keyring_secrets_are_redacted(monkeypatch):
    secret = "custom-nonprefix-keyring-token-abcdef"
    monkeypatch.delenv("FREEFALL_DISABLE_KEYRING", raising=False)
    monkeypatch.setattr(keyring, "_win_get", lambda _acc: secret)
    monkeypatch.setattr(keyring, "_mac_get", lambda _acc: secret)
    monkeypatch.setattr(keyring, "_linux_get", lambda _acc: secret)

    got = keyring.get_secret("OPENAI_API_KEY")
    assert got == secret
    assert secret not in redact.redact(f"upstream echoed {secret} back")


# -------------------------------------------------------------- freefall init
def test_init_interactive_writes_config_without_secrets(tmp_path, monkeypatch, capsys):
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text("[ollama]\nthink = true\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(data_dir))
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    saved: dict[str, str] = {}
    monkeypatch.setattr(keyring, "backend_name", lambda: "Test Vault")
    monkeypatch.setattr(keyring, "set_secret", lambda acc, val: saved.__setitem__(acc, val) or True)

    answers = iter(["1", ""])  # pick OpenRouter default model
    secret_val = "sk-or-v1-super-secret-test-key"
    args = argparse.Namespace(
        config=str(cfg_file),
        provider=None,
        decider=None,
        stt=None,
        stt_language=None,
        ping=False,
        yes=False,
    )
    rc = setup_wizard.run_init(args, prompt=lambda _p: next(answers), prompt_secret=lambda _p: secret_val)
    assert rc == 0
    assert saved == {"OPENROUTER_API_KEY": secret_val}
    written = cfg_file.read_text(encoding="utf-8")
    assert secret_val not in written
    assert 'provider = "openrouter:' in written
    assert "[ollama]" in written and "think = true" in written
    assert data_dir.is_dir()
    out = capsys.readouterr().out
    assert "Saved OPENROUTER_API_KEY in Test Vault" in out


def test_init_non_interactive_demo(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.toml"
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    args = argparse.Namespace(
        config=str(cfg_file),
        provider="fake:demo",
        decider=None,
        stt=None,
        stt_language=None,
        ping=False,
        yes=True,
    )
    rc = setup_wizard.run_init(args)
    assert rc == 0
    loaded = load_config(str(cfg_file))
    assert loaded.provider == "fake:demo"
    assert loaded.decider == "local"
    assert loaded.stt == "off"


# --------------------------------------------------------------- freefall key
def test_key_set_status_delete(monkeypatch, capsys):
    vault: dict[str, str] = {}
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(keyring, "backend_name", lambda: "Test Vault")
    monkeypatch.setattr(keyring, "set_secret", lambda acc, val: vault.__setitem__(acc, val) or True)
    monkeypatch.setattr(keyring, "get_secret", lambda acc: vault.get(acc))
    monkeypatch.setattr(keyring, "delete_secret", lambda acc: vault.pop(acc, None) is not None)

    secret = "sk-test-vault-999999"
    rc = setup_wizard.run_key(
        argparse.Namespace(config=None, key_action="set", vendor="openai"),
        prompt_secret=lambda _p: secret,
    )
    assert rc == 0
    assert vault["OPENAI_API_KEY"] == secret

    capsys.readouterr()
    rc = setup_wizard.run_key(argparse.Namespace(config=None, key_action="status", vendor=None))
    assert rc == 0
    out = capsys.readouterr().out
    assert "keyring: OPENAI_API_KEY" in out
    assert secret not in out

    rc = setup_wizard.run_key(argparse.Namespace(config=None, key_action="delete", vendor="openai"))
    assert rc == 0
    assert "OPENAI_API_KEY" not in vault


# --------------------------------------------------- doctor --json and --fix
def test_doctor_fix_and_json_report(tmp_path, monkeypatch, capsys):
    data_dir = tmp_path / "ff-data"
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(data_dir))
    monkeypatch.setattr(
        cli, "_local_servers", lambda _cfg: _async_return([("ollama", "not running (http://localhost:11434/v1)")])
    )
    monkeypatch.setattr(cli, "_port_open", lambda _h, _p: False)
    monkeypatch.setattr(cli, "agent_accounts_check", lambda: ["ChatGPT (codex): not found"])
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda _cfg: ("Codex CLI not found", None))

    # Pre-seed a corrupt catalog file alongside a valid one.
    (data_dir / "catalog").mkdir(parents=True)
    bad = data_dir / "catalog" / "broken.json"
    good = data_dir / "catalog" / "openrouter.json"
    bad.write_text("<html>oops</html>", encoding="utf-8")
    good.write_text(json.dumps({"models": []}), encoding="utf-8")

    rc = cli.main(["doctor", "--fix", "--json"])
    assert rc == 0
    assert not bad.exists()
    assert good.exists()

    payload = json.loads(capsys.readouterr().out)
    assert payload["version"] == cli.__version__
    assert isinstance(payload["ready"], bool)
    assert any("broken.json" in item for item in payload["repaired"])
    assert "keys" in payload and "fixes" in payload


async def _async_return(value):
    return value


# --------------------------------------------------------- freefall mcp setup
def test_mcp_setup_cursor_merges_and_respects_dry_run(tmp_path, capsys):
    dest = tmp_path / ".cursor" / "mcp.json"
    dest.parent.mkdir(parents=True)
    dest.write_text(json.dumps({"mcpServers": {"other": {"command": "echo", "args": []}}}), encoding="utf-8")

    rc = cli.main(["mcp", "setup", "cursor", "--path", str(dest), "--write", "--dry-run"])
    assert rc == 0
    assert "freefall" not in json.loads(dest.read_text(encoding="utf-8"))["mcpServers"]

    capsys.readouterr()
    rc = cli.main(["mcp", "setup", "cursor", "--path", str(dest), "--write"])
    assert rc == 0
    data = json.loads(dest.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"]
    assert data["mcpServers"]["freefall"]["args"][-1] == "mcp"


def test_mcp_setup_codex_is_idempotent(tmp_path):
    dest = tmp_path / "config.toml"
    dest.write_text('model = "gpt-5"\n', encoding="utf-8")

    assert cli.main(["mcp", "setup", "codex", "--path", str(dest), "--write"]) == 0
    first = dest.read_text(encoding="utf-8")
    assert "[mcp_servers.freefall]" in first

    assert cli.main(["mcp", "setup", "codex", "--path", str(dest), "--write"]) == 0
    assert dest.read_text(encoding="utf-8") == first


def test_mcp_setup_claude_and_http(capsys):
    assert cli.main(["mcp", "setup", "claude"]) == 0
    assert "claude mcp add freefall" in capsys.readouterr().out

    assert cli.main(["mcp", "setup", "http"]) == 0
    out = capsys.readouterr().out
    assert "FREEFALL_MCP_TOKEN" in out
    assert "Authorization: Bearer " in out


# ------------------------------------------- freefall chat & speech-model list
def test_chat_repl_commands_and_quote_preservation(capsys):
    dispatched: list[argparse.Namespace] = []

    def fake_runner(run_args):
        dispatched.append(run_args)
        return 0

    script = iter(
        [
            "/help",
            "/model fake:demo",
            'type "hello & world"',
            "/mode live",
            "no",  # decline live confirmation
            "/mode live",
            "live",  # accept live confirmation
            "click ok",
            "/history",
            "/quit",
        ]
    )
    args = argparse.Namespace(
        config=None,
        key_env=None,
        display=None,
        exclude_app=None,
        capture_backend="auto",
        provider="fake:demo",
        decider="local",
        stt=None,
        stt_language=None,
        live=False,
        max_turns=None,
        fps=None,
        runs_dir=None,
        no_tap=True,
        quiet=True,
    )
    rc = chat.run_chat(args, prompt=lambda _p: next(script), runner=fake_runner)
    assert rc == 0
    assert len(dispatched) == 2
    assert dispatched[0].text == 'type "hello & world"'
    assert dispatched[0].live is False
    assert dispatched[1].text == "click ok"
    assert dispatched[1].live is True
    out = capsys.readouterr().out
    assert "stayed in dry-run" in out
    assert '1. type "hello & world"' in out


def test_speech_model_list_alias(capsys):
    rc = cli.main(["speech-model", "list"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "parakeet:v3" in out
