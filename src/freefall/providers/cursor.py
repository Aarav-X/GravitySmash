"""Cursor plan provider: a registered planner that refuses to run.

`cursor:` is the Cursor-subscription counterpart of `chatgpt:`. People with a
Cursor plan would plan clicks without a separate model API key, through the
`agent` CLI they already signed in with.

What Freefall does and does not do here:

- It looks for `agent` the way it looks for `codex`: an absolute `cursor_bin`
  / FREEFALL_CURSOR_BIN, otherwise the usual install folders and absolute PATH
  entries. On POSIX the file passes Codex's `trusted_executable` check; on
  Windows it passes a native owner and DACL check. Freefall never installs or
  downloads it, and never reads Cursor credentials.
- It does not start that binary. The current Cursor CLI cannot prove, before a
  turn, that shell, file writes, MCP, web fetch and sub-agents are off. Cursor
  documents its sandbox as best-effort. `stream()` raises ProviderError and
  creates no process. A test may inject a proof and command lines; `create()`
  never does, and the real binary is never treated as proven.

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

# Well-known SIDs that must not get write on a trusted CLI (string form for tests).
_UNTRUSTED_WRITE_SIDS = frozenset(
    {
        "S-1-1-0",  # Everyone
        "S-1-5-11",  # Authenticated Users
        "S-1-5-32-545",  # Users
    }
)
_TRUSTED_OWNER_SIDS = frozenset(
    {
        "S-1-5-18",  # SYSTEM
        "S-1-5-32-544",  # Administrators
    }
)
_WRITE_MASK = 0x00120116  # FILE_GENERIC_WRITE


class LockdownProof(Protocol):
    """True only when shell, writes, MCP, web and sub-agents are off before the turn."""

    def proven(self) -> bool:
        """Whether that proof has already been checked."""


class Unproven:
    """The real CLI: no proof is available, so the provider must not run it."""

    def proven(self) -> bool:
        return False


def ownership_issue() -> str | None:
    """Platforms with no trustworthy owner check (not Windows, not POSIX)."""
    if sys.platform == "win32":
        return None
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


def _current_user_sid_string() -> str | None:
    if sys.platform != "win32":
        return None
    try:
        import win32api
        import win32security
    except ImportError:
        return None
    token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32security.TOKEN_QUERY)
    try:
        user, _domain = win32security.GetTokenInformation(token, win32security.TokenUser)
        return win32security.ConvertSidToStringSid(user)
    finally:
        win32api.CloseHandle(token)


def _windows_security(path: Path) -> tuple[str | None, bool]:
    """Owner SID string and whether untrusted principals may write. False on error."""
    if sys.platform != "win32":
        return None, False
    try:
        import win32security
    except ImportError:
        return None, False
    try:
        sd = win32security.GetFileSecurity(
            str(path),
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
    except OSError:
        return None, False
    except Exception as exc:  # pywintypes.error when the path is missing
        if exc.__class__.__module__ == "pywintypes":
            return None, False
        raise
    owner_sid = sd.GetSecurityDescriptorOwner()
    owner = win32security.ConvertSidToStringSid(owner_sid) if owner_sid else None
    dacl = sd.GetSecurityDescriptorDacl()
    if not dacl:
        return owner, True
    for index in range(dacl.GetAceCount()):
        (ace_type, _ace_flags), mask, ace_sid = dacl.GetAce(index)
        if ace_type != win32security.ACCESS_ALLOWED_ACE_TYPE:
            continue
        if not (mask & _WRITE_MASK):
            continue
        sid_str = win32security.ConvertSidToStringSid(ace_sid)
        if sid_str in _UNTRUSTED_WRITE_SIDS:
            return owner, False
    return owner, True


def _trusted_owner_windows(owner_sid: str | None, me: str | None) -> bool:
    if not owner_sid:
        return False
    if owner_sid in _TRUSTED_OWNER_SIDS:
        return True
    return me is not None and owner_sid == me


def _safe_owner_windows(path: Path) -> bool:
    owner, ok = _windows_security(path)
    if not ok:
        return False
    return _trusted_owner_windows(owner, _current_user_sid_string())


def _trusted_executable_windows(path: str | Path) -> str | None:
    p = Path(path)
    if not p.is_absolute():
        return None
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not real.is_file():
        return None
    me = _current_user_sid_string()
    for candidate in {p, real, p.parent, real.parent}:
        owner, ok = _windows_security(candidate)
        if not ok or not _trusted_owner_windows(owner, me):
            return None
    return str(p)


def trusted_executable(path: str | Path) -> str | None:
    """Trusted `agent` path on this OS, or None. Never runs the file."""
    if sys.platform == "win32":
        return _trusted_executable_windows(path)
    return chatgpt.trusted_executable(path)


def _safe_owner(path: Path) -> bool:
    if sys.platform == "win32":
        return _safe_owner_windows(path)
    return chatgpt._safe_owner(path)


def find_agent(config: Any = None, env: dict[str, str] | None = None, home: Path | None = None) -> str | None:
    """Absolute path to a trusted `agent` binary, or None. Looks only; never runs it."""
    if ownership_issue():
        return None
    env = os.environ if env is None else env
    explicit = (getattr(config, "cursor_bin", "") or env.get("FREEFALL_CURSOR_BIN") or "").strip()
    if explicit:
        path = os.path.expanduser(explicit)
        return trusted_executable(path) if os.path.isabs(path) else None
    seen: set[str] = set()
    names = _binary_names()
    for folder in [*_candidate_dirs(home or Path.home()), *chatgpt._path_dirs(env)]:
        folder_path = Path(folder)
        if folder in seen or not folder_path.is_dir() or not _safe_owner(folder_path):
            continue
        seen.add(folder)
        for name in names:
            found = trusted_executable(os.path.join(folder, name))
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
