"""Claude Code as the planner (providers/claude_code.py), against a fake CLI."""

import asyncio
import json
import os
import stat
import sys
import time

import pytest

from freefall.providers import get_provider
from freefall.providers.base import ProviderError
from freefall.providers.claude_code import ClaudeCodeProvider, command
from freefall.types import Frame, Message

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake CLI is a shell script")


def fake(tmp_path, *events, tail=""):
    cli = tmp_path / "cli"
    body = "\n".join(json.dumps(e) for e in events)
    cli.write_text(
        f"#!/bin/sh\ncat >{tmp_path}/stdin\ncat ../system.txt >{tmp_path}/system\ncat <<'EOF'\n{body}\nEOF\n{tail}\n"
    )
    cli.chmod(stat.S_IRWXU)
    return str(cli)


def ask(provider):
    async def go():
        frame = Frame(jpeg=b"jpeg", width=10, height=10, t=0)
        messages = [Message("system", "rules"), Message("user", "go")]
        return "".join([x async for x in provider.stream(messages, images=[frame])])

    return asyncio.run(go())


def stream(event):
    return {"type": "stream_event", "event": event}


def delta(text):
    return stream({"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})


def test_text_streams_and_the_folder_goes_away(tmp_path):
    cli = fake(tmp_path, delta("click 1"), delta(" 2\n"), tail=f"pwd > {tmp_path}/where")
    assert ask(ClaudeCodeProvider("haiku", cli)) == "click 1 2\n"
    assert not os.path.exists((tmp_path / "where").read_text().strip())
    content = json.loads((tmp_path / "stdin").read_text())["message"]["content"]
    assert [c["type"] for c in content] == ["image", "text"] and content[1]["text"] == "go"
    assert (tmp_path / "system").read_text().endswith("rules")


def test_a_tool_stops_the_step_and_kills_the_cli(tmp_path):
    event = stream({"type": "content_block_start", "content_block": {"type": "tool_use", "name": "Bash"}})
    cli = fake(tmp_path, event, tail=f"sleep 1; touch {tmp_path}/ran")
    with pytest.raises(ProviderError, match="Bash"):
        ask(ClaudeCodeProvider("", cli))
    time.sleep(1.3)
    assert not (tmp_path / "ran").exists()


def test_errors_and_silence_are_reported(tmp_path):
    with pytest.raises(ProviderError, match="Please run /login"):
        ask(ClaudeCodeProvider("", fake(tmp_path, {"type": "result", "is_error": True, "result": "Please run /login"})))
    with pytest.raises(ProviderError, match="no answer"):
        ask(ClaudeCodeProvider("", fake(tmp_path, {"type": "system"})))


def test_it_gets_no_tools_and_the_model_is_optional():
    argv = command("claude", "default", "rules.txt")
    assert argv[argv.index("--tools") + 1] == "" and "--model" not in argv
    assert command("claude", "haiku", "rules.txt")[-2:] == ["--model", "haiku"]
    assert get_provider("claude-code:").name == "claude-code:"
