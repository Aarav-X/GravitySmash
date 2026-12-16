"""Windows: keep an installed Freefall up to date from its GitHub releases.

freefall.cmd (the Start menu entry) runs `python -I -B -m freefall.winupdate`
before it starts a brain. This asks GitHub once (freefall.update.check, one GET
with no user or machine id) whether a signed, newer release has a build for this
PC. When one has:

1. it downloads the setup program and keeps it only when its size and SHA-256
   match the release's manifest, and the manifest's Ed25519 signature matches a
   key shipped in this build (freefall.update.download);
2. it starts the setup program in its own window, passive (a progress bar, no
   questions; Windows asks for permission once), and reopens Freefall when the
   install is done;
3. it exits with APPLYING, and freefall.cmd closes, so nothing runs from the
   install folder while the installer replaces it.

Anything else (no network, GitHub limiting requests, no release, a refused
download) prints one line and exits 0: Freefall starts as usual and checks again
next time. Set FREEFALL_NO_AUTO_UPDATE=1 to skip the check.

The installed version is the one the installer wrote to version.txt in the
install folder (build-msi.ps1), not the brain's own __version__, so a release
built from tag v1.2.3 knows it is 1.2.3. No version.txt (a build from before
updates, or a checkout): no check.

With --notify-only (a brain is already running from the install folder, so it
cannot be replaced now) it only says that an update is waiting.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from . import update

APPLYING = 10  # freefall.cmd: "if errorlevel 10" closes its window
OPT_OUT_ENV = "FREEFALL_NO_AUTO_UPDATE"
CHECK_TIMEOUT = 5.0  # seconds: a slow or absent network must not hold up the start
VERSION_FILE = "version.txt"
APPLY_SCRIPT = "apply-update.cmd"

# Runs from the updates folder, outside the install folder, so the installer can
# replace every file there. %1 is the setup program in this folder (a release
# asset name: letters, digits, . _ - only), %2 the install folder. A failed or
# declined install reopens Freefall without the check, so it does not ask again
# in a loop; the next start from the Start menu asks again.
APPLY_TEXT = """@echo off
rem Written by freefall.winupdate: install a verified Freefall update, then
rem reopen Freefall. %1: the setup program in this folder. %2: the install folder.
setlocal EnableExtensions DisableDelayedExpansion
title Freefall update
echo Installing the Freefall update. Windows asks for permission first.
"%~dp0%~1" /passive /norestart
set "CODE=%ERRORLEVEL%"
rem 3010: installed, Windows wants a restart some time.
if not "%CODE%"=="0" if not "%CODE%"=="3010" (
  echo The update was not installed, code %CODE%. Freefall opens as it was.
  set "FREEFALL_NO_AUTO_UPDATE=1"
  timeout /t 5 /nobreak >nul
)
del "%~dp0%~1" >nul 2>&1
start "Freefall" /d "%~2" "%~2\\freefall.cmd"
"""


def install_dir() -> Path:
    """The install folder: python.exe is at <install>\\brain\\python\\python.exe."""
    return Path(sys.executable).resolve().parents[2]


def installed_version(folder: Path) -> str | None:
    try:
        text = (folder / VERSION_FILE).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text if update.SEMVER.fullmatch(text) else None


def updates_dir(environ: dict | None = None) -> Path:
    env = os.environ if environ is None else environ
    base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Freefall" / "updates"


def _clear(folder: Path) -> None:
    """Leftovers of an earlier update (a setup program, a broken download)."""
    if not folder.is_dir():
        return
    for p in folder.iterdir():
        if p.is_file() and (p.suffix.lower() in (".exe", ".msi", ".part") or p.name == APPLY_SCRIPT):
            try:
                p.unlink()
            except OSError:
                pass


def start_install(setup: Path, folder: Path) -> None:
    """Start the setup program through APPLY_SCRIPT in a window of its own."""
    script = setup.parent / APPLY_SCRIPT
    script.write_bytes(APPLY_TEXT.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    comspec = os.environ.get("ComSpec") or "cmd.exe"
    # /s: cmd drops the outer quotes and keeps the rest as written, so the
    # quoted paths (spaces, &) reach the script intact.
    command = f'"{comspec}" /d /s /c ""{script}" {setup.name} "{folder}""'
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    subprocess.Popen(command, cwd=str(setup.parent), creationflags=flags, close_fds=True)


def _progress():
    last = {"pct": -1}

    def report(got: int, total: int) -> None:
        pct = got * 100 // max(total, 1)
        if pct >= last["pct"] + 5 or (pct == 100 and last["pct"] != 100):
            last["pct"] = pct
            print(f"\r  downloaded {pct}% of {total / 1e6:.0f} MB", end="", flush=True)

    return report


def run(argv: list[str] | None = None, environ: dict | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m freefall.winupdate", description=__doc__.splitlines()[0])
    p.add_argument("--notify-only", action="store_true", help="only say whether an update is waiting")
    p.add_argument("--install-dir", type=Path, help="default: the folder this python.exe was installed in")
    args = p.parse_args(argv)
    env = os.environ if environ is None else environ
    if env.get(OPT_OUT_ENV):
        return 0
    folder = args.install_dir or install_dir()
    current = installed_version(folder)
    if current is None:
        return 0
    try:
        info = update.check(current, timeout=CHECK_TIMEOUT)
    except update.UpdateError as exc:
        print(f"Update check skipped: {exc}")
        return 0
    if info.get("status") != "available":
        return 0
    new = info["version"]
    if args.notify_only:
        print(f"Freefall {new} is available (you have {current}). To install it, close the")
        print('"Freefall brain" window and open Freefall from the Start menu again.')
        print()
        return 0
    if not str(info["asset"]["name"]).lower().endswith(".exe"):
        print(f"Freefall {new} is available: {info['notes_url']}")
        return 0
    print(f"Updating Freefall {current} to {new}...")
    target = updates_dir(env)
    _clear(target)
    try:
        out = update.download(current, target, timeout=CHECK_TIMEOUT * 3, progress=_progress())
    except update.UpdateError as exc:
        print(f"\nUpdate not installed: {exc}")
        return 0
    print()
    setup = Path(out["path"])
    try:
        start_install(setup, folder)
    except OSError as exc:
        print(f"Could not start the update ({exc}). Freefall starts as it is.")
        return 0
    print("The update installs in its own window; Freefall reopens when it is done.")
    return APPLYING


def main() -> int:
    try:
        return run()
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # never keep Freefall from starting
        print(f"Update check skipped: {exc}")
        return 0


if __name__ == "__main__":
    sys.exit(main())
