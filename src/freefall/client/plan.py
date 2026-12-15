"""What a client may show the brain. Pure, so the privacy rule is testable on
any OS. Mirrors `app/Sources/FreefallCore/CapturePlan.swift`.

The rule: a client captures one target app. Frames show that app's windows
and nothing else, and when the target cannot be captured no frame is sent.

Coordinates here are the OS's global screen space in the unit its input
injection uses. On Windows that is physical virtual-screen pixels (origin at
the primary display's top-left, Y down), so a frame's `scale` is 1.0.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable, Iterable, Sequence

TARGET = "target-app"
REFUSE = "refuse"
MIN_WINDOW = 8  # smaller surfaces are helpers, not windows
MIN_REGION = 16


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def intersect(self, other: "Rect") -> "Rect | None":
        x0, y0 = max(self.x, other.x), max(self.y, other.y)
        x1, y1 = min(self.right, other.right), min(self.bottom, other.bottom)
        return Rect(x0, y0, x1 - x0, y1 - y0) if x1 > x0 and y1 > y0 else None


@dataclass(frozen=True)
class Window:
    """One top-level window that is on screen (not minimised or hidden)."""

    handle: int
    pid: int
    rect: Rect  # its visible frame, global coordinates
    title: str = ""  # for local listings only, never sent to the brain


@dataclass(frozen=True)
class ProcessIdentity:
    """A process instance: pid plus start time. A pid alone can be reused by
    an unrelated app after the target exits; the start time cannot."""

    pid: int
    started: int


def still_bound(bound: ProcessIdentity, current: ProcessIdentity | None) -> bool:
    """Frames may be emitted only while the bound process is the one running
    under that pid. `current` is None once the pid has exited."""
    return current == bound


def resolve(target: str, windows: Sequence[Window], exe_of: Callable[[int], str | None]) -> int | None:
    """The pid `target` names: a pid, an executable name (with or without
    `.exe`) or an exact window title. `windows` is front to back, so with two
    instances of an app the one in front wins, and capture then stays bound
    to that one process."""
    t = target.strip().lower()
    if not t:
        return None
    if t.isdigit():
        return int(t)
    names: dict[int, str] = {}
    for w in windows:
        if w.pid not in names:
            names[w.pid] = (exe_of(w.pid) or "").lower()
        if names[w.pid] in (t, t + ".exe"):
            return w.pid
    for w in windows:
        if w.title.strip().lower() == t:
            return w.pid
    return None


def capturable(pid: int, windows: Iterable[Window]) -> list[Window]:
    """The windows of exactly this process (a second instance of the same app
    does not count), front to back."""
    return [w for w in windows if w.pid == pid and w.rect.w >= MIN_WINDOW and w.rect.h >= MIN_WINDOW]


def choose(target: str | None, has_window: bool) -> str:
    """Capture the target's windows, or nothing. There is no whole-display
    fallback: without a capturable target the client refuses."""
    return TARGET if target and target.strip() and has_window else REFUSE


def crop_region(rects: Iterable[Rect], bounds: Rect, pad: int = 8) -> Rect | None:
    """The frame's area: the bounding box of the target's windows, grown by
    `pad` and clipped to `bounds` (the display that holds them). None when no
    window is on that display."""
    on = [p for p in (r.intersect(bounds) for r in rects) if p is not None]
    if not on:
        return None
    x0, y0 = min(r.x for r in on) - pad, min(r.y for r in on) - pad
    x1, y1 = max(r.right for r in on) + pad, max(r.bottom for r in on) + pad
    region = Rect(x0, y0, x1 - x0, y1 - y0).intersect(bounds)
    if region is None or region.w < MIN_REGION or region.h < MIN_REGION:
        return None
    return region


def mask_rects(rects: Iterable[Rect], region: Rect, shot_w: int, shot_h: int) -> list[list[int]]:
    """The target's window rectangles `[x, y, w, h]` in the pixels of a
    `shot_w` x `shot_h` frame showing `region`, clipped to the frame. A frame
    holds nothing outside them."""
    sx, sy = shot_w / region.w, shot_h / region.h
    out = []
    for r in rects:
        part = r.intersect(region)
        if part is None:
            continue
        px, py = math.floor((part.x - region.x) * sx), math.floor((part.y - region.y) * sy)
        pw, ph = min(shot_w - px, math.ceil(part.w * sx)), min(shot_h - py, math.ceil(part.h * sy))
        if pw > 0 and ph > 0:
            out.append([px, py, pw, ph])
    return out
