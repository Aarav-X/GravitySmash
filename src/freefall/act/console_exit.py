"""Let go of held input when a Windows console run ends without Ctrl+C.

Closing the console window or the terminal tab, Ctrl+Break, logoff and
shutdown end a console process without running Python's `finally` blocks:
Windows calls the console control handlers on a thread of their own and then
ends the process. Ctrl+C is different: Python turns it into KeyboardInterrupt
and the run's own cleanup lets go. Without a handler, keys and buttons the run
held down stay down in Windows after the process is gone.

ctypes only, and nothing happens on other platforms.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable

CTRL_C_EVENT = 0
CTRL_BREAK_EVENT = 1
CTRL_CLOSE_EVENT = 2
CTRL_LOGOFF_EVENT = 5
CTRL_SHUTDOWN_EVENT = 6

REASONS = {
    CTRL_BREAK_EVENT: "Ctrl+Break",
    CTRL_CLOSE_EVENT: "console closed",
    CTRL_LOGOFF_EVENT: "logoff",
    CTRL_SHUTDOWN_EVENT: "shutdown",
}

# Long enough for a post already under way on the run's thread to finish and be
# counted as held, short next to the five seconds Windows gives a handler after
# a close.
SETTLE_S = 0.05

_HANDLER_ROUTINE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_int, ctypes.c_ulong)


class ConsoleExitRelease:
    """While started, a console end other than Ctrl+C stops the run and lets go
    of held input before Windows ends the process. `release` is the run's own
    cleanup call; the handler and the run's `finally` share it under one lock,
    so a key is let go once even when both run."""

    def __init__(
        self,
        release: Callable[[], object],
        stop: Callable[[str], object],
        kernel32=None,
        settle_s: float = SETTLE_S,
    ):
        self._release = release
        self._stop = stop
        self._lock = threading.Lock()
        self._kernel32 = kernel32
        self._settle_s = settle_s
        self._routine = None

    def start(self) -> ConsoleExitRelease:
        if self._kernel32 is None:
            if sys.platform != "win32":
                return self
            self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        routine = _HANDLER_ROUTINE(self._on_event)
        if self._kernel32.SetConsoleCtrlHandler(routine, True):
            self._routine = routine  # Windows holds only the pointer: keep it alive
        return self

    def release(self) -> None:
        with self._lock:
            self._release()

    def close(self) -> None:
        routine, self._routine = self._routine, None
        if routine is not None:
            self._kernel32.SetConsoleCtrlHandler(routine, False)

    def _on_event(self, ctrl_type: int) -> int:
        reason = REASONS.get(ctrl_type)
        if reason is None:
            return 0  # Ctrl+C: Python's own handler raises KeyboardInterrupt
        try:
            # Stop first so the run posts nothing new, then let go. A second
            # pass catches a key that was going down while the first ran.
            self._stop(reason)
            self.release()
            time.sleep(self._settle_s)
            self.release()
        except Exception:
            pass
        return 0  # the next handler ends the process, as before
