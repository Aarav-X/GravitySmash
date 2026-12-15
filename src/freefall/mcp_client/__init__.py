"""Client bridge to external MCP servers. Their tools are untrusted: every call is
risk-assessed (`ExternalToolPolicy`), confirmed by the caller when needed, and results are
sanitised before the model sees them."""

from __future__ import annotations

import asyncio
import re
from contextlib import AsyncExitStack

from ..types import ToolSpec
from .config import ServerConfig, load_servers
from .policy import ExternalToolPolicy

__all__ = [
    "ServerConfig",
    "load_servers",
    "ExternalToolPolicy",
    "McpClientPool",
    "ExternalToolDenied",
    "ExternalToolError",
    "sanitize",
]

MAX_RESULT_CHARS = 8000
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f‪-‮⁦-⁩]")


class ExternalToolDenied(PermissionError):
    """Policy denied the call, or the confirm hook refused it."""


class ExternalToolError(RuntimeError):
    """The external server reported an error, timed out or is unreachable."""


def sanitize(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    text = _CONTROL.sub("", str(text)).replace("\r\n", "\n").replace("\r", "\n")
    return text if len(text) <= limit else text[:limit] + f"\n[truncated {len(text) - limit} chars]"


def split_name(name: str):
    if not name.startswith("mcp__") or "__" not in name[5:]:
        raise ExternalToolDenied(f"not an external tool name: {name!r}")
    server, tool = name[5:].split("__", 1)
    return server, tool


class McpClientPool:
    def __init__(self, servers, *, policy=None, call_timeout=60.0, connect_timeout=20.0):
        self.servers = {s.name: s for s in servers}
        self.policy = policy or ExternalToolPolicy()
        self.call_timeout = call_timeout
        self.connect_timeout = connect_timeout
        self.errors: dict[str, str] = {}  # server -> why it could not connect (no secrets)
        self._sessions: dict[str, object] = {}
        self._tools: dict[str, tuple[str, object]] = {}  # namespaced -> (server, mcp Tool)
        self._stack = AsyncExitStack()
        self._lock = asyncio.Lock()

    async def _open(self, cfg: ServerConfig):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import get_default_environment, stdio_client
        from mcp.client.streamable_http import streamablehttp_client

        if cfg.transport == "stdio":
            # Minimal allow-list env (never the parent's secrets) plus what the config declares.
            params = StdioServerParameters(
                command=cfg.command, args=list(cfg.args), env={**get_default_environment(), **cfg.env}
            )
            streams = await self._stack.enter_async_context(stdio_client(params))
            read, write = streams
        else:
            read, write, _ = await self._stack.enter_async_context(
                streamablehttp_client(cfg.url, headers=cfg.headers or None)
            )
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        return session

    async def _connect(self, name):
        async with self._lock:
            if name not in self._sessions:
                try:
                    self._sessions[name] = await asyncio.wait_for(self._open(self.servers[name]), self.connect_timeout)
                except Exception as exc:  # noqa: BLE001 - one bad server must not break the rest
                    self.errors[name] = type(exc).__name__
                    raise ExternalToolError(f"mcp server {name!r} unavailable ({type(exc).__name__})") from None
            return self._sessions[name]

    async def list_tools(self):
        """Connect lazily and return [(namespaced_name, mcp Tool)]; unreachable servers are skipped."""
        for name in self.servers:
            if any(s == name for s, _ in self._tools.values()):
                continue
            try:
                session = await self._connect(name)
                result = await asyncio.wait_for(session.list_tools(), self.connect_timeout)
            except Exception as exc:  # noqa: BLE001
                self.errors.setdefault(name, type(exc).__name__)
                continue
            for tool in result.tools:
                self._tools[f"mcp__{name}__{tool.name}"] = (name, tool)
        return [(n, t) for n, (_, t) in self._tools.items()]

    async def tool_specs(self) -> list[ToolSpec]:
        await self.list_tools()
        return [
            ToolSpec(n, sanitize(f"[external: {srv}] {t.description or ''}", 1000), dict(t.inputSchema or {}))
            for n, (srv, t) in self._tools.items()
        ]

    async def call(self, name, args, confirm=None) -> str:
        """Run one external tool. `confirm(tool_name, args, risk_hint)` is awaited (bool) whenever the
        policy says confirm; with no hook, such calls are refused. Returns sanitised text."""
        args = args or {}
        await self.list_tools()
        server, tool = self._tools.get(name) or (None, None)
        if tool is None:
            raise ExternalToolDenied(f"unknown external tool {name!r}")
        verdict = self.policy.assess(name, args, tool.description or "")
        if verdict.action == "deny":
            raise ExternalToolDenied(verdict.reason)
        if verdict.action == "confirm":
            ok = confirm is not None and await confirm(name, args, verdict.reason)
            if ok is not True:
                raise ExternalToolDenied(f"not confirmed: {verdict.reason}")
        session = await self._connect(server)
        try:
            result = await asyncio.wait_for(session.call_tool(tool.name, args), self.call_timeout)
        except TimeoutError:
            raise ExternalToolError(f"{name} timed out after {self.call_timeout:g}s") from None
        except Exception as exc:  # noqa: BLE001
            raise ExternalToolError(f"{name} failed ({type(exc).__name__})") from None
        text = "\n".join(c.text if getattr(c, "type", "") == "text" else f"[{getattr(c, 'type', 'content')} omitted]" for c in result.content)
        if result.isError:
            raise ExternalToolError(sanitize(text) or f"{name} reported an error")
        return sanitize(text)

    async def close(self):
        stack, self._stack = self._stack, AsyncExitStack()
        self._sessions.clear()
        self._tools.clear()
        try:
            await stack.aclose()
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - child already gone is fine
            pass
