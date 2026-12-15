"""Windows install/config/docs helpers (skipped on other platforms)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def test_windows_config_reads_appdata(monkeypatch, tmp_path):
    from freefall.config import load_config

    appdata = tmp_path / "appdata"
    (appdata / "freefall").mkdir(parents=True)
    (appdata / "freefall" / "config.toml").write_text("max_turns = 3\n")
    home = tmp_path / "home"
    (home / ".config" / "freefall").mkdir(parents=True)
    (home / ".config" / "freefall" / "config.toml").write_text("max_turns = 5\n")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.chdir(cwd)
    # %APPDATA% wins over the POSIX-style home path; ./freefall.toml wins over both.
    assert load_config().max_turns == 3
    (cwd / "freefall.toml").write_text("max_turns = 7\n")
    assert load_config().max_turns == 7


def test_bench_live_is_refused_cleanly_on_windows(capsys):
    from freefall.cli import main

    assert main(["bench", "live"]) == 2
    assert "macOS FixtureApp" in capsys.readouterr().err


def test_windows_install_script_is_present():
    assert Path("scripts/install.ps1").is_file()
