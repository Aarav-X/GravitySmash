"""Executor: runs validated commands as OS input (live) or prints them (dry-run)."""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field

from ..clock import SessionClock
from ..commands import Command
from ..safety.killswitch import KillSwitch
from ..types import Frame
from .events import HeldState, OSEvent, plan_events, release_all
from .mapping import Mapping

INPUT_VERBS = {"move", "click", "double", "drag", "scroll", "type", "press", "hold", "release", "wait"}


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
        if cmd.verb not in INPUT_VERBS:
            res.posted_t = self.clock.now()
            return res
        try:
            mapping = Mapping.for_frame(frame) if frame is not None else None
            res.events = plan_events(cmd, mapping, deepcopy(self.held), held_snapshot=list(self.held.keys))
        except Exception as exc:
            res.error = str(exc)
            return res
        # Keys/button held before this command (via `hold`) are not this
        # command's to release: on error we release only what this command
        # transiently pressed, never double-releasing the pre-held ones.
        pre_keys = list(self.held.keys)
        pre_button = self.held.button
        try:
            await self._post_events(res)
        except BaseException:
            try:
                await self._release_transient(pre_keys, pre_button)
            except BaseException:
                pass
            raise
        if res.error:
            await self._release_transient(pre_keys, pre_button)
        res.posted_t = self.clock.now()
        res.injected = self.live and res.error is None
        return res

    async def _post(self, ev: OSEvent) -> None:
        # Sync backends (Quartz sleeps while typing) must not block the
        # event loop: run them in a thread and await, preserving order.
        # Backends marked `simple` (DryRunBackend/test fakes) fast-path sync.
        if getattr(self.backend, "simple", False):
            self.backend.post(ev)
        else:
            await asyncio.to_thread(self.backend.post, ev)

    async def _release_transient(self, pre_keys: list[str], pre_button: str | None) -> list[OSEvent]:
        """Release keys/button pressed by the failed command only."""
        transient_keys = [k for k in self.held.keys if k not in pre_keys]
        transient_button = self.held.button if pre_button is None else None
        if not transient_keys and not transient_button:
            return []
        evs = release_all(HeldState(keys=list(transient_keys), button=transient_button))
        for k in transient_keys:
            if k in self.held.keys:
                self.held.keys.remove(k)
        if transient_button is not None and self.held.button == transient_button:
            self.held.button = None
        for ev in evs:
            try:
                await self._post(ev)
            except Exception:
                pass
        return evs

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
            await self._post(ev)
            if ev.kind == "key_down" and ev.key is not None and ev.key not in self.held.keys:
                self.held.keys.append(ev.key)
            elif ev.kind == "key_up" and ev.key is not None and ev.key in self.held.keys:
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
