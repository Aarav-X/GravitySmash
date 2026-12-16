"""Choose the OS input backend: dry-run records events, live posts them."""

from __future__ import annotations

import sys

from .dryrun import DryRunBackend


def live_backend():
    if sys.platform != "win32":
        raise RuntimeError("live input runs on Windows only; on Linux use the freefall-linux client")
    from .windows import WindowsBackend

    return WindowsBackend()


def make_input_backend(live: bool):
    return live_backend() if live else DryRunBackend()
