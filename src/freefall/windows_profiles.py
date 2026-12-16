"""Opt-in desktop profiles, protected as a unit by Windows current-user DPAPI."""

from __future__ import annotations

import ctypes
import json
import os
import tempfile
from ctypes import wintypes
from pathlib import Path

from .windows_session import PROVIDERS, normalize_url, runs_dir


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def _dpapi(data: bytes, *, decrypt: bool) -> bytes:
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    fn = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    fn.argtypes = [
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.POINTER(_Blob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_Blob),
    ]
    fn.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.addressof(buf))
    result = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN. Never use CRYPTPROTECT_LOCAL_MACHINE.
        if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.memset(source.data, 0, source.size)
        if result.data:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)


def _path() -> Path:
    return runs_dir().parent / "connections.dpapi"


def load() -> dict[str, tuple[str, str, str]]:
    """Insertion order identifies the last explicitly saved connection."""
    path = _path()
    if not path.is_file():
        return {}
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Saved profiles are too large.")
    data = json.loads(_dpapi(path.read_bytes(), decrypt=True))
    if not isinstance(data, dict):
        raise ValueError("Invalid saved profile format.")
    profiles = {}
    for vendor, row in data.items():
        if vendor not in PROVIDERS.values():
            continue
        if not isinstance(row, list) or len(row) != 3 or not all(isinstance(item, str) for item in row):
            raise ValueError("Invalid saved profile format.")
        address, model, key = row
        profiles[vendor] = (normalize_url(vendor, address), model, key)
    return profiles


def update(vendor: str, profile: tuple[str, str, str] | None) -> None:
    """Only the chosen profile changes. Never stage cleartext on disk."""
    path = _path()
    profiles = load()
    profiles.pop(vendor, None)
    if profile is not None:
        address, model, key = profile
        profiles[vendor] = (normalize_url(vendor, address), model, key)
    if not profiles:
        path.unlink(missing_ok=True)
        return
    encrypted = _dpapi(json.dumps(profiles).encode("utf-8"), decrypt=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(encrypted)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
