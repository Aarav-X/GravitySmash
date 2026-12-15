"""Continuous change-gated capture loop on a background thread."""
from __future__ import annotations

import threading
import time
from typing import Callable

from PIL import Image

from ..clock import SessionClock
from ..types import DisplayGeometry, Frame
from .gate import ChangeGate, encode_jpeg
from .ring import FrameRing


class Capturer:
    """Grabs the chosen display at up to `fps`, keeps changed (or heartbeat)
    frames, encodes them to JPEG and pushes them into a FrameRing."""

    def __init__(
        self,
        backend,
        display: DisplayGeometry,
        clock: SessionClock,
        ring: FrameRing | None = None,
        *,
        fps: float = 4.0,
        max_edge: int = 1280,
        jpeg_quality: int = 70,
        gate: ChangeGate | None = None,
        on_frame: Callable[[Frame], None] | None = None,
    ):
        self.backend = backend
        self.display = display
        self.clock = clock
        self.ring = ring or FrameRing()
        self.fps = fps
        self.max_edge = max_edge
        self.jpeg_quality = jpeg_quality
        self.gate = gate or ChangeGate()
        self.on_frame = on_frame
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.stats = {"grabs": 0, "kept": 0, "errors": 0, "grab_ms": 0.0, "encode_ms": 0.0}
        self.last_error: str | None = None

    def capture_once(self) -> Frame | None:
        t = self.clock.now()
        t0 = time.monotonic()
        img: Image.Image = self.backend.grab(self.display, self.max_edge)
        t1 = time.monotonic()
        self.stats["grabs"] += 1
        self.stats["grab_ms"] = round((t1 - t0) * 1000, 1)
        keep, changed, score = self.gate.check(img, t)
        if not keep:
            # The screen still matches the newest kept frame: record that so the
            # observation clock measures real staleness, not gate hold time.
            newest = self.ring.newest()
            if newest is not None:
                newest.meta["verified_t"] = t
            return None
        jpeg = encode_jpeg(img, self.jpeg_quality)
        self.stats["encode_ms"] = round((time.monotonic() - t1) * 1000, 1)
        self.stats["kept"] += 1
        frame = Frame(
            jpeg=jpeg,
            width=img.width,
            height=img.height,
            t=t,
            display=self.display,
            changed=changed,
            diff=round(score, 2),
            meta={"grab_ms": self.stats["grab_ms"], "encode_ms": self.stats["encode_ms"], "backend": self.backend.name},
        )
        self.ring.push(frame)
        if self.on_frame:
            self.on_frame(frame)
        return frame

    def _run(self) -> None:
        period = 1.0 / max(self.fps, 0.1)
        # Cap the stretched interval at the gate's heartbeat (public
        # `heartbeat_s`) so a real change is still seen within that bound.
        heartbeat = float(getattr(self.gate, "heartbeat_s", 2.0))
        cap = max(period, min(8 * period, heartbeat))
        drops = 0
        while not self._stop.is_set():
            start = time.monotonic()
            try:
                frame = self.capture_once()
            except Exception as exc:  # keep capturing; surface the last error
                self.stats["errors"] += 1
                self.last_error = str(exc)
                drops = 0
            else:
                drops = 0 if frame is not None else drops + 1
            elapsed = time.monotonic() - start
            if drops >= 28:
                mult = 8
            elif drops >= 12:
                mult = 4
            elif drops >= 4:
                mult = 2
            else:
                mult = 1
            wait = min(period * mult, cap)
            self._stop.wait(max(0.0, wait - elapsed))

    def start(self) -> "Capturer":
        if self._thread is not None and self._thread.is_alive():
            if not self._stop.is_set():
                return self  # already running
            # Previous run is finishing (stop requested): join it before
            # recreating the stop event, so two capture threads never run.
            self._thread.join(timeout=2.0)
            if self._thread.is_alive():
                return self
        elif self._thread is not None:
            self._thread.join(timeout=2.0)
        # Recreate (not just clear) the stop event: safe now that any
        # previous thread is joined/dead, and makes start-after-stop work.
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="freefall-capture", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
            if not self._thread.is_alive():
                self._thread = None
        close = getattr(self.backend, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
