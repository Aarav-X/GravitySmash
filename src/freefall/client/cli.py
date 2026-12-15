"""freefall client connect | snap | windows

    freefall client connect --target-app notepad [--brain ws://127.0.0.1:8765] [--text "task"]
    freefall client snap --target-app notepad --out frame.jpg     the exact frame the brain would get
    freefall client windows                                       what --target-app can name

The client captures only the target app's windows and runs in dry-run: it
plans the input each command maps to and posts nothing.
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import time


def _source(args, log):
    if sys.platform != "win32":
        raise SystemExit("freefall client: only Windows so far. macOS has Freefall.app and freefall-client; "
                         "a Linux client is still to be written.")
    from .win.source import TargetSource

    return TargetSource(args.target_app, max_edge=args.max_edge, wait=args.wait, log=log)


def _start(source) -> bool:
    try:
        source.start()
        return True
    except (RuntimeError, OSError) as exc:  # CaptureRefused, or window capture is unavailable
        print(f"freefall client: {exc}", file=sys.stderr)
        return False


def cmd_connect(args) -> int:
    from .session import ClientSession, brain_url, connect

    try:
        url = brain_url(args.brain, args.allow_cleartext)
    except ValueError as exc:
        print(f"freefall client: {exc}", file=sys.stderr)
        return 2
    t0 = time.monotonic()

    def log(message: str) -> None:
        print(f"[{time.monotonic() - t0:6.2f}] {message}", flush=True)

    source = _source(args, log)
    if not _start(source):
        return 1
    session = ClientSession(source, target_app=args.target_app, fps=args.fps, confirm=args.confirm == "yes", log=log)
    try:
        why = asyncio.run(connect(url, session, text=args.text, once=args.once))
    except KeyboardInterrupt:
        why = "stopped"
    log(f"{why}; frames sent {session.frames_sent}")
    return 0 if why.startswith(("done", "stopped")) else 3


def cmd_snap(args) -> int:
    from ..capture.gate import encode_jpeg

    source = _source(args, lambda m: print(m, file=sys.stderr))
    if not _start(source):
        return 1
    try:
        shot = source.grab()
        if shot is None:
            print("freefall client: nothing to capture (no window of the target on screen)", file=sys.stderr)
            return 1
        with open(args.out, "wb") as f:
            f.write(encode_jpeg(shot.image, 70))
        r = shot.region
        print(f"{args.out}: {shot.image.width}x{shot.image.height}, {len(shot.rects)} window(s), "
              f"screen area {r.x},{r.y} {r.w}x{r.h} on display {shot.display}")
        return 0
    finally:
        source.close()


def cmd_windows(args) -> int:
    if sys.platform != "win32":
        raise SystemExit("freefall client: only Windows so far")
    from .session import printable
    from .win import api

    names: dict[int, str] = {}
    print(f"{'app':<28} {'pid':>7}  window")
    for w in api.list_windows():
        if w.rect.w < 8 or w.rect.h < 8 or not w.title.strip():
            continue
        if w.pid not in names:
            names[w.pid] = api.process_name(w.pid) or "?"
        print(f"{names[w.pid]:<28} {w.pid:>7}  {printable(w.title, 80)}")  # a title is another app's text
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="freefall client", description="Capture one app and connect it to a Freefall brain (dry-run).")
    sub = p.add_subparsers(dest="cmd", required=True)

    def target(sp):
        sp.add_argument("--target-app", "--app", required=True, metavar="NAME",
                        help="the one app to capture: executable name (notepad), exact window title, or pid")
        sp.add_argument("--max-edge", type=int, default=1280, help="long edge of a frame in pixels")
        sp.add_argument("--wait", type=float, default=5.0, help="seconds a just-launched app gets to show a window")

    c = sub.add_parser("connect", help="stream the target app to a brain and acknowledge its commands (dry-run)")
    target(c)
    c.add_argument("--brain", help="brain address (default ws://127.0.0.1:8765)")
    c.add_argument("--allow-cleartext", action="store_true", help="allow ws:// to another machine (frames travel unencrypted)")
    c.add_argument("--fps", type=float, default=4.0)
    c.add_argument("--text", help="send this task once the first frame is up")
    c.add_argument("--confirm", choices=["yes", "no"], default="no", help="answer to confirmation requests (default no)")
    c.add_argument("--once", type=float, metavar="SECONDS", help="stop after this long")
    c.set_defaults(func=cmd_connect)

    s = sub.add_parser("snap", help="save the frame the brain would get, to check what is captured")
    target(s)
    s.add_argument("--out", required=True, metavar="FILE.jpg")
    s.set_defaults(func=cmd_snap)

    w = sub.add_parser("windows", help="list the windows on screen and the app each belongs to")
    w.set_defaults(func=cmd_windows)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Window titles and model text hold any character; a console or pipe in a
    # legacy code page must show "?" for the ones it lacks, not stop the client.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
