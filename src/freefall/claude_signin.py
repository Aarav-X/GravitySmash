"""Sign in with a Claude Console account instead of an Anthropic API key.

Anthropic's `ant` CLI does the sign-in: `ant auth login` opens the browser,
the user signs in (or creates a Console account), picks an organization and
approves, and `ant` keeps the credential in its own store for this Windows
user (%APPDATA%\\Anthropic). Freefall never reads that store: for each
request it asks `ant auth print-credentials --access-token` for a
short-lived token, which `ant` renews when it needs to, and sends it as
`Authorization: Bearer` only to Anthropic's own API (never to a custom base
URL, a proxy or another vendor).

This is a Claude Console (API) account, billed per use to that organization.
A claude.ai Pro or Max plan does not pay for API use; Max, Ultra and Team
plans include monthly API credits the user can claim on claude.ai under
Settings > Billing.

The Windows installer bundles `ant.exe` in brain\\ant\\ (pinned by SHA-256 in
build-msi.ps1). Elsewhere an `ant.exe` on PATH is used; never a bare `ant`,
which on Windows can be Apache Ant's ant.bat.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ANTHROPIC_API = "https://api.anthropic.com/v1"
# A token is asked for again after this long; `ant` renews it when needed.
TOKEN_REUSE_SECONDS = 240.0
# "token" -> (when it was asked for, the token)
_cache: dict[str, tuple[float, str]] = {}


class SignInError(Exception):
    pass


def ant_path() -> Path | None:
    """The bundled ant.exe next to the brain's Python, else ant.exe on PATH."""
    bundled = Path(sys.executable).resolve().parent.parent / "ant" / "ant.exe"
    if sys.platform == "win32" and bundled.is_file():
        return bundled
    found = shutil.which("ant.exe") if sys.platform == "win32" else None
    return Path(found) if found else None


def _env() -> dict[str, str]:
    # A key or token in the environment would win inside `ant`; the sign-in is
    # what is asked for here.
    env = dict(os.environ)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        env.pop(name, None)
    return env


def _looks_like_token(text: str) -> bool:
    return 20 <= len(text) <= 8192 and text.isascii() and text.isprintable() and " " not in text


def access_token(*, fresh: bool = False, run=subprocess.run) -> str | None:
    """A current access token, or None when there is no `ant` or no sign-in.
    The token is never logged or written anywhere by Freefall."""
    now = time.monotonic()
    held = _cache.get("token")
    if not fresh and held and now - held[0] < TOKEN_REUSE_SECONDS:
        return held[1]
    ant = ant_path()
    if ant is None:
        return None
    try:
        done = run(
            [str(ant), "auth", "print-credentials", "--access-token"],
            capture_output=True,
            text=True,
            timeout=60,
            env=_env(),
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    token = (done.stdout or "").strip()
    if done.returncode != 0 or not _looks_like_token(token):
        _cache.clear()
        return None
    _cache["token"] = (now, token)
    return token


def forget_cached_token() -> None:
    _cache.clear()


def signed_in(run=subprocess.run) -> bool:
    return access_token(run=run) is not None


def login(run=subprocess.run) -> int:
    """Run `ant auth login` in this console: it opens the browser and waits for
    the approval. Returns its exit code (127: no ant.exe)."""
    ant = ant_path()
    if ant is None:
        return 127
    forget_cached_token()
    try:
        return run([str(ant), "auth", "login"], env=_env()).returncode
    except (OSError, subprocess.SubprocessError):
        return 1
