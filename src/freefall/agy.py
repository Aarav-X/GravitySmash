"""Run Antigravity's interactive Gemini Live client in a temporary MCP workspace."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import accounts
from .providers.chatgpt import child_env
from .safety.terminal import ask_line


def launch(*, live: bool) -> int:
    """Let agy handle sign-in, audio and permissions. Never edit its global configuration."""
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout and sys.stdout.isatty()):
        print("Run freefall agy in an interactive terminal for /voice live.", file=sys.stderr)
        return 2
    agent = next(c for c in accounts.CLIS if c.id == "antigravity")
    binary = accounts.find(agent)
    if not binary:
        print("Antigravity CLI (agy) not found in a trusted location. Install agy 1.5.0 or later.", file=sys.stderr)
        return 2
    print("Antigravity can request screenshots from the connected Freefall app and send them to Google.")
    print("Using /voice live sends microphone audio to Google through agy, even with Freefall local speech enabled.")
    print("Check the app's sharing scope first. Use Private mode to share one app.")
    if live:
        print("Freefall actions are enabled in the app's current mode. Press Esc twice to stop Freefall.")
    else:
        print("The Freefall tool is view-only. Antigravity's other tools keep their own permissions.")
    try:
        word = "live" if live else "yes"
        if ask_line(f"Start Antigravity? Type '{word}' to continue: ").strip() != word:
            return 1
    except (EOFError, KeyboardInterrupt):
        return 1
    except Exception:
        print("Could not clear pending terminal input. Aborted.", file=sys.stderr)
        return 2

    # Use this installation even when agy has a different PATH. Keep the venv
    # symlink intact. Isolated mode excludes the temporary workspace from imports.
    port = os.environ.get("FREEFALL_PORT", "8765")
    if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 0 < int(port) <= 65535:
        print("Invalid FREEFALL_PORT.", file=sys.stderr)
        return 2
    server = {
        "command": sys.executable,
        "args": ["-I", "-m", "freefall.cli", "mcp", "--agy", "control" if live else "observe"],
        "env": {"FREEFALL_PORT": port},
    }
    env = child_env(binary)
    env.pop("CODEX_HOME", None)
    try:
        with tempfile.TemporaryDirectory(prefix="freefall-agy-") as folder:
            directory = Path(folder) / ".agents"
            directory.mkdir()
            config = directory / "mcp_config.json"
            config.write_text(json.dumps({"mcpServers": {"freefall": server}}), encoding="utf-8")
            print(f"Freefall workspace: {folder}")
            print("In agy, check /mcp for freefall, then press F6 or enter /voice live.", flush=True)
            return subprocess.run([binary], cwd=folder, env=env).returncode
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        print(f"Could not start the Antigravity workspace: {exc.strerror}", file=sys.stderr)
        return 1
