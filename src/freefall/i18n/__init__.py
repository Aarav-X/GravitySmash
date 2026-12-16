"""Lightweight internationalization (i18n) for Freefall's Python CLI and brain.

Design goals:
- Zero external dependencies (stdlib only).
- Data-driven: every language is a single JSON file in ``src/freefall/locales/``.
- Safe fallback: missing keys or bad placeholders fall back to English (``en``).
- Predictable in tests: ``set_locale`` / ``locale_context`` manage active state
  cleanly using ``contextvars``.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from .catalog import (
    LOCALES_DIR,
    format_message,
    load_catalog,
    locale_metadata,
    lookup_template,
    supported_locales,
)
from .detect import (
    DEFAULT_LOCALE,
    detect_system_locale,
    fallback_chain,
    match_supported,
    normalize_locale,
    resolve_locale,
)

_current_locale: ContextVar[str] = ContextVar("freefall_ui_locale", default=DEFAULT_LOCALE)


def get_locale() -> str:
    """Return the active UI locale code (e.g. ``"en"`` or ``"zh-CN"``)."""
    return _current_locale.get()


def set_locale(
    locale: str | None = None,
    *,
    config_lang: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve and activate the UI locale for the current context."""
    resolved = resolve_locale(
        explicit=locale,
        config_lang=config_lang,
        env=env,
        supported=supported_locales(),
    )
    _current_locale.set(resolved)
    return resolved


@contextmanager
def locale_context(locale: str) -> Iterator[str]:
    """Temporarily switch the active UI locale inside a ``with`` block."""
    resolved = match_supported(locale, supported_locales())
    token = _current_locale.set(resolved)
    try:
        yield resolved
    finally:
        _current_locale.reset(token)


def t(key: str, *, locale: str | None = None, default: str | None = None, **kwargs: Any) -> str:
    """Translate ``key`` in the active (or explicit) locale with optional placeholders."""
    active = match_supported(locale, supported_locales()) if locale is not None else get_locale()
    return format_message(key, active, default=default, **kwargs)


__all__ = [
    "DEFAULT_LOCALE",
    "LOCALES_DIR",
    "detect_system_locale",
    "fallback_chain",
    "format_message",
    "get_locale",
    "load_catalog",
    "locale_context",
    "locale_metadata",
    "lookup_template",
    "match_supported",
    "normalize_locale",
    "resolve_locale",
    "set_locale",
    "supported_locales",
    "t",
]
