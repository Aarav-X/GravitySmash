"""Locale normalization, fallback chains, and environment detection.

Precedence (first non-empty value wins):
1. Explicit override (e.g. CLI ``--lang``).
2. Environment variables (``FREEFALL_UI_LANGUAGE``, then ``FREEFALL_LANG``).
3. Configured ``ui_language`` from TOML config.
4. OS locale environment (``LC_ALL``, ``LC_MESSAGES``, ``LANG``), then Python's
   ``locale.getlocale()`` (covers Windows when POSIX env vars are unset).
5. Default ``"en"``.
"""

from __future__ import annotations

import locale as _py_locale
import os
import re
from collections.abc import Collection, Mapping

DEFAULT_LOCALE = "en"

# BCP-47 tag: primary language (2-3 letters), optional script (4 letters) and/or
# region (2 letters or 3 digits).
_TAG_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z]{4})?(?:-(?:[a-z]{2}|\d{3}))?$")

# Canonical aliases for common POSIX / BCP-47 / macOS identifiers.
_ALIASES: dict[str, str] = {
    "zh": "zh-CN",
    "zh-cn": "zh-CN",
    "zh-sg": "zh-CN",
    "zh-hans": "zh-CN",
    "zh-hans-cn": "zh-CN",
    "zh-hans-sg": "zh-CN",
    "zh-tw": "zh-TW",
    "zh-hk": "zh-TW",
    "zh-mo": "zh-TW",
    "zh-hant": "zh-TW",
    "zh-hant-tw": "zh-TW",
    "zh-hant-hk": "zh-TW",
    "zh-hant-mo": "zh-TW",
}

# Secondary fallbacks before the canonical English catalog.
_PARENT_FALLBACKS: dict[str, str] = {
    "zh-TW": "zh-CN",
}

_AUTO_VALUES = frozenset({"", "auto", "detect", "system"})
_POSIX_DEFAULT_VALUES = frozenset({"c", "posix"})


def _strip_posix_modifiers(raw: str) -> str:
    """Turn ``zh_CN.UTF-8@euro`` or ``en_US:en`` into ``zh-cn`` / ``en-us``."""
    text = raw.strip()
    if ":" in text:
        text = text.split(":", 1)[0]
    text = text.split(".", 1)[0].split("@", 1)[0]
    return text.strip().replace("_", "-").lower()


def normalize_locale(raw: str | None, *, strict: bool = False) -> str:
    """Canonicalize a locale tag, or return ``""`` for auto/unset.

    Examples:
        ``"zh_CN.UTF-8"`` -> ``"zh-CN"``
        ``"zh-Hans"`` -> ``"zh-CN"``
        ``"en_US"`` -> ``"en"``
        ``"auto"`` / ``""`` -> ``""``

    With ``strict=True``, raises ``ValueError`` on malformed tags (for config
    and CLI validation). With ``strict=False``, malformed OS env values become
    ``""`` so a strange ``LANG`` variable never breaks the CLI.
    """
    if raw is None:
        return ""
    cleaned = _strip_posix_modifiers(raw)
    if cleaned in _AUTO_VALUES:
        return ""
    if cleaned in _POSIX_DEFAULT_VALUES:
        return DEFAULT_LOCALE
    if cleaned in _ALIASES:
        return _ALIASES[cleaned]
    if not _TAG_RE.match(cleaned):
        if strict:
            raise ValueError(f"unknown ui_language {raw!r}: use a locale tag such as en or zh-CN, or auto")
        return ""
    parts = cleaned.split("-")
    primary = parts[0]
    if primary == "en":
        return DEFAULT_LOCALE
    if len(parts) == 1:
        return primary
    formatted = [primary]
    for sub in parts[1:]:
        if len(sub) == 4:
            formatted.append(sub.title())
        elif len(sub) == 2:
            formatted.append(sub.upper())
        else:
            formatted.append(sub)
    return "-".join(formatted)


def fallback_chain(locale: str) -> tuple[str, ...]:
    """Ordered lookup chain ending in ``"en"`` without duplicates."""
    normalized = normalize_locale(locale) or DEFAULT_LOCALE
    chain: list[str] = [normalized]
    parent = _PARENT_FALLBACKS.get(normalized)
    if parent and parent not in chain:
        chain.append(parent)
    if "-" in normalized:
        primary = normalized.split("-", 1)[0]
        mapped_primary = _ALIASES.get(primary, primary)
        if mapped_primary not in chain:
            chain.append(mapped_primary)
    if DEFAULT_LOCALE not in chain:
        chain.append(DEFAULT_LOCALE)
    return tuple(chain)


def detect_system_locale(env: Mapping[str, str] | None = None) -> str:
    """Detect the OS UI locale from POSIX env vars or ``locale.getlocale()``."""
    source = os.environ if env is None else env
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = source.get(var, "").strip()
        if not val:
            continue
        code = normalize_locale(val, strict=False)
        if code:
            return code
    # Fall back to Python's platform locale only when reading the real process env.
    if env is None:
        try:
            sys_lang = _py_locale.getlocale()[0]
        except ValueError:
            sys_lang = None
        if sys_lang:
            code = normalize_locale(sys_lang, strict=False)
            if code:
                return code
    return DEFAULT_LOCALE


def match_supported(candidate: str, supported: Collection[str]) -> str:
    """Pick the best matching catalog from ``supported`` for ``candidate``."""
    by_lower = {code.lower(): code for code in supported}
    for item in fallback_chain(candidate):
        if item.lower() in by_lower:
            return by_lower[item.lower()]
    return DEFAULT_LOCALE


def resolve_locale(
    *,
    explicit: str | None = None,
    config_lang: str | None = None,
    env: Mapping[str, str] | None = None,
    supported: Collection[str] | None = None,
) -> str:
    """Resolve the effective UI locale using the documented precedence order."""
    source = os.environ if env is None else env
    chosen = ""
    for raw in (
        explicit,
        source.get("FREEFALL_UI_LANGUAGE"),
        source.get("FREEFALL_LANG"),
        config_lang,
    ):
        if raw is None:
            continue
        raw_stripped = raw.strip()
        if not raw_stripped:
            continue
        if _strip_posix_modifiers(raw_stripped) in _AUTO_VALUES:
            chosen = detect_system_locale(source)
            break
        code = normalize_locale(raw_stripped, strict=False)
        if code:
            chosen = code
            break
    if not chosen:
        chosen = detect_system_locale(source)
    if supported is not None:
        return match_supported(chosen, supported)
    return chosen or DEFAULT_LOCALE
