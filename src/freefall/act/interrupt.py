"""Listen-only CGEvent tap: real user input interrupts the agent, Esc x2 kills.

The tap never modifies or blocks events (kCGEventTapOptionListenOnly). Our own
injected events carry OUR_TAG and are ignored. Needs Input Monitoring
permission; without it the tap cannot be created and we warn instead.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from ..safety.killswitch import KillSwitch
from .quartz import OUR_TAG

ESC_KEYCODE = 53
NOTIFY_INTERVAL_S = 0.25  # min seconds between on_user_input callbacks


class UserInputMonitor:
    def __init__(
        self,
        killswitch: KillSwitch,
        on_user_input: Callable[[str], None] | None = None,
        on_kill: Callable[[], None] | None = None,
        loop=None,
    ):
        self.killswitch = killswitch
        self.on_user_input = on_user_input
        self.on_kill = on_kill
        self.last_user_input: float | None = None  # time.monotonic
        self.user_events = 0
        self.error: str | None = None
        self._loop = None  # CFRunLoop of the tap thread (set in _run)
        self._async_loop = loop  # asyncio loop callbacks are dispatched to, if bound
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._last_notified_t: float | None = None

    def set_event_loop(self, loop) -> None:
        """Bind the asyncio loop callbacks should be dispatched to.

        The tap callback runs on its own thread; when bound, callbacks are
        scheduled with loop.call_soon_threadsafe instead of being invoked
        directly on the tap thread. When unbound (None/tests) they are
        called directly.
        """
        self._async_loop = loop

    def _dispatch(self, cb, *args) -> None:
        loop = self._async_loop
        if loop is not None:
            try:
                loop.call_soon_threadsafe(cb, *args)
            except RuntimeError:
                pass  # loop already closed
        else:
            cb(*args)

    # Exposed for tests: feed a synthetic event description.
    def handle(self, kind: str, keycode: int | None, tagged: bool, now: float | None = None) -> None:
        if tagged:
            return
        now = time.monotonic() if now is None else now
        if kind == "key_down" and keycode == ESC_KEYCODE:
            if self.killswitch.on_escape(now) and self.on_kill:
                self._dispatch(self.on_kill)
                return
        # Timestamp/counter always update (tap thread); the callback is
        # throttled to at most one per NOTIFY_INTERVAL_S. Interruption is
        # idempotent, so coalescing bursts (e.g. mouse-move floods) is safe:
        # the first event after an idle gap always notifies immediately.
        with self._lock:
            self.last_user_input = now
            self.user_events += 1
            notify = self.on_user_input is not None and (
                self._last_notified_t is None or now - self._last_notified_t >= NOTIFY_INTERVAL_S
            )
            if notify:
                self._last_notified_t = now
        if notify:
            self._dispatch(self.on_user_input, kind)

    def idle_for(self) -> float:
        if self.last_user_input is None:
            return float("inf")
        return time.monotonic() - self.last_user_input

    def _run(self) -> None:
        try:
            import Quartz as Q
        except Exception as exc:
            self.error = f"pyobjc Quartz unavailable: {exc}"
            self._ready.set()
            return
        kinds = {
            Q.kCGEventKeyDown: "key_down",
            Q.kCGEventLeftMouseDown: "mouse_down",
            Q.kCGEventRightMouseDown: "mouse_down",
            Q.kCGEventOtherMouseDown: "mouse_down",
            Q.kCGEventScrollWheel: "scroll",
            Q.kCGEventMouseMoved: "mouse_move",
            Q.kCGEventLeftMouseDragged: "mouse_drag",
        }
        mask = 0
        for t in kinds:
            mask |= Q.CGEventMaskBit(t)
        holder: dict = {}

        def callback(proxy, etype, event, refcon):
            if etype in (Q.kCGEventTapDisabledByTimeout, Q.kCGEventTapDisabledByUserInput):
                if holder.get("tap") is not None:
                    Q.CGEventTapEnable(holder["tap"], True)
                return event
            kind = kinds.get(etype)
            if kind:
                tagged = Q.CGEventGetIntegerValueField(event, Q.kCGEventSourceUserData) == OUR_TAG
                keycode = (
                    Q.CGEventGetIntegerValueField(event, Q.kCGKeyboardEventKeycode) if kind == "key_down" else None
                )
                try:
                    self.handle(kind, keycode, tagged)
                except Exception:
                    pass
            return event

        tap = Q.CGEventTapCreate(
            Q.kCGSessionEventTap, Q.kCGHeadInsertEventTap, Q.kCGEventTapOptionListenOnly, mask, callback, None
        )
        if tap is None:
            self.error = "could not create event tap (grant Input Monitoring to your terminal app)"
            self._ready.set()
            return
        holder["tap"] = tap
        src = Q.CFMachPortCreateRunLoopSource(None, tap, 0)
        self._loop = Q.CFRunLoopGetCurrent()
        Q.CFRunLoopAddSource(self._loop, src, Q.kCFRunLoopCommonModes)
        Q.CGEventTapEnable(tap, True)
        self._ready.set()
        Q.CFRunLoopRun()

    def start(self) -> "UserInputMonitor":
        self._thread = threading.Thread(target=self._run, name="freefall-input-tap", daemon=True)
        self._thread.start()
        self._ready.wait(2.0)
        return self

    def stop(self) -> None:
        if self._loop is not None:
            import Quartz as Q

            Q.CFRunLoopStop(self._loop)
            self._loop = None
