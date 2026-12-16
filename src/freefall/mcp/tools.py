"""Stdio MCP client registry for calling external MCP servers as gated tools."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


@dataclass
class MCPServerConfig:
    """Configuration and per-tool permissions for one stdio MCP server."""

    name: str
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    enabled_tools: set[str] = field(default_factory=set)
    read_only_tools: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class ToolSpec:
    """An enabled MCP tool exposed to the planner."""

    name: str
    server: str
    tool_name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    read_only: bool = False


def _extract_text(result: Any) -> str:
    """Flatten MCP CallToolResult content blocks into plain text."""
    parts: list[str] = []
    for item in getattr(result, "content", None) or ():
        text = getattr(item, "text", None)
        if text is not None:
            parts.append(str(text))
        else:
            parts.append(str(item))
    return "\n".join(parts).strip()


class MCPToolRegistry:
    """Manages stdio MCP servers, per-tool enablement, and tool execution.

    Every tool starts disabled and consequential (confirmed by the safety gate)
    until the user explicitly enables it or marks it read-only.
    """

    def __init__(self) -> None:
        self._servers: dict[str, MCPServerConfig] = {}
        self._discovered: dict[str, dict[str, ToolSpec]] = {}

    def add_server(
        self,
        name: str,
        command: str,
        args: list[str] | tuple[str, ...] = (),
        env: dict[str, str] | None = None,
    ) -> MCPServerConfig:
        cfg = MCPServerConfig(name=name, command=command, args=list(args), env=env)
        self._servers[name] = cfg
        self._discovered.setdefault(name, {})
        return cfg

    def _server(self, server_name: str) -> MCPServerConfig:
        if server_name not in self._servers:
            raise KeyError(f"unknown MCP server: {server_name}")
        return self._servers[server_name]

    def _params(self, cfg: MCPServerConfig) -> StdioServerParameters:
        return StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.env)

    async def list_server_tools(self, server_name: str) -> list[ToolSpec]:
        """Connect over stdio, discover tools, and keep all disabled by default."""
        cfg = self._server(server_name)
        async with stdio_client(self._params(cfg)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                resp = await session.list_tools()
        specs: dict[str, ToolSpec] = {}
        for t in getattr(resp, "tools", None) or ():
            qualified = f"{server_name}.{t.name}"
            specs[t.name] = ToolSpec(
                name=qualified,
                server=server_name,
                tool_name=t.name,
                description=getattr(t, "description", "") or "",
                input_schema=dict(getattr(t, "inputSchema", None) or {}),
                read_only=t.name in cfg.read_only_tools,
            )
        self._discovered[server_name] = specs
        return list(specs.values())

    def enable_tool(self, server_name: str, tool_name: str, *, enabled: bool = True) -> None:
        cfg = self._server(server_name)
        if enabled:
            cfg.enabled_tools.add(tool_name)
        else:
            cfg.enabled_tools.discard(tool_name)

    def set_read_only(self, server_name: str, tool_name: str, *, read_only: bool = True) -> None:
        cfg = self._server(server_name)
        if read_only:
            cfg.read_only_tools.add(tool_name)
        else:
            cfg.read_only_tools.discard(tool_name)
        if tool_name in self._discovered.get(server_name, {}):
            prev = self._discovered[server_name][tool_name]
            self._discovered[server_name][tool_name] = ToolSpec(
                name=prev.name,
                server=prev.server,
                tool_name=prev.tool_name,
                description=prev.description,
                input_schema=prev.input_schema,
                read_only=read_only,
            )

    def _resolve(self, name: str) -> tuple[MCPServerConfig, str]:
        """Resolve either `server.tool` or an unambiguous bare `tool` name."""
        if "." in name:
            server_name, tool_name = name.split(".", 1)
            cfg = self._servers.get(server_name)
            if cfg and tool_name in cfg.enabled_tools:
                return cfg, tool_name
        matches = [
            (cfg, name)
            for cfg in self._servers.values()
            if name in cfg.enabled_tools
        ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ValueError(f"ambiguous enabled tool {name!r}; qualify as server.tool")
        raise ValueError(f"tool {name!r} is not enabled")

    def is_enabled(self, name: str) -> bool:
        try:
            self._resolve(name)
            return True
        except ValueError:
            return False

    def is_read_only(self, name: str) -> bool:
        try:
            cfg, tool_name = self._resolve(name)
        except ValueError:
            return False
        return tool_name in cfg.read_only_tools

    def enabled_tools(self) -> list[ToolSpec]:
        out: list[ToolSpec] = []
        for server_name, cfg in self._servers.items():
            discovered = self._discovered.get(server_name, {})
            for tool_name in sorted(cfg.enabled_tools):
                if tool_name in discovered:
                    spec = discovered[tool_name]
                    out.append(
                        ToolSpec(
                            name=spec.name,
                            server=spec.server,
                            tool_name=spec.tool_name,
                            description=spec.description,
                            input_schema=spec.input_schema,
                            read_only=tool_name in cfg.read_only_tools,
                        )
                    )
                else:
                    out.append(
                        ToolSpec(
                            name=f"{server_name}.{tool_name}",
                            server=server_name,
                            tool_name=tool_name,
                            read_only=tool_name in cfg.read_only_tools,
                        )
                    )
        return out

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> tuple[str, bool]:
        """Execute an enabled tool over stdio; returns (text, is_error)."""
        cfg, tool_name = self._resolve(name)
        async with stdio_client(self._params(cfg)) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(tool_name, arguments or {})
        text = _extract_text(result)
        is_error = bool(getattr(result, "isError", False))
        return text, is_error
