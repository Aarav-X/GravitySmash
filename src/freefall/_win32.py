"""Small Win32 helpers shared by the Windows-only backends.

ctypes only: no new dependency, and nothing here is imported on other platforms
except for the shared tag constant (which is plain data).
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes
from functools import lru_cache

# Marks our own injected events in dwExtraInfo so the input hook can tell
# agent input from real user input, like Quartz's kCGEventSourceUserData tag.
OUR_TAG = 0x05C7D1FE

_DPI_AWARE = False


@lru_cache(maxsize=1)
def _dialog_api():
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user.WindowFromPoint.argtypes = [wintypes.POINT]
    user.WindowFromPoint.restype = wintypes.HWND
    user.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    user.GetAncestor.restype = wintypes.HWND
    return user


def is_dialog_mouse_input(kind: str) -> bool:
    """Recognize moving to and clicking our native confirmation box on the hook thread."""
    if sys.platform != "win32" or kind not in ("mouse_move", "mouse_down"):
        return False
    user = _dialog_api()
    hwnd = user.GetForegroundWindow()
    pid = wintypes.DWORD()
    name = ctypes.create_unicode_buffer(32)
    if not hwnd or not user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) or pid.value != os.getpid():
        return False
    if not user.GetClassNameW(hwnd, name, len(name)) or name.value != "#32770":
        return False
    if kind == "mouse_move":
        return True
    point = wintypes.POINT()
    if not user.GetCursorPos(ctypes.byref(point)):
        return False
    target = user.WindowFromPoint(point)
    return bool(target and user.GetAncestor(target, 2) == hwnd)  # GA_ROOT


def ensure_dpi_aware() -> None:
    """Put the process in per-monitor DPI-aware mode (once).

    Display rects, cursor positions and mouse injection then all share the
    same physical virtual-screen pixel space instead of being virtualized by
    Windows at non-100% scaling.
    """
    global _DPI_AWARE
    if _DPI_AWARE or sys.platform != "win32":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # Windows 10 1703+ supports per-monitor awareness v2.
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if set_context and set_context(ctypes.c_void_p(-4)):
        _DPI_AWARE = True
        return

    # Earlier builds support v1. If the host already set a DPI mode, Windows
    # rejects changes. Verify that the current mode still gives physical pixels.
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
    per_monitor = 2
    if shcore.SetProcessDpiAwareness(per_monitor) != 0:
        current = ctypes.c_int()
        if shcore.GetProcessDpiAwareness(None, ctypes.byref(current)) != 0 or current.value != per_monitor:
            raise RuntimeError("Per-monitor DPI awareness unavailable. Run Freefall in a fresh Python process.")
    _DPI_AWARE = True
