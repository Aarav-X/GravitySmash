"""Provider registry: "vendor:model" -> Provider instance (lazy imports)."""

from __future__ import annotations

import importlib
import inspect
from typing import Any, Sequence

from ..config import Config, split_spec
from .base import Frame, Message, Provider, ProviderError, StreamTiming, ToolSpec, is_retryable_error

__all__ = [
    "get_provider",
    "resolve_fallback",
    "resolve_fallbacks",
    "VENDORS",
    "Provider",
    "Message",
    "Frame",
    "ToolSpec",
    "StreamTiming",
    "ProviderError",
    "is_retryable_error",
]

# vendor alias -> module name inside freefall.providers
VENDORS: dict[str, str] = {
    "openai": "openai_responses",
    "openai-responses": "openai_responses",
    "openai-realtime": "openai_realtime",
    "realtime": "openai_realtime",
    "anthropic": "anthropic",
    "claude": "anthropic",
    "gemini": "gemini",
    "google": "gemini",
    "gemini-live": "gemini_live",
    "gemini-computer-use": "gemini_computer_use",
    "openrouter": "openrouter",
    "deepseek": "deepseek",
    "vercel": "vercel",
    "openai-compatible": "openai_compatible",
    "ollama": "openai_compatible",
    "lmstudio": "openai_compatible",
    "vllm": "openai_compatible",
    "chatgpt": "chatgpt",
    "codex": "chatgpt",
    "fake": "fake",
}


def instantiate(module: Any, suffix: str, rest: str, config: Config, **extra: Any) -> Any:
    """Call module.create(rest, config) or fall back to a `*<suffix>` class."""
    create = getattr(module, "create", None)
    if callable(create):
        return create(rest, config, **extra) if extra else create(rest, config)
    for _, cls in inspect.getmembers(module, inspect.isclass):
        if cls.__module__ == module.__name__ and cls.__name__.endswith(suffix):
            params = inspect.signature(cls).parameters
            kwargs: dict[str, Any] = {}
            if "model" in params:
                kwargs["model"] = rest
            if "config" in params:
                kwargs["config"] = config
            kwargs.update({k: v for k, v in extra.items() if k in params})
            return cls(**kwargs)
    raise ValueError(f"{module.__name__} has no create() or *{suffix} class")


def get_provider(spec: str, config: Config | None = None) -> Provider:
    config = config or Config()
    vendor, model = split_spec(spec)
    mod_name = VENDORS.get(vendor)
    if mod_name is None:
        raise ValueError(f"unknown provider vendor {vendor!r}; known: {', '.join(sorted(VENDORS))}")
    if not model and vendor not in ("fake", "chatgpt", "codex"):  # chatgpt: = Codex's default model
        raise ValueError(f"provider spec {spec!r} needs a model, e.g. {vendor}:<model>")
    try:
        module = importlib.import_module(f"{__name__}.{mod_name}")
    except ModuleNotFoundError as exc:
        raise ValueError(f"provider {vendor!r} is not available in this build ({exc.name})") from exc
    extra = {"vendor": vendor} if mod_name == "openai_compatible" else {}
    return instantiate(module, "Provider", model, config, **extra)


def resolve_fallback(spec: str, config: Config | None = None) -> tuple[Provider | None, str | None]:
    """Build one fallback provider, or return why it is skipped.

    A missing key skips the fallback before any request. The key vendor comes
    from the same table the app uses for "No key for <provider>". Reasons
    never echo key values; provider errors are scrubbed as a backstop.
    """
    cfg = config or Config()
    spec = spec.strip()
    if not spec:
        return None, "empty provider spec"
    from ..cli import _key_vendor
    from ..server.dispatch import MissingKey

    key_vendor = _key_vendor(spec)
    if key_vendor is not None and cfg.api_key(key_vendor) is None:
        envs = cfg.key_envs.get(key_vendor) or [key_vendor.upper() + "_API_KEY"]
        return None, str(MissingKey(key_vendor, envs[0]))
    try:
        return get_provider(spec, cfg), None
    except (ValueError, ProviderError) as exc:
        from ..redact import error_text

        return None, error_text(exc, limit=200)


def resolve_fallbacks(
    specs: Sequence[str], config: Config | None = None
) -> list[tuple[str, Provider | None, str | None]]:
    """Resolve each spec in order; skipped entries carry their reason."""
    return [(spec, *resolve_fallback(spec, config)) for spec in specs]
