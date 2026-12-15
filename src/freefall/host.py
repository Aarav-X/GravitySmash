"""Which desktop OS the brain runs on: "mac", "windows" or "linux".

Every helper reads sys.platform at call time. Modules pass their own
`sys.platform` so tests that patch a module's `sys` keep working. Anything
that is not Windows or Linux counts as macOS, as before.
"""
from __future__ import annotations

import sys

LINUX_CLIENT_HINT = (
    "On Linux the freefall-linux client captures the screen and acts; this brain only plans. "
    "Run the brain with freefall serve, then start the client from clients/linux "
    "(build: cargo build --release -p freefall-linux --manifest-path clients/Cargo.toml)."
)


def os_name(platform: str | None = None) -> str:
    p = sys.platform if platform is None else platform
    if p == "win32":
        return "windows"
    if p.startswith("linux"):
        return "linux"
    return "mac"


def is_mac(platform: str | None = None) -> bool:
    return os_name(platform) == "mac"


def is_windows(platform: str | None = None) -> bool:
    return os_name(platform) == "windows"


def is_linux(platform: str | None = None) -> bool:
    return os_name(platform) == "linux"


def primary_mod(platform: str | None = None) -> str:
    """The shortcut modifier: cmd on macOS, ctrl elsewhere."""
    return "cmd" if is_mac(platform) else "ctrl"


def name(platform: str | None = None) -> str:
    """How prompts name the user's computer."""
    return {"windows": "Windows PC", "linux": "Linux desktop"}.get(os_name(platform), "Mac")


# Snapshot at import, for callers that do not need monkeypatching.
OS = os_name()


def launcher_hint(platform: str | None = None) -> str:
    """The system shortcuts Background mode cannot reach, named for this OS."""
    return {
        "mac": "Spotlight (cmd+space) and the app switcher (cmd+tab)",
        "windows": "the Start menu (win) and the app switcher (alt+tab)",
        "linux": "the launcher (super) and the app switcher (alt+tab)",
    }[os_name(platform)]
