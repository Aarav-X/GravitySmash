"""JSON message catalog loader and placeholder-safe formatter.

Catalogs live under ``src/freefall/locales/<locale>.json`` as flat UTF-8 JSON
objects mapping dotted message keys to format templates. Adding a new language
only requires adding one JSON file in that directory.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from .detect import DEFAULT_LOCALE, fallback_chain

LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"


@lru_cache(maxsize=1)
def supported_locales() -> tuple[str, ...]:
    """Locale codes backed by a JSON catalog under ``src/freefall/locales/``."""
    if not LOCALES_DIR.is_dir():
        return (DEFAULT_LOCALE,)
    codes = sorted(p.stem for p in LOCALES_DIR.glob("*.json") if p.is_file())
    if DEFAULT_LOCALE in codes:
        codes.remove(DEFAULT_LOCALE)
        codes.insert(0, DEFAULT_LOCALE)
    return tuple(codes) if codes else (DEFAULT_LOCALE,)


@lru_cache(maxsize=32)
def load_catalog(locale: str) -> dict[str, str]:
    """Load one locale JSON catalog; returns an empty dict if absent."""
    path = LOCALES_DIR / f"{locale}.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"locale catalog {path.name} must be a JSON object")
    return {str(k): str(v) for k, v in raw.items()}


def lookup_template(key: str, locale: str, default: str | None = None) -> str:
    """Find ``key`` along ``locale``'s fallback chain, ending in English."""
    for code in fallback_chain(locale):
        catalog = load_catalog(code)
        if key in catalog:
            return catalog[key]
    return key if default is None else default


def format_message(key: str, locale: str, default: str | None = None, **kwargs: Any) -> str:
    """Resolve and safely format ``key`` in ``locale``.

    If a localized template has a malformed placeholder, falls back to the
    English template rather than raising at runtime.
    """
    template = lookup_template(key, locale, default=default)
    if not kwargs:
        return template
    try:
        return template.format(**kwargs)
    except (KeyError, ValueError, IndexError):
        en_template = load_catalog(DEFAULT_LOCALE).get(key, default or key)
        try:
            return en_template.format(**kwargs)
        except (KeyError, ValueError, IndexError):
            return en_template


def locale_metadata() -> list[dict[str, str]]:
    """Return ``[{"code", "name", "english_name"}, ...]`` for all installed locales."""
    out: list[dict[str, str]] = []
    for code in supported_locales():
        cat = load_catalog(code)
        out.append(
            {
                "code": cat.get("meta.code", code),
                "name": cat.get("meta.name", code),
                "english_name": cat.get("meta.english_name", code),
            }
        )
    return out
