"""Building a frame from the target's windows, and deciding when to send one.
Pure Pillow, no OS calls."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from PIL import Image, ImageChops

from ..capture.gate import downscale
from .plan import Rect, mask_rects


@dataclass
class Shot:
    """One composed frame, before encoding."""

    image: Image.Image
    region: Rect  # the screen area it shows, global coordinates
    display: int
    rects: list[list[int]]  # the target's windows in frame pixels


def compose(windows: Sequence[tuple[Rect, Image.Image]], region: Rect, max_edge: int = 1280) -> tuple[Image.Image, list[list[int]]] | None:
    """The target's windows (front to back, each with its own pixels) at their
    screen positions on black, cropped to `region` and downscaled. Returns the
    frame and the window rectangles in its pixels, or None when no window is
    in the region: then there is nothing to send.

    Every pixel comes from one of the given window images, clipped to that
    window's rectangle. Nothing else is ever drawn into a frame.
    """
    canvas = Image.new("RGB", (region.w, region.h))
    kept: list[Rect] = []
    for rect, image in reversed(windows):  # back to front
        part = rect.intersect(region)
        if part is None:
            continue
        left, top = part.x - rect.x, part.y - rect.y
        # An image smaller than its window (a resize in flight) leaves black.
        canvas.paste(image.convert("RGB").crop((left, top, left + part.w, top + part.h)), (part.x - region.x, part.y - region.y))
        kept.insert(0, part)
    if not kept:
        return None
    frame = downscale(canvas, max_edge)
    return frame, mask_rects(kept, region, frame.width, frame.height)


class ChangeGrid:
    """Cheap change detection, like the macOS client's FrameGate: a 256 x 160
    luma grid per frame; a frame counts as changed when any cell moves by more
    than `threshold`. Returns the changed region in frame pixels."""

    COLS, ROWS = 256, 160

    def __init__(self, threshold: int = 6):
        self.threshold = threshold
        self.last: tuple[tuple[int, int], Image.Image] | None = None

    def feed(self, image: Image.Image) -> list[int] | None:
        """None when unchanged, else `[x, y, w, h]`."""
        grid = image.convert("L").resize((self.COLS, self.ROWS), Image.Resampling.BOX)
        prev, self.last = self.last, (image.size, grid)
        w, h = image.size
        if prev is None or prev[0] != image.size:
            return [0, 0, w, h]
        limit = self.threshold
        box = ImageChops.difference(prev[1], grid).point(lambda v: 255 if v > limit else 0).getbbox()
        if box is None:
            return None
        cw, rh = w / self.COLS, h / self.ROWS
        x, y = int(box[0] * cw), int(box[1] * rh)
        return [x, y, int(box[2] * cw) - x, int(box[3] * rh) - y]

    def reset(self) -> None:
        self.last = None


class FrameHistory:
    """Stale-target check, like the macOS client's: drop a command written
    against a frame older than `stale_ms` when the screen changed near its
    target since."""

    def __init__(self, stale_ms: float = 1500, capacity: int = 64):
        self.stale_ms = stale_ms
        self.capacity = capacity
        self.entries: list[tuple[int, float, list[int] | None]] = []

    def record(self, seq: int, ts: float, changed_rect: list[int] | None) -> None:
        self.entries.append((seq, ts, changed_rect))
        del self.entries[: -self.capacity]

    def is_stale(self, seq: int | None, now: float, point: tuple[int, int] | None = None, radius: int = 48) -> bool:
        base = next((e for e in self.entries if e[0] == seq), None)
        if base is None or (now - base[1]) * 1000 <= self.stale_ms:
            return False
        later = [e for e in self.entries if e[0] > base[0]]
        if not later or point is None:
            return bool(later)
        x, y = point
        for _, _, r in later:
            if r is None or (r and len(r) != 4):
                return True  # unknown region: assume it changed
            if not r:
                continue  # heartbeat: same picture
            if x + radius >= r[0] and x - radius <= r[0] + r[2] and y + radius >= r[1] and y - radius <= r[1] + r[3]:
                return True
        return False
