"""Scrub credentials from text before it is shown or logged.

Provider gateways sometimes echo the request back in an error: the key in a
`?key=` query, an `Authorization: Bearer ...` header, or the raw key in a
message. `redact` replaces every configured key value (the env vars the brain
reads keys from) and common token shapes with `[redacted]`, and keeps the rest
(status codes, error types, plain messages) so errors stay useful.
"""

from __future__ import annotations

import os
import re

MARK = "[redacted]"

# Env var names that hold keys, beyond the defaults in config.DEFAULT_KEY_ENVS.
# Config.set_key_env adds names chosen with --key-env or a config file.
_extra_envs: set[str] = set()
_SECRET_SUFFIXES = ("_API_KEY", "_KEY", "_TOKEN", "_SECRET")
_MIN_SECRET_LEN = 8  # shorter values are not keys and would scrub ordinary words

# Auth schemes beyond Bearer/Basic (compat gateways echo these back): after
# `Authorization:` the token is the word AFTER the scheme, not the scheme itself.
_AUTH_SCHEMES = (
    r"(?:Token|ApiKey|API-Key|OAuth|Digest|Negotiate|Hawk|Mutual|HOBA"
    r"|MAC|HMAC|AWS4-HMAC-SHA256|SCRAM-SHA-[0-9]+)"
)
_ALL_AUTH_SCHEMES = r"(?:Bearer|Basic|" + _AUTH_SCHEMES + r")"
_AUTH_KEY = r"(?:proxy[_-])?authorization"
_SECRET_KEYS = (
    r"(?:x[_-]goog[_-]api[_-]key|x[_-]api[_-]key|x[_-]auth[_-]token"
    r"|api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|id[_-]?token"
    r"|client[_-]?secret|api[_-]?secret)"
)
_URL_PARAM_KEYS = (
    r"(?:x[_-]goog[_-]api[_-]key|x[_-]api[_-]key|x[_-]auth[_-]token"
    r"|key|api[_-]?key|apikey|(?:access|refresh|auth|id)[_-]?token|token"
    r"|(?:client|api)[_-]?secret|secret)"
)
_CLOCK_TIME = (
    r"(?:[01]?\d|2[0-3]):[0-5]\d:[0-5]\d"
    r"(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"(?=$|[\s\"',;&}]|\)(?=$|[\s\"',;&}]))"
)
_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Quoted Authorization in JSON, Python dicts, or quoted headers: keep known scheme
    (
        re.compile(
            r"(\b"
            + _AUTH_KEY
            + r"[\"']?[ \t]*[:=](?:\s*(?=b?[\"'])|[ \t]*)b?([\"'])[ \t]*"
            + _ALL_AUTH_SCHEMES
            + r"[ \t]+)"
            r"(?=\S)(?:\\[^\r\n]|(?!\2)[^\\\r\n]){6,}(?=\2|$|\r|\n)",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Header tuples: ('Authorization', 'Token ...'), (b'authorization', b'Bearer ...')
    (
        re.compile(
            r"(\(\s*b?([\"'])" + _AUTH_KEY + r"\2\s*,\s*b?([\"'])[ \t]*" + _ALL_AUTH_SCHEMES + r"[ \t]+)"
            r"(?=\S)(?:\\[^\r\n]|(?!\3)[^\\\r\n]){6,}(?=\3\s*,?\s*\))",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Quoted Authorization with an unknown scheme or raw token: scrub the whole value
    (
        re.compile(
            r"(\b" + _AUTH_KEY + r"[\"']?[ \t]*[:=](?:\s*(?=b?[\"'])|[ \t]*)b?([\"'])[ \t]*)"
            r"(?!" + _ALL_AUTH_SCHEMES + r"\b)(?=\S)(?:\\[^\r\n]|(?!\2)[^\\\r\n])+(?=\2|$|\r|\n)",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Header tuples with an unknown Authorization scheme or raw token
    (
        re.compile(
            r"(\(\s*b?([\"'])" + _AUTH_KEY + r"\2\s*,\s*b?([\"'])[ \t]*)"
            r"(?!" + _ALL_AUTH_SCHEMES + r"\b)(?=\S)(?:\\[^\r\n]|(?!\3)[^\\\r\n])+(?=\3\s*,?\s*\))",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Standalone or unquoted Bearer <token>, Basic <token>.
    # Skip clock timestamps, URLs, and trailing label punctuation (e.g. "Basic usage: run").
    (
        re.compile(
            r"\b(Bearer|Basic)[ \t]+"
            r"(?!https?://)(?!" + _CLOCK_TIME + r")"
            r"[^\s\"',;&}]{5,}[^\s\"',;&}:?!]",
            re.I,
        ),
        r"\1 " + MARK,
    ),
    # Unquoted Authorization: <scheme> <token> — scrub the token, keep the scheme word,
    # so the unknown-scheme pattern below cannot eat the scheme and leave the token plain.
    (
        re.compile(
            r"(\b" + _AUTH_KEY + r"[\"']?[ \t]*[:=][ \t]*" + _AUTH_SCHEMES + r"[ \t]+)[^\s\"',;&}]{6,}",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Unquoted Authorization with an unknown scheme or raw token.
    (
        re.compile(
            r"(\b" + _AUTH_KEY + r"[\"']?[ \t]*[:=][ \t]*)(?!b?[\"'])(?!" + _ALL_AUTH_SCHEMES + r"\b)(?=\S)[^\r\n\"']+",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # ?key=... &api_key=... #access_token=...
    (re.compile(r"([?&;#]" + _URL_PARAM_KEYS + r"=)[^&#\s\"'<>]+", re.I), r"\1" + MARK),
    # Quoted credential fields: {"x-api-key": "..."}, {'secret': '...'}, secret="..."
    (
        re.compile(
            r"((?<![?&;#])\b(?:(?:" + _SECRET_KEYS + r"|secret)[\"']?[ \t]*[:=]|token[ \t]*=)"
            r"(?:\s*(?=b?[\"'])|[ \t]*)b?([\"'])[ \t]*)"
            r"(?=\S)(?:\\[^\r\n]|(?!\2)[^\\\r\n]){6,}(?=\2|$|\r|\n)",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Header tuples: ('x-api-key', '...'), (b'x-api-key', b'...')
    (
        re.compile(
            r"(\(\s*b?([\"'])(?:" + _SECRET_KEYS + r"|secret)\2\s*,\s*b?([\"'])[ \t]*)"
            r"(?=\S)(?:\\[^\r\n]|(?!\3)[^\\\r\n]){6,}(?=\3\s*,?\s*\))",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # Unquoted headers and assignments outside URLs: x-api-key: ..., secret=..., token=...
    (
        re.compile(
            r"((?<![?&;#])\b(?:"
            + _SECRET_KEYS
            + r"[\"']?[ \t]*[:=]|(?:secret|token)[\"']?[ \t]*=)[ \t]*)(?!b?[\"'])[^\s\"',;&}]{6,}",
            re.I,
        ),
        r"\1" + MARK,
    ),
    # OpenAI, OpenRouter, Anthropic, DashScope style: sk-..., sk-or-v1-..., sk-ant-...
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), MARK),
    # Vercel AI Gateway keys
    (re.compile(r"\bvck_[A-Za-z0-9_\-]{16,}"), MARK),
    # Google API keys
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), MARK),
    # JWTs: three base64url segments, the first carrying the {"alg"... header (eyJ...)
    (re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}"), MARK),
]


def remember_env(name: str) -> None:
    """Treat env var `name` as holding a secret from now on."""
    if name:
        _extra_envs.add(name)


def _secret_env_names() -> set[str]:
    from .config import DEFAULT_KEY_ENVS

    names = {n for envs in DEFAULT_KEY_ENVS.values() for n in envs} | _extra_envs
    names |= {k for k in os.environ if k.upper().endswith(_SECRET_SUFFIXES)}
    return names


def configured_secrets() -> list[str]:
    """Values of every key env var that is set, longest first."""
    values = {os.environ.get(n, "") for n in _secret_env_names()}
    return sorted((v for v in values if len(v) >= _MIN_SECRET_LEN), key=len, reverse=True)


def redact(text: str, extra: tuple[str, ...] | list[str] = ()) -> str:
    """`text` with configured key values, `extra` values and token shapes scrubbed."""
    if not text:
        return text
    # Longest first across BOTH sources: replacing a short prefix value first
    # would leave the tail of a longer secret it prefixes visible.
    values = sorted(
        {*configured_secrets(), *(v for v in extra if v and len(v) >= _MIN_SECRET_LEN)}, key=len, reverse=True
    )
    for value in values:
        if value in text:
            text = text.replace(value, MARK)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text
