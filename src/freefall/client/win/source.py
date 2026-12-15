"""The capture source for one target app on Windows.

Binds to one process instance (pid plus creation time) and, on every grab,
captures each of that process's on-screen windows separately and composes
them into one frame. Fails closed: no target window, no frame; once the bound
process is gone, never a frame again.
"""
from __future__ import annotations

import time
from typing import Callable

from .. import plan
from ..frames import Shot, compose
from . import api
from .wgc import CaptureError, Device, WindowCapture


class CaptureRefused(RuntimeError):
    pass


class TargetSource:
    def __init__(self, target: str, *, max_edge: int = 1280, wait: float = 5.0, log: Callable[[str], None] = lambda _: None):
        self.target = target
        self.max_edge = max_edge
        self.wait = wait  # how long a just-launched target gets to show a window
        self.log = log
        self.bound: plan.ProcessIdentity | None = None
        self.names: list[str] = []  # the bound process's executable, e.g. notepad.exe
        self.exited = False
        self.device: Device | None = None
        self.captures: dict[int, WindowCapture] = {}
        self.failed: set[int] = set()

    def displays(self) -> list[dict]:
        return api.displays()

    def start(self) -> None:
        """Find the target and bind to it. Raises CaptureRefused when it has
        no window to capture: nothing else is captured instead."""
        api.ensure_dpi_aware()
        deadline = time.monotonic() + self.wait
        while True:
            windows = api.list_windows()
            pid = plan.resolve(self.target, windows, api.process_name)
            mine = plan.capturable(pid, windows) if pid is not None else []
            if mine or time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        identity = api.process_identity(pid) if mine else None
        if plan.choose(self.target, bool(mine)) == plan.REFUSE or identity is None:
            raise CaptureRefused(f"target app '{self.target}' has no capturable window; not capturing anything else")
        self.bound = identity
        self.names = [n for n in (api.process_name(identity.pid),) if n]
        self.device = Device()

    def alive(self) -> bool:
        """True while the bound process still runs under its pid. Once it is
        gone capture stops for good, even if the pid comes back."""
        if self.exited or self.bound is None:
            return False
        if plan.still_bound(self.bound, api.process_identity(self.bound.pid)):
            return True
        self.exited = True
        self.close()
        return False

    def grab(self) -> Shot | None:
        if not self.alive():
            return None
        windows = plan.capturable(self.bound.pid, api.list_windows())
        for handle in [h for h in self.captures if h not in {w.handle for w in windows}]:
            self.captures.pop(handle).close()  # that window closed (or is minimised)
        self.failed &= {w.handle for w in windows}
        if not windows:
            return None
        monitor = api.monitor_of(windows[0].handle)
        region = plan.crop_region([w.rect for w in windows], monitor[1]) if monitor else None
        if region is None:
            return None
        shots = []
        for w in windows:
            image = self._picture(w)
            if image is not None:
                shots.append((w.rect, image))
        out = compose(shots, region, self.max_edge)
        # The process may have exited while its windows were read: drop the frame.
        if out is None or not self.alive():
            return None
        return Shot(out[0], region, monitor[0], out[1])

    def _picture(self, w: plan.Window):
        capture = self.captures.get(w.handle)
        try:
            if capture is None:
                if w.handle in self.failed:
                    return None
                capture = WindowCapture(self.device, w.handle)
                # The handle was checked when the windows were listed; check
                # again now that the capture exists, in case it changed hands.
                if api.window_pid(w.handle) != self.bound.pid:
                    capture.close()
                    return None
                self.captures[w.handle] = capture
                return capture.latest(wait=0.15)
            return capture.latest()
        except CaptureError as exc:
            # This window cannot be captured: leave it out (black), keep the rest.
            if capture is not None:
                capture.close()
            self.captures.pop(w.handle, None)
            self.failed.add(w.handle)
            self.log(f"capture: skipping one window of the target ({exc})")
            return None

    def close(self) -> None:
        for capture in self.captures.values():
            capture.close()
        self.captures.clear()
        if self.device is not None:
            self.device.close()
            self.device = None
