"""Local-only JSONL log of timings and events. Nothing ever leaves the machine.

One file per session under `runs/`. Each line is a JSON object with `t`
(session seconds), `type` and fields. Frames are not stored, only their
sizes and timestamps. Typed text is stored, so treat runs/ as private.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .clock import SessionClock


FLUSH_EVERY = 32  # events between flushes; close() always flushes the rest


class Telemetry:
    def __init__(self, runs_dir: str | Path, clock: SessionClock, session_id: str | None = None, enabled: bool = True):
        self.clock = clock
        self.session_id = session_id or time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.enabled = enabled
        self.path: Path | None = None
        self._fh = None
        self._lock = threading.Lock()
        self._unflushed = 0
        if enabled:
            d = Path(runs_dir)
            d.mkdir(parents=True, exist_ok=True)
            try:
                d.chmod(0o700)  # runs/ holds typed text; keep other local users out
            except OSError:
                pass
            self.path = d / f"{self.session_id}.jsonl"
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
                self._fh = os.fdopen(fd, "a", encoding="utf-8")
            except OSError:
                self._fh = self.path.open("a", encoding="utf-8")

    def event(self, type_: str, **fields: Any) -> None:
        # Batched: write without flushing, flush every FLUSH_EVERY events
        # (and on close). Callers may be sync threads, hence the lock.
        with self._lock:
            if self._fh is None:
                return
            rec = {"t": round(self.clock.now(), 4), "type": type_, **fields}
            self._fh.write(json.dumps(rec, default=str) + "\n")
            self._unflushed += 1
            if self._unflushed >= FLUSH_EVERY:
                self._fh.flush()
                self._unflushed = 0

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.flush()
                self._fh.close()
                self._fh = None
                self._unflushed = 0


def read_run(path: str | Path) -> list[dict[str, Any]]:
    out = []
    with Path(path).open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out
