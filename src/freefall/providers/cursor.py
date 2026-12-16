"""Cursor plan provider: a registered planner that refuses to run.

`cursor:` is the Cursor-subscription counterpart of `chatgpt:`. People with a
Cursor plan would plan clicks without a separate model API key, through the
`agent` CLI they already signed in with.

What Freefall does and does not do here:

- It looks for `agent` the way it looks for `codex`: an absolute `cursor_bin`
  / FREEFALL_CURSOR_BIN, otherwise the usual install folders and absolute PATH
  entries. The file has to pass Codex's `trusted_executable` check. Freefall
  never installs or downloads it, and never reads Cursor credentials.
- It does not start that binary. The current Cursor CLI cannot prove, before a
  turn, that shell, file writes, MCP, web fetch and sub-agents are off. Cursor
  documents its sandbox as best-effort. `stream()` raises ProviderError and
  creates no process. A test may inject a proof and command lines; `create()`
  never does, and the real binary is never treated as proven.
- On Windows there is no `os.getuid`, so ownership cannot be checked. The CLI
  is not trusted there, same as Codex.

Lines from a proven test double are plain text, so they would go through the
same parser and safety gate as every other provider. Nothing in this module
imports or calls subprocess.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Protocol, Sequence

from ..types import Frame, Message, ToolSpec
from . import chatgpt
from .base import ProviderError, StreamTiming

REFUSAL = (
    "The Cursor CLI cannot prove that shell, file writes, MCP, web fetch and "
    "sub-agents are off, so Freefall will not use it. Nothing was sent."
)
OWNERSHIP = (
    "Freefall could not find a trusted Cursor CLI because file ownership checks "
    "are unavailable on this platform. Choose another provider."
)


class LockdownProof(Protocol):
    """True only when shell, writes, MCP, web and sub-agents are off before the turn."""

    def proven(self) -> bool:
        """Whether that proof has already been checked."""


class Unproven:
    """The real CLI: no proof is available, so the provider must not run it."""

    def proven(self) -> bool:
        return False


def ownership_issue() -> str | None:
    """Windows needs a native ownership check before we can trust a CLI.

    Checks for `os.getuid` and does not call it. Calling it is Codex's
    `trusted_executable`, and only after this returns None.
    """
    if not hasattr(os, "getuid"):
        return OWNERSHIP
    return None


def _candidate_dirs(home: Path) -> list[str]:
    """Codex's install folders, plus `~/.cursor/bin`, where `agent` may live."""
    dirs = list(chatgpt._candidate_dirs(home))
    extra = str(home / ".cursor" / "bin")
    if extra not in dirs:
        dirs.append(extra)
    return dirs


def _binary_names() -> tuple[str, ...]:
    if sys.platform == "win32":
        return ("agent.exe", "agent.cmd", "agent")
    return ("agent",)


def find_agent(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to a trusted `agent` binary, or None. Looks only; never runs it.

    An explicit `cursor_bin` / FREEFALL_CURSOR_BIN must be an absolute path to
    a trusted executable, and nothing else is tried. Otherwise the usual install
    folders come first, then absolute PATH folders. Every candidate passes
    Codex's `trusted_executable`. A found path is still not a reason to spawn it.
    """
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    explicit = (getattr(config, "cursor_bin", "") or env.get("FREEFALL_CURSOR_BIN") or "").strip()
    if explicit:
        path = os.path.expanduser(explicit)
        return chatgpt.trusted_executable(path) if os.path.isabs(path) else None
    seen: set[str] = set()
    names = _binary_names()
    for folder in [*_candidate_dirs(home or Path.home()), *chatgpt._path_dirs(env)]:
        if folder in seen or not chatgpt._safe_owner(Path(folder)):
            continue
        seen.add(folder)
        for name in names:
            found = chatgpt.trusted_executable(os.path.join(folder, name))
            if found:
                return found
    return None


class CursorProvider:
    """Registered Cursor planner. Refuses until a lockdown proof is injected."""

    supports_images = True
    supports_audio_in = False
    coordinate_space = "pixels"

    def __init__(
        self,
        model: str = "",
        *,
        agent_bin: str | None = None,
        proof: LockdownProof | None = None,
        lines: Sequence[str] | None = None,
    ):
        self.model = "" if model in ("", "default") else model
        self.name = f"cursor:{self.model or 'default'}"
        self.agent_bin = agent_bin
        self.proof = proof or Unproven()
        self._lines = lines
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
        try:
            if not self.proof.proven() or self._lines is None:
                raise ProviderError(REFUSAL)
            self.timing.mark_headers()
            for line in self._lines:
                text = line if str(line).endswith("\n") else f"{line}\n"
                self.timing.mark_token()
                yield text
        finally:
            self.timing.mark_done()


def create(model: str, config: Any) -> CursorProvider:
    """The public provider. Never injects a proof or command lines."""
    return CursorProvider(model, agent_bin=find_agent(config))
