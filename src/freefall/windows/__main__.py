"""Run with python -m freefall.windows. Nothing here posts OS input."""

from __future__ import annotations

import argparse
import asyncio
import json
import socket
import sys
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path

from PIL import Image
from websockets.asyncio.client import connect

from .capture import Target, TargetLost, WindowCapture, list_windows
from .client import Client, Offline, event, session_info


def parse_target(value: str) -> Target:
    try:
        hwnd, pid = value.split(":")
        t = Target(int(hwnd, 0), int(pid))
        if 0 < t.hwnd <= 0xFFFFFFFF and 0 < t.pid <= 0xFFFFFFFF:
            return t
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("expected HWND:PID from --list")


@asynccontextmanager
async def connection(port: int, target: Target):
    # A pre-connected loopback socket also prevents websockets following redirects.
    with closing(socket.socket()) as sock:
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, ("127.0.0.1", port))
        async with connect(f"ws://127.0.0.1:{port}/v1/session", sock=sock, proxy=None) as ws:
            await ws.send(event("session.create", **session_info(target)))
            reply = json.loads(await asyncio.wait_for(ws.recv(), 5))
            if reply.get("type") != "session.created":
                raise ValueError("Missing session.created")
            client = Client(ws.send, target)

            async def listen():
                try:
                    while True:
                        await client.receive(await ws.recv())
                finally:
                    client.done.set()

            reader = asyncio.create_task(listen())
            try:
                yield client
            finally:
                reader.cancel()
                with suppress(asyncio.CancelledError):
                    await reader


async def run(args: argparse.Namespace) -> None:
    target = args.window
    async with connection(args.port, target) if args.port else Offline(target) as client:
        if target:
            with WindowCapture(target) as source:
                for _ in range(args.frames):
                    await client.frame(await source.next_image(), args.uia)
                    if client.seq == 1 and args.task:
                        await client.send(event("input.text.append", text=args.task))
        else:
            await client.frame(Image.new("RGB", (1280, 720), "#29394f"))
            await client.send(event("input.text.append", text="Preview"))
        if not target or args.task:
            await asyncio.wait_for(client.done.wait(), 30)
        if client.failed:
            raise RuntimeError("The brain rejected or stopped the task.")
        print(f"Dry run: {client.seq} frame(s), {client.commands} command(s), no OS input.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    targets = parser.add_mutually_exclusive_group(required=True)
    targets.add_argument("--list", action="store_true", help="list visible windows locally")
    targets.add_argument(
        "--demo", action="store_true", help="synthetic image and offline fake provider"
    )
    targets.add_argument("--window", type=parse_target, metavar="HWND:PID")
    parser.add_argument("--frames", type=int, default=1, help="number of new WGC frames")
    parser.add_argument("--uia", type=Path, help="path to your compiled Freefall.UIA.exe")
    parser.add_argument(
        "--port", type=int, help="send to a trusted loopback brain instead of the offline demo"
    )
    parser.add_argument("--task", help="start a dry-run task after the first frame")
    args = parser.parse_args()
    if not args.window and (args.port is not None or args.uia or args.task or args.frames != 1):
        parser.error("--frames, --uia, --task and --port require --window")
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("invalid port")
    if args.frames < 1:
        parser.error("expected at least one frame")
    if not args.demo and sys.platform != "win32":
        parser.error("window selection requires Windows")
    if args.uia:
        args.uia = args.uia.resolve()
        if args.uia.name.lower() != "freefall.uia.exe" or not args.uia.is_file():
            parser.error("expected the helper built by windows/build-uia.ps1")
    try:
        if args.list:
            for t, title in list_windows():
                print(f"{t.hwnd:#x}:{t.pid}\t{title}")
        else:
            asyncio.run(run(args))
    except ImportError:
        parser.error("install the optional Windows dependencies (windows/README.md)")
    except KeyboardInterrupt:
        raise SystemExit(130)
    except TargetLost as exc:
        parser.error(str(exc))
    except Exception as exc:
        parser.error(
            f"Preview stopped ({type(exc).__name__}). Check the selected window and brain."
        )


if __name__ == "__main__":
    main()
