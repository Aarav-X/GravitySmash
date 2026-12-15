"""Win32 system tray icon and context menu via ctypes (no external dependencies)."""

from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes
from typing import Callable

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

IDI_APPLICATION = 32512
MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080

CMD_SHOW = 1001
CMD_MODE_DRY = 1002
CMD_MODE_BG = 1003
CMD_MODE_GUIDE = 1004
CMD_MODE_DRIVE = 1005
CMD_STOP = 1006
CMD_QUIT = 1007

LRESULT = ctypes.c_ssize_t


class _WndClassW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _NotifyIconDataW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class TrayIcon:
    """Windows notification area icon with Show/Mode/Stop/Quit actions."""

    def __init__(
        self,
        *,
        on_toggle: Callable[[], None],
        on_mode: Callable[[str], None],
        on_stop: Callable[[], None],
        on_quit: Callable[[], None],
        tooltip: str = "Freefall",
    ):
        self._on_toggle = on_toggle
        self._on_mode = on_mode
        self._on_stop = on_stop
        self._on_quit = on_quit
        self._tooltip = tooltip[:127]
        self._hwnd: int | None = None
        self._thread: threading.Thread | None = None
        self._nid: _NotifyIconDataW | None = None
        self._ready = threading.Event()

    def start(self) -> None:
        if sys.platform != "win32" or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="freefall-tray", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def set_tooltip(self, text: str) -> None:
        self._tooltip = text[:127]
        if sys.platform != "win32" or self._nid is None or not self._hwnd:
            return
        self._nid.szTip = self._tooltip
        self._nid.uFlags = NIF_TIP
        try:
            ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))
        except Exception:
            pass

    def stop(self) -> None:
        if sys.platform != "win32" or not self._hwnd:
            return
        try:
            if self._nid is not None:
                ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            ctypes.windll.user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)
        except Exception:
            pass

    def _run(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        shell32 = ctypes.windll.shell32

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT

        hinst = kernel32.GetModuleHandleW(None)
        cls_name = "FreefallTrayWindow"
        wndproc_t = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

        def wndproc(hwnd, msg, wparam, lparam):
            if msg == WM_TRAY:
                if lparam == WM_LBUTTONUP:
                    self._on_toggle()
                elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        cb = wndproc_t(wndproc)
        wc = _WndClassW()
        wc.lpfnWndProc = cb
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(0, cls_name, "Freefall Tray", 0, 0, 0, 0, 0, 0, 0, hinst, None)
        self._hwnd = hwnd
        icon = user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))
        nid = _NotifyIconDataW()
        nid.cbSize = ctypes.sizeof(_NotifyIconDataW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = icon
        nid.szTip = self._tooltip
        self._nid = nid
        shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), 0, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        _ = cb  # keep callback alive until loop exits

    def _show_menu(self, hwnd: int) -> None:
        user32 = ctypes.windll.user32
        menu = user32.CreatePopupMenu()
        try:
            user32.AppendMenuW(menu, MF_STRING, CMD_SHOW, "Show / Hide Freefall")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_MODE_DRY, "Mode: Dry-run (safe)")
            user32.AppendMenuW(menu, MF_STRING, CMD_MODE_BG, "Mode: Background")
            user32.AppendMenuW(menu, MF_STRING, CMD_MODE_GUIDE, "Mode: Guide (draw)")
            user32.AppendMenuW(menu, MF_STRING, CMD_MODE_DRIVE, "Mode: Drive (mouse/keys)")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, CMD_STOP, "Stop Active Task")
            user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, "Quit Freefall")

            pt = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(hwnd)
            cmd = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, pt.x, pt.y, 0, hwnd, None)
            if cmd == CMD_SHOW:
                self._on_toggle()
            elif cmd == CMD_MODE_DRY:
                self._on_mode("dry-run")
            elif cmd == CMD_MODE_BG:
                self._on_mode("background")
            elif cmd == CMD_MODE_GUIDE:
                self._on_mode("guide")
            elif cmd == CMD_MODE_DRIVE:
                self._on_mode("drive")
            elif cmd == CMD_STOP:
                self._on_stop()
            elif cmd == CMD_QUIT:
                self._on_quit()
        finally:
            user32.DestroyMenu(menu)
