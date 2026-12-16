"""Claude Code CLI as a provider: `claude-cli:<model>`, e.g. `claude-cli:claude-haiku-5-5`.

Runs the user's own installed `claude` binary in print mode with its existing
login (no API key). The binary gets no tools, no settings files, no slash
commands and no session saved. The request goes in on stdin as one
`stream-json` user message: screen frames as base64 image blocks, then the
conversation as text. Text deltas come back from `--output-format stream-json
--include-partial-messages`.

The CLI has no max-token flag, so `max_tokens` is ignored.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import AsyncIterator, Sequence

from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec

DEFAULT_SYSTEM = "You are Freefall's planner. Follow the instructions in the conversation exactly."
_FALLBACK_BIN = Path.home() / ".local" / "bin" / "claude"
_LINE_LIMIT = 8 * 1024 * 1024  # the init line alone can be several KB


def find_binary() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    return str(_FALLBACK_BIN) if _FALLBACK_BIN.exists() else None


def build_argv(binary: str, model: str, system: str) -> list[str]:
    return [
        binary,
        "-p",
        "--model",
        model,
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
        "--no-session-persistence",
        "--disable-slash-commands",
        "--setting-sources",
        "",
        "--system-prompt",
        system,
    ]


def build_prompt(messages: list[Message]) -> tuple[str, str]:
    """Return (system prompt, user prompt). Earlier turns are kept as a transcript."""
    system = "\n\n".join(m.content for m in messages if m.role == "system") or DEFAULT_SYSTEM
    turns = [m for m in messages if m.role != "system"]
    if len(turns) == 1 and turns[0].role == "user":
        return system, turns[0].content
    body = "\n\n".join(f"{'User' if m.role == 'user' else 'Assistant'}: {m.content}" for m in turns)
    return system, body


def build_input(messages: list[Message], images: Sequence[Frame]) -> tuple[str, bytes]:
    """Return (system prompt, one stream-json line for stdin). Images come before
    the text, as Anthropic recommends."""
    system, prompt = build_prompt(messages)
    content: list[dict] = [
        {"type": "image", "source": {"type": "base64", "media_type": f.mime, "data": f.b64()}} for f in images
    ]
    content.append({"type": "text", "text": prompt})
    line = {"type": "user", "message": {"role": "user", "content": content}}
    return system, (json.dumps(line) + "\n").encode("utf-8")


def _child_env() -> dict[str, str]:
    # Use the CLI's own login. An API key in the environment would take priority
    # and bill the Console account instead, so it is removed for this child only.
    env = dict(os.environ)
    env.pop("ANTHROPIC_API_KEY", None)
    return env


class ClaudeCLIProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, binary: str | None):
        self.model = model
        self.name = f"claude-cli:{model}"
        self._binary = binary
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        binary = self._binary or find_binary()
        if not binary:
            raise ProviderError("the claude CLI was not found; install Claude Code or set PATH")
        self.timing = StreamTiming()
        system, stdin_line = build_input(messages, images)
        try:
            proc = await asyncio.create_subprocess_exec(
                *build_argv(binary, self.model, system),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=_child_env(),
                limit=_LINE_LIMIT,
            )
        except OSError as exc:
            raise ProviderError(f"could not start the claude CLI: {exc.strerror or exc}") from exc
        assert proc.stdin and proc.stdout and proc.stderr
        proc.stdin.write(stdin_line)
        await proc.stdin.drain()
        proc.stdin.close()
        self.timing.mark_headers()
        result_error: str | None = None
        got_result = False
        try:
            async for raw in proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                kind = ev.get("type")
                if kind == "stream_event":
                    event = ev.get("event", {})
                    if event.get("type") == "content_block_delta":
                        delta = event.get("delta", {})
                        text = delta.get("text") if delta.get("type") == "text_delta" else None
                        if text:
                            self.timing.mark_token()
                            yield text
                elif kind == "result":
                    usage = ev.get("usage", {}) or {}
                    self.timing.input_tokens = usage.get("input_tokens")
                    self.timing.output_tokens = usage.get("output_tokens")
                    if ev.get("is_error"):
                        result_error = str(ev.get("result") or "unknown error")
                    got_result = True
                    break  # the result line is the last one; the reply is complete
        finally:
            if proc.returncode is None:
                try:
                    await asyncio.wait_for(proc.wait(), 2)
                except asyncio.TimeoutError:
                    proc.kill()  # slow to exit after its answer (or the brain stopped reading)
                    await proc.wait()
        if result_error is not None:
            raise ProviderError(f"Claude CLI error: {result_error}")
        # Once the result line arrived the reply is complete: an exit code from
        # our own kill of a slow-to-exit CLI is not a failure.
        if not got_result and proc.returncode not in (0, None):
            err = (await proc.stderr.read()).decode("utf-8", "replace").strip()
            raise ProviderError(f"Claude CLI exited with code {proc.returncode}: {err[:300]}")
        self.timing.mark_done()


def create(model: str, config) -> ClaudeCLIProvider:
    return ClaudeCLIProvider(model, find_binary())
