"""The Win32 calls the client needs: top-level windows, the process behind
one, and the display it is on. ctypes only.

All coordinates are physical virtual-screen pixels (the process is made
per-monitor DPI aware first), the space window rectangles, the pointer and
input injection share.
"""
from __future__ import annotations

import ctypes
import re
from ctypes import wintypes

from ..plan import ProcessIdentity, Rect, Window

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")

DWMWA_EXTENDED_FRAME_BOUNDS = 9
DWMWA_CLOAKED = 14
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
MONITOR_DEFAULTTONEAREST = 2
MONITORINFOF_PRIMARY = 1


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)


def _sig(fn, restype, *argtypes):
    fn.restype, fn.argtypes = restype, list(argtypes)


_sig(user32.EnumWindows, wintypes.BOOL, WNDENUMPROC, wintypes.LPARAM)
_sig(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
_sig(user32.IsIconic, wintypes.BOOL, wintypes.HWND)
_sig(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_sig(user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
_sig(user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.FindWindowExW, wintypes.HWND, wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
_sig(user32.GetWindowTextLengthW, ctypes.c_int, wintypes.HWND)
_sig(user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_sig(user32.MonitorFromWindow, wintypes.HMONITOR, wintypes.HWND, wintypes.DWORD)
_sig(user32.GetMonitorInfoW, wintypes.BOOL, wintypes.HMONITOR, ctypes.POINTER(MONITORINFOEXW))
_sig(user32.EnumDisplayMonitors, wintypes.BOOL, wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM)
_sig(dwmapi.DwmGetWindowAttribute, ctypes.c_long, wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
_sig(kernel32.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_sig(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
_sig(kernel32.GetProcessTimes, wintypes.BOOL, wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4)
_sig(kernel32.GetExitCodeProcess, wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
_sig(kernel32.QueryFullProcessImageNameW, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))

_dpi_aware = False


def ensure_dpi_aware() -> None:
    """Per-monitor DPI awareness, once. Without it Windows hands a scaled
    process virtualized window rectangles that do not match the captured
    pixels."""
    global _dpi_aware
    if _dpi_aware:
        return
    set_context = getattr(user32, "SetProcessDpiAwarenessContext", None)  # Windows 10 1703+
    if not (set_context and set_context(ctypes.c_void_p(-4))):  # per-monitor v2
        shcore = ctypes.WinDLL("shcore")
        mode = ctypes.c_int()
        # Refused when the host already picked a mode: fine if that mode is per-monitor.
        if shcore.SetProcessDpiAwareness(2) != 0 and (shcore.GetProcessDpiAwareness(None, ctypes.byref(mode)) != 0 or mode.value != 2):
            raise RuntimeError("cannot make this process per-monitor DPI aware; run the client in a fresh Python process")
    _dpi_aware = True


def _rect(r: wintypes.RECT) -> Rect:
    return Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)


def window_pid(hwnd: int) -> int | None:
    """The process a top-level window belongs to.

    A Store app's window is a frame owned by ApplicationFrameHost.exe, one
    process for every such app, around the app's own CoreWindow. The frame
    counts as the app's window; while the app's window is not in it (the app
    is suspended), it counts as nobody's, so one Store app is never captured
    as another.
    """
    name = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(hwnd, name, len(name))
    if name.value == "ApplicationFrameWindow":
        hwnd = user32.FindWindowExW(hwnd, None, "Windows.UI.Core.CoreWindow", None)
        if not hwnd:
            return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value or None


def window_rect(hwnd: int) -> Rect | None:
    """The window's visible frame. GetWindowRect also counts the invisible
    resize border; the compositor's extended frame bounds do not."""
    r = wintypes.RECT()
    if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r)) != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return None
    return _rect(r)


def list_windows() -> list[Window]:
    """Top-level windows on screen, front to back: visible, not minimised and
    not cloaked (another virtual desktop, or a suspended app)."""
    ensure_dpi_aware()
    found: list[Window] = []

    def each(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        cloaked = wintypes.DWORD()
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0 and cloaked.value:
            return True
        rect, pid = window_rect(hwnd), window_pid(hwnd)
        if pid is None or rect is None or rect.w <= 0 or rect.h <= 0:
            return True
        title = ctypes.create_unicode_buffer(min(user32.GetWindowTextLengthW(hwnd), 255) + 1)
        user32.GetWindowTextW(hwnd, title, len(title))
        found.append(Window(int(hwnd), pid, rect, title.value))
        return True

    callback = WNDENUMPROC(each)  # keep a reference for the duration of the call
    if not user32.EnumWindows(callback, 0):
        raise OSError(ctypes.get_last_error(), "EnumWindows failed")
    return found


def _process(pid: int):
    return kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)


def process_identity(pid: int) -> ProcessIdentity | None:
    """pid plus creation time, or None when the process is gone (or cannot be opened)."""
    handle = _process(pid)
    if not handle:
        return None
    try:
        # An exited process still opens while anyone holds a handle to it.
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != STILL_ACTIVE:
            return None
        created, other = wintypes.FILETIME(), wintypes.FILETIME()
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(other), ctypes.byref(other), ctypes.byref(other)):
            return None
        return ProcessIdentity(pid, (created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel32.CloseHandle(handle)


def process_name(pid: int) -> str | None:
    """The executable's file name, e.g. `notepad.exe`."""
    handle = _process(pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        path = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return None
        return re.split(r"[\\/]", path.value)[-1]
    finally:
        kernel32.CloseHandle(handle)


def _monitor(handle) -> tuple[int, Rect, bool] | None:
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
        return None
    # `\\.\DISPLAY2` -> 2: stable per monitor, and small enough for the protocol's display id.
    number = re.search(r"(\d+)$", info.szDevice or "")
    return int(number.group(1)) if number else 0, _rect(info.rcMonitor), bool(info.dwFlags & MONITORINFOF_PRIMARY)


def monitor_of(hwnd: int) -> tuple[int, Rect] | None:
    """Id and bounds of the display that holds (most of) a window."""
    found = _monitor(user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST))
    return (found[0], found[1]) if found else None


def displays() -> list[dict]:
    """Displays for `session.create`, primary first."""
    ensure_dpi_aware()
    found: list[tuple[int, Rect, bool]] = []

    def each(handle, _dc, _rect_, _):
        m = _monitor(handle)
        if m:
            found.append(m)
        return True

    callback = MONITORENUMPROC(each)
    user32.EnumDisplayMonitors(None, None, callback, 0)
    found.sort(key=lambda m: (not m[2], m[1].x, m[1].y))
    return [dict(id=i, width_pt=float(r.w), height_pt=float(r.h), scale=1.0, origin=[float(r.x), float(r.y)]) for i, r, _ in found]
