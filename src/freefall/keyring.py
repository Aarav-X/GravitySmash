"""Native OS credential storage for API keys (zero extra dependencies).

Keys are stored only in the operating system's own credential store and never
written to plaintext config files:
  - Windows: Windows Credential Manager (advapi32.dll CredReadW/CredWriteW/CredDeleteW)
  - macOS:   login Keychain (/usr/bin/security, service ai.freefall.app)
  - Linux:   Secret Service via `secret-tool` (libsecret), when installed

Environment variables always win over stored credentials. Set
FREEFALL_DISABLE_KEYRING=1 to bypass OS credential lookups (tests and CI).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

SERVICE = "ai.freefall.app"
DISABLE_ENV = "FREEFALL_DISABLE_KEYRING"
_TIMEOUT_S = 5.0


def disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _service_name() -> str:
    return os.environ.get("FREEFALL_KEYCHAIN_SERVICE") or SERVICE


def backend_name() -> str | None:
    """Plain name of the OS credential store available here, or None."""
    if disabled():
        return None
    if sys.platform == "win32":
        return "Windows Credential Manager"
    if sys.platform == "darwin":
        return "macOS Keychain" if os.path.isfile("/usr/bin/security") else None
    if shutil.which("secret-tool"):
        return "Linux Secret Service (secret-tool)"
    return None


def _win_target(account: str) -> str:
    return f"freefall:{account}"


# --------------------------------------------------------------------- Windows
def _win_get(account: str) -> str | None:
    import ctypes
    from ctypes import wintypes

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.windll.advapi32
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    pcred = ctypes.POINTER(CREDENTIALW)()
    if not advapi32.CredReadW(_win_target(account), 1, 0, ctypes.byref(pcred)):
        return None
    try:
        cred = pcred.contents
        if not cred.CredentialBlob or cred.CredentialBlobSize == 0:
            return None
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return raw.decode("utf-16-le")
    except (OSError, UnicodeDecodeError):
        return None
    finally:
        advapi32.CredFree(pcred)


def _win_set(account: str, secret: str) -> bool:
    import ctypes
    from ctypes import wintypes

    class CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.windll.advapi32
    advapi32.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
    advapi32.CredWriteW.restype = wintypes.BOOL

    blob = secret.encode("utf-16-le")
    buf = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = CREDENTIALW()
    cred.Type = 1  # CRED_TYPE_GENERIC
    cred.TargetName = _win_target(account)
    cred.UserName = account
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = buf
    cred.Persist = 2  # CRED_PERSIST_LOCAL_MACHINE (current user's Windows vault)
    return bool(advapi32.CredWriteW(ctypes.byref(cred), 0))


def _win_delete(account: str) -> bool:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.windll.advapi32
    advapi32.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi32.CredDeleteW.restype = wintypes.BOOL
    return bool(advapi32.CredDeleteW(_win_target(account), 1, 0))


# ----------------------------------------------------------------------- macOS
def _mac_get(account: str) -> str | None:
    try:
        r = subprocess.run(
            ["/usr/bin/security", "find-generic-password", "-s", _service_name(), "-a", account, "-w"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    val = r.stdout.rstrip("\r\n")
    return val or None


def _mac_set(account: str, secret: str) -> bool:
    try:
        r = subprocess.run(
            ["/usr/bin/security", "add-generic-password", "-U", "-s", _service_name(), "-a", account, "-w", secret],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _mac_delete(account: str) -> bool:
    try:
        r = subprocess.run(
            ["/usr/bin/security", "delete-generic-password", "-s", _service_name(), "-a", account],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


# ----------------------------------------------------------------------- Linux
def _linux_get(account: str) -> str | None:
    tool = shutil.which("secret-tool")
    if not tool:
        return None
    try:
        r = subprocess.run(
            [tool, "lookup", "service", _service_name(), "account", account],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    val = r.stdout.rstrip("\r\n")
    return val or None


def _linux_set(account: str, secret: str) -> bool:
    tool = shutil.which("secret-tool")
    if not tool:
        return False
    try:
        r = subprocess.run(
            [tool, "store", f"--label=Freefall ({account})", "service", _service_name(), "account", account],
            input=secret,
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


def _linux_delete(account: str) -> bool:
    tool = shutil.which("secret-tool")
    if not tool:
        return False
    try:
        r = subprocess.run(
            [tool, "clear", "service", _service_name(), "account", account],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0


# ------------------------------------------------------------------ public API
def get_secret(account: str) -> str | None:
    """Read `account` from the native OS credential store, or None."""
    if not account or disabled():
        return None
    try:
        if sys.platform == "win32":
            val = _win_get(account)
        elif sys.platform == "darwin":
            val = _mac_get(account)
        else:
            val = _linux_get(account)
    except Exception:
        return None
    if val:
        from .redact import remember_secret

        remember_secret(val)
    return val


def set_secret(account: str, secret: str) -> bool:
    """Save `secret` under `account` in the native OS credential store."""
    if not account or not secret or disabled():
        return False
    from .redact import remember_secret

    remember_secret(secret)
    try:
        if sys.platform == "win32":
            return _win_set(account, secret)
        if sys.platform == "darwin":
            return _mac_set(account, secret)
        return _linux_set(account, secret)
    except Exception:
        return False


def delete_secret(account: str) -> bool:
    """Remove `account` from the native OS credential store."""
    if not account or disabled():
        return False
    try:
        if sys.platform == "win32":
            return _win_delete(account)
        if sys.platform == "darwin":
            return _mac_delete(account)
        return _linux_delete(account)
    except Exception:
        return False
