"""Protocol v1 adapter. The Windows preview has no input backend."""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
from collections.abc import Awaitable, Callable
from io import BytesIO
from pathlib import Path

from PIL import Image

from ..config import Config
from ..elements import ACTIONABLE, MAX_ELEMENTS
from ..server.session import HEADER, Session
from .capture import Target, TargetLost


def event(kind: str, **data) -> str:
    return json.dumps(dict(type=kind, id=uuid.uuid4().hex, ts=time.monotonic(), data=data))


def session_info(target: Target | None) -> dict:
    return dict(
        client="freefall-windows",
        modes=["dry-run"],
        mode="dry-run",
        input_backend="none",
        capture="app",
        capabilities=[],
        target_app=f"pid:{target.pid}" if target else "synthetic",
    )


def element_table(report: dict, size: tuple[int, int], seq: int) -> dict:
    """Discard stale geometry and forward only fields the helper is allowed to read."""
    rows = []
    if (report.get("width"), report.get("height")) == size:
        for e in report.get("elements", [])[:MAX_ELEMENTS]:
            if e.get("role") not in ACTIONABLE or e.get("password"):
                continue
            x, y, w, h = (e[k] for k in ("x", "y", "w", "h"))
            if not (
                x >= 0 and y >= 0 and w > 0 and h > 0 and x + w <= size[0] and y + h <= size[1]
            ):
                continue
            rows.append(
                dict(
                    n=len(rows) + 1,
                    role=e["role"],
                    title=e.get("title", ""),
                    enabled=e.get("enabled") is True,
                    x=x,
                    y=y,
                    w=w,
                    h=h,
                )
            )
    return dict(
        table=f"win-{seq}",
        frame_seq=seq,
        frame=list(size),
        elements=rows,
        truncated=report.get("truncated") is True,
    )


def read_uia(helper: Path, target: Target) -> dict:
    target.check()
    result = subprocess.run(
        [str(helper), str(target.hwnd), str(target.pid)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=3,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise TargetLost("The UI Automation target could not be verified.")
    return json.loads(result.stdout.decode("utf-8-sig"))


class Client:
    def __init__(self, send: Callable[[str | bytes], Awaitable[None]], target: Target | None):
        self.send = send
        self.target = target
        self.seq = 0
        self.commands = 0
        self.done = asyncio.Event()
        self.failed = False

    async def frame(self, image: Image.Image, helper: Path | None = None) -> None:
        captured = time.monotonic()
        data = BytesIO()
        image.save(data, format="JPEG", quality=82)
        report = None
        if helper and self.target:
            report = await asyncio.to_thread(read_uia, helper, self.target)
        if self.target:
            self.target.check()
        self.seq += 1
        await self.send(HEADER.pack(1, captured, self.seq) + data.getvalue())
        if report is not None:
            self.target.check()
            await self.send(event("ax.elements", **element_table(report, image.size, self.seq)))

    async def receive(self, message: str | bytes) -> None:
        if not isinstance(message, str):
            return
        msg = json.loads(message)
        kind, data = msg["type"], msg["data"]
        if kind == "computer.commands":
            results = []
            for cmd in data["cmds"]:
                dry = cmd.get("mode") == "dry-run"
                self.commands += int(dry)
                results.append(
                    dict(
                        cmd_id=cmd["cmd_id"],
                        ok=dry,
                        at=time.monotonic(),
                        error="" if dry else "dry_run_only",
                    )
                )
            await self.send(event("computer.command.results", results=results))
        elif kind == "confirm.request":
            await self.send(event("confirm.reply", confirm_id=data["confirm_id"], approved=False))
        elif kind == "task.updated" and data.get("state") in ("done", "stopped"):
            self.failed = data["state"] == "stopped"
            self.done.set()
        elif kind == "error":
            self.failed = True
            self.done.set()


class Offline:
    """The real brain, with the same session messages but no socket or credentials."""

    def __init__(self, target: Target | None):
        self.client = Client(self.receive, target)
        self.brain = Session(Config(provider="fake:demo", decider="fake"), self)

    async def __aenter__(self) -> Client:
        await self.brain.create(session_info(self.client.target))
        return self.client

    async def __aexit__(self, *exc):
        await self.brain.close()

    async def receive(self, msg: str | bytes) -> None:
        await self.brain.receive(msg)

    async def send(self, msg: str | bytes) -> None:
        await self.client.receive(msg)
