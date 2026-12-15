"""User-scoped encrypted API key storage using Windows DPAPI (CryptProtectData).

Keys are encrypted for the current Windows user and never written in plaintext
to disk. On start of the local brain subprocess, keys are passed only in that
child process's environment.
"""

from __future__ import annotations

import ctypes
import json
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Callable

DPAPI_MAGIC = b"FFDPAPI1"
DEFAULT_KEYS_PATH = Path.home() / ".freefall" / "winapp-keys.dpapi"


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _bytes_to_blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buf = (ctypes.c_ubyte * len(data)).from_buffer_copy(data) if data else (ctypes.c_ubyte * 1)()
    blob = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    return blob, buf


def dpapi_protect(plaintext: bytes) -> bytes:
    """Encrypt bytes with the current Windows user's DPAPI key."""
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buf = _bytes_to_blob(plaintext)
    out_blob = _DataBlob()
    ok = crypt32.CryptProtectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def dpapi_unprotect(ciphertext: bytes) -> bytes:
    """Decrypt bytes previously encrypted by dpapi_protect."""
    if sys.platform != "win32":
        raise RuntimeError("Windows DPAPI is only available on Windows")
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_blob, _buf = _bytes_to_blob(ciphertext)
    out_blob = _DataBlob()
    ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None, 0x01, ctypes.byref(out_blob))
    if not ok:
        raise ctypes.WinError()
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


class KeyStore:
    """Encrypted environment-variable key store backed by Windows DPAPI."""

    def __init__(
        self,
        path: Path = DEFAULT_KEYS_PATH,
        protect: Callable[[bytes], bytes] = dpapi_protect,
        unprotect: Callable[[bytes], bytes] = dpapi_unprotect,
    ):
        self.path = Path(path)
        self._protect = protect
        self._unprotect = unprotect

    def load(self) -> dict[str, str]:
        if not self.path.exists():
            return {}
        raw = self.path.read_bytes()
        if not raw.startswith(DPAPI_MAGIC):
            raise ValueError("invalid key store header")
        plain = self._unprotect(raw[len(DPAPI_MAGIC) :])
        data = json.loads(plain.decode("utf-8"))
        if not isinstance(data, dict):
            return {}
        return {str(k): str(v) for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v}

    def save(self, keys: dict[str, str]) -> None:
        cleaned = {k.strip(): v.strip() for k, v in keys.items() if k.strip() and v.strip()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(cleaned, separators=(",", ":")).encode("utf-8")
        encrypted = DPAPI_MAGIC + self._protect(payload)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(encrypted)
        tmp.replace(self.path)

    def set_key(self, env_name: str, value: str) -> dict[str, str]:
        keys = self.load()
        val = value.strip()
        if val:
            keys[env_name] = val
        else:
            keys.pop(env_name, None)
        self.save(keys)
        return keys

    def key_names(self) -> list[str]:
        return sorted(self.load().keys())
