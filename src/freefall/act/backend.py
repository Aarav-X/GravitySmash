"""Choose the OS input backend: dry-run records events, live posts them."""
from __future__ import annotations

import sys

from .quartz import DryRunBackend


def live_backend():
    if sys.platform.startswith("linux"):
        from .. import host

        raise RuntimeError("local input is not built into the brain. " + host.LINUX_CLIENT_HINT)
    if sys.platform == "win32":
        from .windows import WindowsBackend

        return WindowsBackend()
    from .quartz import QuartzBackend

    return QuartzBackend()


def make_input_backend(live: bool):
    return live_backend() if live else DryRunBackend()
