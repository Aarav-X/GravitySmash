"""API keys for the Windows Start menu entry, kept encrypted for this Windows user.

Freefall reads keys from the environment (config.py). On Windows the usual
way to put one there for good, `setx`, writes it in plain text to the
registry (HKCU\\Environment), where every program the user runs can read it.
The Start menu entry instead asks once, on first launch, and saves the key
here with Windows DPAPI (CryptProtectData): encrypted for this Windows user
account on this PC, unreadable to other accounts or on another PC.

    python -m freefall.winkeys status    exit 0 when a key is in the environment or saved,
                                         or a Claude Console sign-in works
    python -m freefall.winkeys setup     ask which service: the Claude Console sign-in
                                         (browser, freefall.claude_signin) or a key (not echoed); exit
                                         0 saved, 3 the offline demo was chosen, 1 cancelled
    python -m freefall.winkeys forget    delete every saved key

The brain (`freefall serve` on Windows) loads saved keys into its own
environment at start, only for variables that are not set already, and when
the configured planner has no key it plans with the saved service's default
model. Keys never pass through the launcher, a command line or a log.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# The services the first-launch setup offers: one key is enough to plan.
# vendor -> (label, where to get a key)
SERVICES: dict[str, tuple[str, str]] = {
    "openrouter": ("OpenRouter (one key, many models)", "https://openrouter.ai/keys"),
    "openai": ("OpenAI", "https://platform.openai.com/api-keys"),
    "anthropic": ("Anthropic (Claude)", "https://console.anthropic.com/settings/keys"),
    "gemini": ("Google Gemini", "https://aistudio.google.com/apikey"),
}
PREFERRED_FILE = "service.txt"
SUFFIX = ".dpapi"
# Ties each blob to Freefall: another program's DPAPI blob does not decrypt here.
ENTROPY = b"freefall api key v1"
EXIT_SAVED, EXIT_CANCELLED, EXIT_DEMO = 0, 1, 3


class KeyStoreError(Exception):
    pass


def store_dir(environ: dict | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Freefall" / "keys"


# ----------------------------------------------------------------- DPAPI
def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise KeyStoreError("saved keys need Windows (DPAPI)")
    import ctypes
    import ctypes.wintypes as wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [
        ctypes.POINTER(Blob),
        ctypes.c_void_p,  # description (in) / ppszDataDescr (out)
        ctypes.POINTER(Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(Blob),
    ]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    # The buffers stay referenced, so alive, until this function returns.
    buf_in = ctypes.create_string_buffer(data, len(data))
    buf_entropy = ctypes.create_string_buffer(ENTROPY, len(ENTROPY))
    data_in = Blob(len(data), ctypes.cast(buf_in, ctypes.POINTER(ctypes.c_char)))
    entropy = Blob(len(ENTROPY), ctypes.cast(buf_entropy, ctypes.POINTER(ctypes.c_char)))
    out = Blob()
    CRYPTPROTECT_UI_FORBIDDEN = 0x1
    if not fn(
        ctypes.byref(data_in), None, ctypes.byref(entropy), None, None, CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out)
    ):
        raise KeyStoreError(
            f"Windows could not {'encrypt' if protect else 'decrypt'} the key (error {ctypes.get_last_error()})"
        )
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(data: bytes) -> bytes:
    return _dpapi(data, True)


def unprotect(data: bytes) -> bytes:
    return _dpapi(data, False)


# ------------------------------------------------------------------ keys
def check_key(key: str) -> str:
    """The key as saved, or KeyStoreError in plain words."""
    key = key.strip()
    if not key:
        raise KeyStoreError("no key was pasted")
    if not key.isascii() or not key.isprintable() or any(c.isspace() for c in key):
        raise KeyStoreError("that does not look like an API key (it has spaces or unusual characters)")
    if not 16 <= len(key) <= 512:
        raise KeyStoreError("that does not look like an API key (too short or too long)")
    return key


def env_names(vendor: str) -> list[str]:
    from .config import DEFAULT_KEY_ENVS

    return DEFAULT_KEY_ENVS[vendor]


def save(vendor: str, key: str, environ: dict | None = None) -> Path:
    if vendor not in SERVICES:
        raise KeyStoreError(f"unknown service {vendor!r}")
    blob = protect(check_key(key).encode("ascii"))
    folder = store_dir(environ)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{vendor}{SUFFIX}"
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    os.replace(tmp, path)
    set_preferred(vendor, environ)
    return path


def saved(environ: dict | None = None) -> dict[str, str]:
    """vendor -> key for every saved key that decrypts. A blob that does not
    (another user's, a damaged file) is skipped, never shown."""
    folder = store_dir(environ)
    out = {}
    for vendor in SERVICES:
        path = folder / f"{vendor}{SUFFIX}"
        try:
            out[vendor] = check_key(unprotect(path.read_bytes()).decode("ascii"))
        except (OSError, KeyStoreError, UnicodeDecodeError):
            continue
    return out


def preferred(environ: dict | None = None) -> str | None:
    try:
        vendor = (store_dir(environ) / PREFERRED_FILE).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return vendor if vendor in SERVICES else None


def forget(environ: dict | None = None) -> int:
    folder = store_dir(environ)
    n = 0
    for path in [*(folder / f"{v}{SUFFIX}" for v in SERVICES), folder / PREFERRED_FILE]:
        try:
            path.unlink()
        except FileNotFoundError:
            continue  # nothing saved for this one
        n += path.suffix == SUFFIX
    return n


def env_has_key(environ: dict | None = None) -> bool:
    env = os.environ if environ is None else environ
    return any(env.get(name) for v in SERVICES for name in env_names(v))


def load_into_environ(environ: dict | None = None) -> list[str]:
    """Put saved keys into `environ` where their variable is not set yet.
    Returns the vendors loaded (names only, never keys)."""
    env = os.environ if environ is None else environ
    loaded = []
    for vendor, key in saved(env).items():
        if any(env.get(name) for name in env_names(vendor)):
            continue  # the environment wins: a key set on purpose is not replaced
        env[env_names(vendor)[0]] = key
        loaded.append(vendor)
    return loaded


# --------------------------------------------------------------- the CLI
SIGN_IN = "claude-sign-in"


def set_preferred(vendor: str, environ: dict | None = None) -> None:
    folder = store_dir(environ)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PREFERRED_FILE).write_text(vendor + "\n", encoding="ascii")


def _sign_in(write, environ, login, signed_in) -> int | None:
    """The Claude Console sign-in. EXIT_SAVED when it worked, None to choose again."""
    write("")
    write("A browser tab opens. Sign in to your Claude Console account (or create one),")
    write("pick the organization to bill and approve. Nothing to copy or paste.")
    write("Use is paid from that Console organization's API credits, not by your claude.ai")
    write("chat plan. Max, Ultra and Team plans include monthly API credits: claim them on")
    write("claude.ai under Settings > Billing, for the organization you pick here. With no")
    write("card or auto-reload in the Console, Freefall simply stops when they run out.")
    write("")
    code = login()
    if code == 0 and signed_in():
        set_preferred("anthropic", environ)
        write("Signed in. Freefall plans with Claude through this sign-in.")
        write("To sign out later: brain\\ant\\ant.exe auth logout, in the Freefall folder.")
        return EXIT_SAVED
    write("The sign-in did not finish. Choose again, or D for the offline demo.")
    return None


def setup(
    read=input,
    secret=None,
    write=print,
    environ: dict | None = None,
    *,
    sign_in_available: bool | None = None,
    login=None,
    signed_in=None,
) -> int:
    import getpass

    from . import claude_signin

    secret = secret or getpass.getpass
    if sign_in_available is None:
        sign_in_available = claude_signin.ant_path() is not None
    login = login or claude_signin.login
    signed_in = signed_in or claude_signin.signed_in
    write("Freefall plans with an AI service. Your task and screen images go to the one you pick.")
    write("")
    choices = ([SIGN_IN] if sign_in_available else []) + list(SERVICES)
    for i, choice in enumerate(choices, 1):
        if choice == SIGN_IN:
            write(f"  {i}  Sign in with your Claude Console account (opens your browser; no key to copy)")
        else:
            label, url = SERVICES[choice]
            write(f"  {i}  {label}  -  paste a key from {url}")
    write("  D  Try the offline demo first (no key; nothing leaves this PC)")
    write("")
    while True:
        try:
            answer = read(f"Choose 1-{len(choices)} or D (Enter for 1): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return EXIT_CANCELLED
        if answer == "d":
            return EXIT_DEMO
        if answer not in ("", *map(str, range(1, len(choices) + 1))):
            write("Type a number from the list, or D.")
            continue
        vendor = choices[int(answer or "1") - 1]
        if vendor != SIGN_IN:
            break
        done = _sign_in(write, environ, login, signed_in)
        if done is not None:
            return done
    while True:
        try:
            key = secret(f"Paste your {SERVICES[vendor][0]} key (it is not shown), then Enter: ")
        except (EOFError, KeyboardInterrupt):
            return EXIT_CANCELLED
        if not key.strip():
            return EXIT_CANCELLED
        try:
            path = save(vendor, key, environ)
        except KeyStoreError as exc:
            write(f"Not saved: {exc}. Try again, or press Enter to stop.")
            continue
        write(f"Saved, encrypted for your Windows account only: {path.parent}")
        write("To remove it later, delete that folder.")
        return EXIT_SAVED


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    cmd = args[0] if args else "status"
    try:
        if cmd == "status":
            if env_has_key() or saved():
                return 0
            from . import claude_signin

            return 0 if claude_signin.signed_in() else 1
        if cmd == "setup":
            return setup()
        if cmd == "forget":
            n = forget()
            print(f"Removed {n} saved key(s) from {store_dir()}")
            return 0
    except KeyStoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(__doc__.split("\n\n")[2], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
