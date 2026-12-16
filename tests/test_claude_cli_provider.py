"""claude-cli provider: argv, prompt building, stream parsing, errors. Uses a Python stub CLI, no network."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from freefall.providers import get_provider
from freefall.providers.base import ProviderError
from freefall.providers.claude_cli import ClaudeCLIProvider, build_argv, build_prompt
from freefall.types import Message

_STUB = """\
import sys, time
data = sys.stdin.buffer.read()
save = {save!r}
if save:
    with open(save, "wb") as f:
        f.write(data)
for line in {lines!r}:
    sys.stdout.write(line + "\\n")
    sys.stdout.flush()
if {stderr!r}:
    sys.stderr.write({stderr!r} + "\\n")
    sys.stderr.flush()
time.sleep({sleep!r})
sys.exit({code!r})
"""


def _stub(tmp_path, monkeypatch, lines=(), *, stderr="", code=0, sleep=0, save=None) -> str:
    """A fake claude CLI as a UTF-8 Python script, run through sys.executable
    so it starts on Windows too (an extensionless #!/bin/sh script cannot).
    Only the stub's argv is wrapped: other binaries start as they are."""
    path = tmp_path / "claude_stub.py"
    src = _STUB.format(lines=list(lines), stderr=stderr, code=code, sleep=sleep, save=str(save) if save else None)
    path.write_text(src, encoding="utf-8")
    stub = str(path)
    from freefall.providers import claude_cli

    real = claude_cli.build_argv

    def argv(binary, model, system):
        out = real(binary, model, system)
        return [sys.executable, *out] if binary == stub else out

    monkeypatch.setattr(claude_cli, "build_argv", argv)
    return stub


def _delta(text):
    return json.dumps(
        {"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}}}
    )


def _result(text, *, error=False, **extra):
    return json.dumps({"type": "result", "is_error": error, "result": text, **extra})


def _collect(provider, messages):
    async def run():
        return [d async for d in provider.stream(messages)]

    return asyncio.run(run())


def test_registry_maps_both_names():
    assert isinstance(get_provider("claude-cli:claude-haiku-5-5"), ClaudeCLIProvider)
    assert get_provider("claude-code:claude-haiku-5-5").name == "claude-cli:claude-haiku-5-5"


def test_argv_disables_tools_and_settings():
    argv = build_argv("/bin/claude", "claude-haiku-5-5", "SYS")
    assert argv[:4] == ["/bin/claude", "-p", "--model", "claude-haiku-5-5"]
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--no-session-persistence" in argv
    assert argv[argv.index("--system-prompt") + 1] == "SYS"


def test_prompt_single_turn_and_transcript():
    assert build_prompt([Message("system", "S"), Message("user", "hi")]) == ("S", "hi")
    _, body = build_prompt([Message("user", "a"), Message("assistant", "b"), Message("user", "c")])
    assert body == "User: a\n\nAssistant: b\n\nUser: c"


def test_streams_text_deltas_and_usage(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    binary = _stub(
        tmp_path,
        monkeypatch,
        [_delta("pong "), _delta("ok"), _result("ok", usage={"input_tokens": 12, "output_tokens": 5})],
    )
    p = ClaudeCLIProvider("claude-haiku-5-5", binary)
    assert "".join(_collect(p, [Message("user", "ping")])) == "pong ok"
    assert (p.timing.input_tokens, p.timing.output_tokens) == (12, 5)
    assert p.timing.done_at is not None


def test_auth_failure_raises(tmp_path, monkeypatch):
    binary = _stub(tmp_path, monkeypatch, [_result("Failed to authenticate", error=True)])
    with pytest.raises(ProviderError, match="Failed to authenticate"):
        _collect(ClaudeCLIProvider("claude-haiku-5-5", binary), [Message("user", "x")])


def test_missing_binary_raises(tmp_path):
    with pytest.raises(ProviderError, match="could not start"):
        _collect(ClaudeCLIProvider("m", str(tmp_path / "nope")), [Message("user", "x")])


def test_api_key_is_not_passed_to_child(tmp_path, monkeypatch):
    from freefall.providers.claude_cli import _child_env

    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    assert "ANTHROPIC_API_KEY" not in _child_env()
    assert os.environ["ANTHROPIC_API_KEY"] == "secret-value"


def test_claude_cli_needs_no_key_in_the_brain():
    from freefall.cli import _key_vendor, _vendor_has_key
    from freefall.config import Config

    assert _key_vendor("claude-cli:claude-haiku-5-5") is None
    assert _vendor_has_key(Config(), "claude-cli:claude-haiku-5-5")
    assert _key_vendor("anthropic:claude-haiku-5-5") == "anthropic"


def test_frames_go_to_stdin_as_image_blocks(tmp_path):
    from freefall.providers.claude_cli import build_input
    from freefall.types import Frame

    frame = Frame(jpeg=b"\xff\xd8fake", width=10, height=10, t=0.0)
    system, line = build_input([Message("system", "S"), Message("user", "click OK")], [frame])
    msg = json.loads(line)
    assert system == "S"
    blocks = msg["message"]["content"]
    assert [b["type"] for b in blocks] == ["image", "text"]
    assert blocks[0]["source"]["media_type"] == "image/jpeg"
    assert blocks[1]["text"] == "click OK"
    assert ClaudeCLIProvider("m", None).supports_images


def test_stdin_reaches_the_cli(tmp_path, monkeypatch):
    seen = tmp_path / "stdin.json"
    binary = _stub(tmp_path, monkeypatch, [_result("ok")], save=seen)
    _collect(ClaudeCLIProvider("m", binary), [Message("user", "hello")])
    assert json.loads(seen.read_text(encoding="utf-8"))["message"]["content"][-1]["text"] == "hello"


def test_slow_exit_after_result_is_not_a_failure(tmp_path, monkeypatch):
    binary = _stub(tmp_path, monkeypatch, [_delta("done"), _result("done")], sleep=10)
    assert "".join(_collect(ClaudeCLIProvider("m", binary), [Message("user", "x")])) == "done"


def test_exit_without_result_is_a_failure(tmp_path, monkeypatch):
    binary = _stub(tmp_path, monkeypatch, stderr="boom", code=3)
    with pytest.raises(ProviderError, match="exited with code 3"):
        _collect(ClaudeCLIProvider("m", binary), [Message("user", "x")])
