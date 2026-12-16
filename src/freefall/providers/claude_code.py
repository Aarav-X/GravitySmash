"""Plan with Claude Code: `claude-code:haiku`, or `claude-code:` for its own default model.

Each step runs the official `claude` CLI once, headless, with the sign-in it
already has; Freefall never reads its credentials. The model must only write
command lines, so the CLI gets no tools, no MCP servers, no user settings, an
empty working folder and a trimmed environment. A tool it starts anyway ends
the step (fail closed). The lines go through the same parser, safety gate and
mode as every other provider. The instructions go in a private file and the
request on stdin: other users can read a command line.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import tempfile
from pathlib import Path
from typing import Any, AsyncIterator, Sequence

from .base import Frame, Message, ProviderError, StreamTiming, ToolSpec
from .chatgpt import _LIVE_PIDS, _candidate_dirs, _path_dirs, _safe_owner, child_env, trusted_executable

TURN_TIMEOUT_S = 120
RULES = (
    "You are the planner inside Freefall, a screen agent. Reply only with Freefall command lines, one per line, "
    "as described below: no prose, no Markdown, no tools. Freefall runs each line and shows you the next screenshot."
)


def find_claude(env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path of the installed CLI, with the same trust rules as Codex. Never installs."""
    env = dict(os.environ) if env is None else env
    for folder in dict.fromkeys([*_candidate_dirs(home or Path.home()), *_path_dirs(env)]):
        if _safe_owner(Path(folder)) and (found := trusted_executable(os.path.join(folder, "claude"))):
            return found
    return None


def command(cli: str, model: str, system: str) -> list[str]:
    argv = [cli, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    argv += ["--include-partial-messages", "--tools", "", "--strict-mcp-config", "--setting-sources", ""]
    argv += ["--disable-slash-commands", "--no-session-persistence", "--system-prompt-file", system]
    return argv if model in ("", "default") else [*argv, "--model", model]


def request(text: str, images: Sequence[Frame]) -> bytes:
    content: list[dict] = []
    for f in images:
        data = base64.b64encode(f.jpeg).decode()
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}})
    content.append({"type": "text", "text": text})
    return (json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n").encode()


def read_event(e: dict) -> tuple[str, str]:
    """One output line -> ("text" | "tool" | "error" | "", value)."""
    inner = e.get("event") or {}
    if e.get("type") == "stream_event" and inner.get("type") == "content_block_delta":
        return "text", str((inner.get("delta") or {}).get("text") or "")
    if e.get("type") == "stream_event" and inner.get("type") == "content_block_start":
        block = inner.get("content_block") or {}
        if "tool_use" in str(block.get("type")):
            return "tool", str(block.get("name") or "a tool")
    if e.get("type") == "result" and e.get("is_error"):
        return "error", str(e.get("result") or e.get("subtype"))
    return "", ""


class ClaudeCodeProvider:
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, cli: str | None = None):
        self.model = model
        self.name = f"claude-code:{model}"
        self.cli = cli
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        self.timing = StreamTiming()
        cli = self.cli or find_claude()
        if cli is None:
            raise ProviderError("Claude Code is not installed (no trusted `claude` command found)")
        system = "\n\n".join([RULES, *(m.content for m in messages if m.role == "system" and m.content)])
        convo = [m for m in messages if m.role != "system" and m.content]
        text = convo[0].content if len(convo) == 1 else "\n\n".join(f"[{m.role}]\n{m.content}" for m in convo)
        # Owner-only folders: the CLI works in an empty one, so it sees no project of the user's.
        with tempfile.TemporaryDirectory(prefix="freefall-") as private:
            rules, folder = Path(private, "system.txt"), Path(private, "work")
            rules.write_text(system, encoding="utf-8")
            folder.mkdir()
            try:
                p = await asyncio.create_subprocess_exec(
                    *command(cli, self.model, str(rules)),
                    cwd=folder,
                    env=child_env(cli),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    limit=32 << 20,
                    start_new_session=True,
                )
            except OSError as exc:
                raise ProviderError(f"could not start Claude Code ({exc.strerror or exc})") from exc
            _LIVE_PIDS.add(p.pid)
            noise = asyncio.create_task(p.stderr.read())
            deadline = asyncio.get_running_loop().time() + TURN_TIMEOUT_S
            wrote = False
            try:
                try:
                    async with asyncio.timeout_at(deadline):
                        p.stdin.write(request(text, images))
                        await p.stdin.drain()
                    p.stdin.close()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # it already stopped: its output says why
                while True:
                    # Never around the yield below: that would cancel the brain's own task.
                    async with asyncio.timeout_at(deadline):
                        raw = await p.stdout.readline()
                    if not raw:
                        break
                    self.timing.mark_headers()
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    what, value = read_event(event) if isinstance(event, dict) else ("", "")
                    if what == "tool":
                        raise ProviderError(f"Claude Code started {value}, which Freefall does not allow")
                    if what == "error":
                        raise ProviderError(f"Claude Code: {value[:300]}")
                    if value:
                        self.timing.mark_token()
                        wrote = True
                        yield value
                if not wrote:
                    async with asyncio.timeout_at(deadline):
                        code = await p.wait()
                    raise ProviderError(f"Claude Code gave no answer (exit {code})")
            except TimeoutError as exc:
                raise ProviderError(f"Claude Code took longer than {TURN_TIMEOUT_S} s") from exc
            finally:
                self.timing.mark_done()
                noise.cancel()
                _LIVE_PIDS.discard(p.pid)
                if p.returncode is None:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)  # the CLI and whatever it started
                    except ProcessLookupError:
                        pass
                    await p.wait()


def create(model: str, config: Any) -> ClaudeCodeProvider:
    return ClaudeCodeProvider(model)
