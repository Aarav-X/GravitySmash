"""Bring the target app back to the front before keyboard input (issue #236).

The brain records the app in front when a confirmation prompt opens and,
before the next keyboard line, activates it again and checks it is frontmost
(`bring_to_front`); if it cannot, the line is refused and nothing is typed.
A `FrontApp` reads and activates the front app. The Windows CLI has none
yet, so no target is recorded there and keyboard lines go to whichever app
has focus.
"""

from __future__ import annotations

import time
from typing import Callable, Protocol

# How long the target app has to become frontmost after it is activated.
REFOCUS_TIMEOUT_S = 1.0
REFOCUS_POLL_S = 0.05


class FrontApp(Protocol):
    def front_pid(self) -> int | None:
        """The frontmost app's process id, None if it cannot be read."""

    def activate(self, pid: int) -> bool:
        """Ask for the app with this pid to come to the front."""

    def open_app(self, pid: int) -> bool:
        """Fallback: open the app with this pid by its bundle id."""

    def bundle_id(self, pid: int) -> str | None:
        """The app's bundle id, None if it cannot be read."""

    def app_name(self, pid: int) -> str | None:
        """The app's display name, None if it cannot be read."""


def bring_to_front(
    front: FrontApp,
    pid: int,
    timeout_s: float = REFOCUS_TIMEOUT_S,
    poll_s: float = REFOCUS_POLL_S,
    sleep: Callable[[float], None] = time.sleep,
) -> str | None:
    """Bring `pid` to the front and wait until it is frontmost. Returns how it
    got there ("already", "activate", "open") only once the frontmost app has
    been read back as `pid`; None if it never was (activation declined or not
    obeyed, and the `open -b` fallback did not bring it either)."""
    if front.front_pid() == pid:
        return "already"

    def read_back() -> bool:
        for _ in range(max(1, round(timeout_s / poll_s))):
            sleep(poll_s)
            if front.front_pid() == pid:
                return True
        return False

    if front.activate(pid) and read_back():
        return "activate"
    if front.open_app(pid) and read_back():
        return "open"
    return None
