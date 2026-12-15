"""Capture one HWND, never a desktop crop. All Win32 imports are optional."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image


class TargetLost(RuntimeError):
    """No further frames from this capture session are safe to use."""


@dataclass(frozen=True)
class Target:
    hwnd: int
    pid: int

    def check(self) -> None:
        import win32gui
        import win32process

        try:
            if (
                self.hwnd > 0
                and self.pid > 0
                and win32gui.IsWindowVisible(self.hwnd)
                and win32gui.GetClassName(self.hwnd) not in ("Progman", "WorkerW", "Shell_TrayWnd")
                and win32gui.GetAncestor(self.hwnd, 2) == self.hwnd
                and not win32gui.IsIconic(self.hwnd)
                and win32process.GetWindowThreadProcessId(self.hwnd)[1] == self.pid
            ):
                return
        except (win32gui.error, OverflowError):
            pass
        raise TargetLost("Target closed, minimized or changed owner.")


def list_windows() -> list[tuple[Target, str]]:
    import win32gui
    import win32process

    rows = []

    def visit(hwnd: int, _: object) -> None:
        try:
            target = Target(hwnd, win32process.GetWindowThreadProcessId(hwnd)[1])
            target.check()
            title = win32gui.GetWindowText(hwnd)
            if title:
                rows.append((target, "".join(c for c in title if c.isprintable())))
        except (TargetLost, win32gui.error):
            pass  # a window can disappear during enumeration

    win32gui.EnumWindows(visit, None)
    return rows


def copy_bgra(buffer, width: int, height: int) -> Image.Image:
    """Own the mapped pixels before the WGC callback returns. Ignore row padding."""
    if width <= 0 or height <= 0 or width * height > 32_000_000:
        raise TargetLost("Invalid capture dimensions.")
    image = Image.frombytes("RGBA", (width, height), buffer.tobytes(), "raw", "BGRA")
    background = Image.new("RGB", image.size)
    background.paste(image, mask=image.getchannel("A"))
    if background.getbbox() is None:
        raise TargetLost("Empty or protected window.")
    return background


class Latest:
    """Bound the work queue even if encoding is slower than capture."""

    def __init__(self, check: Callable[[], None]):
        self.check = check
        self.ready = threading.Condition()
        self.image: Image.Image | None = None
        self.closed = False

    def put(self, image: Image.Image) -> None:
        with self.ready:
            if not self.closed:
                self.image = image
                self.ready.notify()

    def close(self) -> None:
        with self.ready:
            self.closed = True
            self.image = None
            self.ready.notify_all()

    def take(self, timeout: float = 5) -> Image.Image:
        end = time.monotonic() + timeout
        with self.ready:
            while not self.closed:
                self.check()
                if self.image is not None:
                    image, self.image = self.image, None
                    return image
                remaining = end - time.monotonic()
                if remaining <= 0:
                    break
                self.ready.wait(min(remaining, 0.2))
        raise TargetLost("Capture closed or timed out.")


class WindowCapture:
    def __init__(self, target: Target, fps: int = 4):
        self.target = target
        self.latest = Latest(target.check)
        self.interval = 1 / fps

    def __enter__(self):
        from windows_capture import WindowsCapture

        self.target.check()
        self.capture = WindowsCapture(
            window_hwnd=self.target.hwnd, cursor_capture=False, secondary_window=False
        )
        next_frame = 0.0

        @self.capture.event
        def on_frame_arrived(frame, control):
            nonlocal next_frame
            now = time.monotonic()
            if now < next_frame:
                return
            next_frame = now + self.interval
            try:
                self.target.check()
                image = copy_bgra(frame.frame_buffer, frame.width, frame.height)
                self.latest.put(image)
            except Exception:
                self.latest.close()
                control.stop()

        @self.capture.event
        def on_closed():
            self.latest.close()

        self.control = self.capture.start_free_threaded()
        return self

    async def next_image(self) -> Image.Image:
        return await asyncio.to_thread(self.latest.take)

    def __exit__(self, *exc):
        self.latest.close()
        if not self.control.is_finished():
            self.control.stop()
