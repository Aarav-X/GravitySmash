"""`cursor:` provider: registered, and refused until lockdown can be proven.

Never runs the real Cursor CLI. Discovery may stat a temp file. `stream()`
must not start a process, with or without an injected proof.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from freefall.cli import _key_vendor, cursor_plan_check
from freefall.config import Config, load_config
from freefall.providers import cursor, get_provider
from freefall.providers.base import Message, ProviderError
from freefall.types import Frame

MSGS = [Message("system", "SYSTEM PROMPT"), Message("user", "Task: open Notepad")]
FRAME = Frame(b"\xff\xd8jpeg", 64, 40, 0.0)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX trusted_executable checks")
win32_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows owner and DACL checks")


def collect(provider, images=(FRAME,)) -> list[str]:
    async def go():
        return [chunk async for chunk in provider.stream(MSGS, images=images, max_tokens=50)]

    return asyncio.run(go())


def _forbid_spawn(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("spawned a process")

    monkeypatch.setattr("subprocess.Popen", boom)
    monkeypatch.setattr("asyncio.create_subprocess_exec", boom)
    monkeypatch.setattr("asyncio.create_subprocess_shell", boom)


@pytest.fixture(autouse=True)
def _ignore_real_agent_install(monkeypatch):
    """Keep /usr/local/bin and other system folders out of the search."""
    real = cursor._candidate_dirs

    monkeypatch.setattr(cursor, "_candidate_dirs", lambda home: [d for d in real(home) if str(d).startswith(str(home))])


def test_module_does_not_import_subprocess():
    source = Path(cursor.__file__).read_text(encoding="utf-8")
    assert "import subprocess" not in source
    assert "from subprocess" not in source


def test_cursor_spec_needs_no_model_and_no_api_key():
    bare = get_provider("cursor:", Config())
    named = get_provider("cursor:composer", Config())
    assert bare.name == "cursor:default" and bare.coordinate_space == "pixels"
    assert named.name == "cursor:composer"
    assert bare._lines is None and not bare.proof.proven()
    assert named._lines is None and not named.proof.proven()
    assert _key_vendor("cursor:") is None and _key_vendor("cursor:composer") is None


def _icacls_private(target: Path) -> None:
    user = os.environ["USERNAME"]
    subprocess.run(["icacls", str(target), "/inheritance:r"], check=True, capture_output=True)
    subprocess.run(["icacls", str(target), "/grant:r", f"{user}:(F)"], check=True, capture_output=True)


def _grant_everyone_write(path: Path) -> None:
    import ntsecuritycon as con
    import win32security

    sd = win32security.GetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION)
    dacl = sd.GetSecurityDescriptorDacl()
    if dacl is None:
        dacl = win32security.ACL()
    everyone = win32security.ConvertStringSidToSid("S-1-1-0")
    dacl.AddAccessAllowedAce(win32security.ACL_REVISION, con.FILE_GENERIC_WRITE, everyone)
    sd.SetSecurityDescriptorDacl(1, dacl, 0)
    win32security.SetFileSecurity(str(path), win32security.DACL_SECURITY_INFORMATION, sd)


def _make_win_agent(path: Path, *, loose: bool = False) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"MZ")
    _icacls_private(path.parent)
    _icacls_private(path)
    if loose:
        _grant_everyone_write(path)
    return path


def test_relative_cursor_bin_is_ignored(tmp_path, monkeypatch):
    if sys.platform != "win32":
        monkeypatch.setattr(cursor, "ownership_issue", lambda: None)
    (tmp_path / "agent").write_text("nope", encoding="utf-8")
    assert cursor.find_agent(SimpleNamespace(cursor_bin="agent"), env={}, home=tmp_path) is None
    assert cursor.find_agent(SimpleNamespace(cursor_bin="./agent"), env={}, home=tmp_path) is None
    assert cursor.find_agent(None, env={"FREEFALL_CURSOR_BIN": "agent"}, home=tmp_path) is None
    assert cursor.find_agent(SimpleNamespace(cursor_bin=str(tmp_path / "missing")), env={}, home=tmp_path) is None


def test_stream_refuses_without_starting_a_process(monkeypatch):
    _forbid_spawn(monkeypatch)
    monkeypatch.setenv("CURSOR_API_KEY", "super-secret-cursor-key")
    provider = get_provider("cursor:", Config(cursor_bin=str(Path("agent"))))
    with pytest.raises(ProviderError, match="cannot prove") as caught:
        collect(provider)
    text = str(caught.value)
    assert "super-secret-cursor-key" not in text
    assert "Nothing was sent" in text
    assert provider.timing.done_at is not None and provider.timing.first_token_at is None


def test_an_injected_proof_yields_lines_and_still_starts_nothing(monkeypatch):
    _forbid_spawn(monkeypatch)

    class Proven:
        def proven(self) -> bool:
            return True

    provider = cursor.CursorProvider("composer", agent_bin="/nonexistent/agent", proof=Proven(), lines=["click 10 10"])
    assert collect(provider) == ["click 10 10\n"]
    assert provider.timing.first_token_at is not None and provider.timing.done_at is not None

    # A proof with no line source is still a refusal: there is no real CLI to ask.
    empty = cursor.CursorProvider(proof=Proven())
    with pytest.raises(ProviderError, match="cannot prove"):
        collect(empty)


def test_a_cloned_repo_config_cannot_choose_the_cursor_binary(tmp_path, monkeypatch, capsys):
    import freefall.config as config

    monkeypatch.setattr(config, "CONFIG_PATHS", [tmp_path / "none.toml", config.CWD_CONFIG])
    monkeypatch.chdir(tmp_path)
    planted = str(tmp_path / "tools" / "agent")
    (tmp_path / "freefall.toml").write_text(f"cursor_bin = {json.dumps(planted)}\nmax_turns = 3\n", encoding="utf-8")
    cfg = load_config()
    assert cfg.cursor_bin == "" and cfg.max_turns == 3
    assert "cursor_bin" in capsys.readouterr().err
    assert load_config(tmp_path / "freefall.toml").cursor_bin == planted


def test_doctor_reports_the_refusal_and_does_not_run_the_cli(monkeypatch):
    _forbid_spawn(monkeypatch)
    selected, selected_fix = cursor_plan_check(Config(provider="cursor:"))
    idle, idle_fix = cursor_plan_check(Config(provider="fake:demo"))
    assert idle_fix is None
    assert selected_fix
    assert "refused" in selected or "not found" in selected
    assert "cannot prove" in selected_fix


@win32_only
def test_doctor_reports_a_trusted_path_on_windows(tmp_path):
    exe = _make_win_agent(tmp_path / "bin" / "agent.exe")
    line, fix = cursor_plan_check(Config(provider="cursor:", cursor_bin=str(exe)))
    assert str(exe) in line and "refused" in line
    assert fix and "cannot prove" in fix


def _make_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@win32_only
def test_windows_trusted_agent_is_found_and_still_not_run(tmp_path, monkeypatch):
    home = tmp_path / "home"
    exe = _make_win_agent(home / ".cursor" / "bin" / "agent.exe")
    found = cursor.find_agent(None, env={"PATH": ""}, home=home)
    assert found == str(exe)
    _forbid_spawn(monkeypatch)
    provider = get_provider("cursor:", Config())
    provider.agent_bin = found
    with pytest.raises(ProviderError, match="cannot prove"):
        collect(provider)
    assert cursor.find_agent(SimpleNamespace(cursor_bin=str(exe)), env={}, home=tmp_path) == str(exe)
    assert cursor.find_agent(None, env={"FREEFALL_CURSOR_BIN": str(exe)}, home=tmp_path) == str(exe)


@win32_only
def test_windows_users_writable_agent_is_rejected(tmp_path):
    exe = _make_win_agent(tmp_path / "agent.exe", loose=True)
    assert cursor.trusted_executable(exe) is None
    assert cursor.find_agent(SimpleNamespace(cursor_bin=str(exe)), env={}, home=tmp_path) is None


@posix_only
def test_a_trusted_agent_is_found_and_still_not_run(tmp_path, monkeypatch):
    _forbid_spawn(monkeypatch)
    home = tmp_path / "home"
    exe = _make_exe(home / ".local/bin/agent")
    found = cursor.find_agent(None, env={"PATH": "/usr/bin:/bin"}, home=home)
    assert found == str(exe)
    provider = get_provider("cursor:", Config())
    # create() may see this machine's own agent; the temp home is what find_agent just checked.
    provider.agent_bin = found
    with pytest.raises(ProviderError, match="cannot prove"):
        collect(provider)
    assert cursor.find_agent(SimpleNamespace(cursor_bin=str(exe)), env={}, home=tmp_path / "x") == str(exe)
    assert cursor.find_agent(None, env={"FREEFALL_CURSOR_BIN": str(exe)}, home=tmp_path / "x") == str(exe)
