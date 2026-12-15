"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""
from __future__ import annotations

import asyncio
import os
import sys
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from ..clock import SessionClock
from ..commands import ELEMENT_VERBS, Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}

_OPEN_FOLDERS: dict[str, str] = {
    "home": "",
    "home folder": "",
    "desktop": "Desktop",
    "documents": "Documents",
    "downloads": "Downloads",
    "pictures": "Pictures",
    "music": "Music",
    "movies": "Movies",
    "public": "Public",
    "applications": "/Applications",
}
_PACKAGE_SUFFIXES = (".app", ".bundle", ".framework", ".kext", ".pkg", ".playground", ".plugin", ".prefpane", ".rtfd", ".xcodeproj", ".xcworkspace")


def _is_plain_folder(path: str) -> bool:
    p = Path(path)
    if not p.is_dir():
        return False
    low = p.name.lower()
    if low.endswith(_PACKAGE_SUFFIXES) or (p / "Contents" / "Info.plist").is_file():
        return False
    return True


def resolve_open_target(name: str, home: str | None = None) -> tuple[str, str] | None:
    """Resolve `open "name"` to ("app", path) or ("folder", path), matching OpenTarget.swift."""
    n = name.strip()
    if not n or "\0" in n:
        return None
    home_dir = home if home is not None else str(Path.home())
    if n.startswith("/") or n == "~" or n.startswith("~/"):
        raw = home_dir + n[1:] if n.startswith("~") else n
        path = os.path.normpath(raw)
        return ("folder", path) if _is_plain_folder(path) else None
    low = n.lower()
    if low in _OPEN_FOLDERS:
        sub = _OPEN_FOLDERS[low]
        path = sub if sub.startswith("/") else (home_dir if not sub else os.path.join(home_dir, sub))
        if _is_plain_folder(path):
            return ("folder", path)
    if "/" in n:
        return None
    want = low if low.endswith(".app") else low + ".app"
    app_dirs = (
        "/Applications",
        "/Applications/Utilities",
        "/System/Applications",
        "/System/Applications/Utilities",
        os.path.join(home_dir, "Applications"),
    )
    for d in app_dirs:
        try:
            entries = os.listdir(d)
        except OSError:
            continue
        for entry in entries:
            if entry.lower() == want:
                return ("app", os.path.join(d, entry))
    stem = low[:-4] if low.endswith(".app") else low
    if len(stem) >= 3:
        query_words = [w for w in stem.replace("-", " ").replace("_", " ").split() if w]
        prefix_hits: list[str] = []
        word_hits: list[str] = []
        for d in app_dirs:
            try:
                entries = os.listdir(d)
            except OSError:
                continue
            for entry in entries:
                el = entry.lower()
                if not el.endswith(".app"):
                    continue
                base = el[:-4]
                words = [w for w in base.replace("-", " ").replace("_", " ").split() if w]
                if base.startswith(stem + " ") or (query_words and words[: len(query_words)] == query_words):
                    prefix_hits.append(os.path.join(d, entry))
                elif len(query_words) == 1 and query_words[0] in words:
                    word_hits.append(os.path.join(d, entry))
        if len(prefix_hits) == 1:
            return ("app", prefix_hits[0])
        if not prefix_hits and len(word_hits) == 1:
            return ("app", word_hits[0])
    return None


async def _launch_macos_open(kind: str, path: str) -> str | None:
    argv = ["/usr/bin/open", "-a", path] if kind == "app" else ["/usr/bin/open", "-a", "Finder", path]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=5.0)
    except asyncio.TimeoutError:
        return "open_timeout"
    except OSError as exc:
        return f"open_failed: {exc}"
    if proc.returncode != 0:
        msg = stderr.decode(errors="replace").strip()
        return f"open_failed: {msg[:120]}" if msg else "open_failed"
    return None


@dataclass
class ExecResult:
    command: Command
    events: list[OSEvent] = field(default_factory=list)
    posted_t: float | None = None  # session time the last OS event was posted
    injected: bool = False
    error: str | None = None


class Executor:
    def __init__(self, backend, clock: SessionClock, killswitch: KillSwitch | None = None, live: bool = False):
        self.backend = backend
        self.clock = clock
        self.killswitch = killswitch or KillSwitch()
        self.live = live
        self.held = HeldState()

    async def execute(self, cmd: Command, frame: Frame | None) -> ExecResult:
        res = ExecResult(cmd)
        if cmd.verb in ELEMENT_VERBS:
            # Only a client that sent the element table can act on its ids.
            res.error = "element commands need a client with an element table"
            return res
        if cmd.verb == "open" and self.live:
            if sys.platform != "darwin":
                res.error = "open needs the Freefall app client"
                return res
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                return res
            target = resolve_open_target(cmd.args.get("text", ""))
            if target is None:
                res.error = "open_not_found"
                return res
            err = await _launch_macos_open(*target)
            if err:
                res.error = err
                return res
            res.posted_t = self.clock.now()
            res.injected = True
            return res
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = plan_events(cmd, mapping, deepcopy(self.held))
        except Exception as exc:
            res.error = str(exc)
            return res
        try:
            await self._post_events(res)
        except BaseException:
            self.release_all()
            raise
        if res.error:
            self.release_all()
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    async def _post_events(self, res: ExecResult) -> None:
        prev: OSEvent | None = None
        for ev in res.events:
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            if ev.kind == "sleep":
                await asyncio.sleep(ev.ms / 1000.0)
                continue
            if self.live and prev is not None and prev.kind == "mouse_move" and ev.kind == "mouse_down":
                await asyncio.sleep(0.015)  # let the target see hover before the press
            if self.killswitch.stopped:
                res.error = "stopped by kill switch"
                break
            self.backend.post(ev)
            if ev.kind == "key_down" and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key in self.held.keys:
                self.held.keys.remove(ev.key)
            elif ev.kind == "mouse_down":
                self.held.button = ev.button
            elif ev.kind == "mouse_up":
                self.held.button = None
            prev = ev

    def release_all(self) -> list[OSEvent]:
        evs = release_all(self.held)
        for ev in evs:
            try:
                self.backend.post(ev)
            except Exception:
                pass
        return evs
