"""Vercel AI Gateway: one key (AI_GATEWAY_API_KEY), models from many labs.

Spec `vercel:<provider/model>`, e.g. `vercel:google/gemini-3.1-flash-lite`.
The gateway speaks OpenAI Chat Completions at https://ai-gateway.vercel.sh/v1,
so frames travel as `image_url` parts. There is no default model yet: the
spec must name one (`freefall models --provider vercel --vision --tools` lists the
models that take images and call tools).

Freefall drives models with command lines (the brain grammar). When the brain passes
tools, they are sent as OpenAI function tools, and a streamed tool call comes
back as one command line (`click 120 340`), so it goes through the same parser
and safety gate as text.
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from ..commands import quote
from .base import ToolSpec
from .openai_compatible import OpenAICompatibleProvider

BASE_URL = "https://ai-gateway.vercel.sh/v1"
KEY_ENV = "AI_GATEWAY_API_KEY"
# Tool arguments that already hold a whole command line.
_LINE_ARGS = ("line", "command")


def _arg(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (int, float)):
        return str(value)
    return quote(str(value))


def tool_call_line(name: str, arguments: str, tools: Sequence[ToolSpec] = ()) -> str:
    """One command line for a function call: the verb, then its arguments in
    the order the tool declares them (numbers bare, text quoted)."""
    name = name.strip()
    try:
        args = json.loads(arguments) if arguments.strip() else {}
    except json.JSONDecodeError:
        args = {}
    if not isinstance(args, dict):
        args = {}
    for key in _LINE_ARGS:
        if isinstance(args.get(key), str) and len(args) == 1:
            return args[key].strip()
    spec = next((t for t in tools if t.name == name), None)
    order = list((spec.parameters.get("properties") or {}) if spec else ())
    order += [k for k in args if k not in order]
    parts = [name] + [_arg(args[k]) for k in order if k in args and args[k] is not None]
    return " ".join(parts)


class VercelProvider(OpenAICompatibleProvider):
    vendor = "vercel"
    _missing_key_error = f"no Vercel AI Gateway key (set {KEY_ENV})"
    _tool_call_line = staticmethod(tool_call_line)


def create(model: str, config) -> VercelProvider:
    return VercelProvider(model, config.api_key("vercel"), config.base_url("vercel") or BASE_URL)
