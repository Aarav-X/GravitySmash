"""The client half of the protocol: frames up, commands down, every line
acknowledged. Same wire contract as the macOS client
(`app/Sources/FreefallCore/Protocol.swift`, `FreefallClient/ClientSession.swift`).

This client declares one mode, dry-run: it plans the input a command maps to
and posts nothing, and the brain refuses any other mode for it. Real input
(and with it the Esc-twice listener) belongs to a later step.

No OS calls here. The capture source is passed in, so the whole session runs
in tests against a real `Hub` with synthetic frames.
"""
from __future__ import annotations

import asyncio
import json
import struct
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Protocol
from urllib.parse import urlsplit

from .. import __version__
from ..act.events import HeldState, OSEvent, plan_events, release_all
from ..act.mapping import Mapping
from ..capture.gate import encode_jpeg
from ..clock import SessionClock
from ..commands import MUTATING, POINTER, Command, Rejected, parse_line
from .frames import ChangeGrid, FrameHistory, Shot

HEADER = struct.Struct(">BdI")  # media frame: kind, session-clock seconds, sequence
KIND_JPEG = 1
MODE = "dry-run"
DEFAULT_BRAIN = "ws://127.0.0.1:8765/v1/session"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
CLIENT_NAME = f"freefall-client/{__version__} ({sys.platform})"


class Source(Protocol):
    """Where frames come from. `grab` runs on one worker thread."""

    exited: bool  # the bound target process is gone: no frame ever again
    # Optional `names`: what else the target goes by (its executable's name).

    def displays(self) -> list[dict]: ...

    def grab(self) -> Shot | None:
        """The target's windows now, or None when there is nothing to show."""

    def close(self) -> None: ...


def brain_url(value: str | None, allow_cleartext: bool = False) -> str:
    """The session endpoint for a `--brain` value. Frames of the target app
    travel over this connection, so plain `ws://` is accepted only to this
    machine unless the user allows it."""
    s = (value or DEFAULT_BRAIN).strip()
    u = urlsplit(s)
    try:
        port_ok = u.port is None or 1 <= u.port <= 65535
    except ValueError:
        port_ok = False
    if u.scheme not in ("ws", "wss") or not u.hostname or u.fragment or not port_ok:
        raise ValueError("the brain address must look like ws://127.0.0.1:8765 or wss://host")
    if u.scheme == "ws" and u.hostname.lower() not in LOOPBACK and not allow_cleartext:
        raise ValueError(f"ws://{u.hostname} would send screen frames unencrypted; use wss://, an SSH tunnel, or --allow-cleartext")
    return s if "/v1/" in u.path else s.rstrip("/") + "/v1/session"


def printable(text: Any, limit: int = 300) -> str:
    """Brain and model text for the terminal: one line, no control characters."""
    return "".join(ch if ch.isprintable() else " " for ch in str(text))[:limit]


def describe(e: OSEvent) -> str:
    """A planned event by key name; key codes are the input backend's business."""
    if e.kind in ("key_down", "key_up"):
        return f"{e.kind}({e.key})"
    return e.describe()


class ClientSession:
    def __init__(self, source: Source, *, target_app: str, fps: float = 4.0, heartbeat: float = 1.0, jpeg_quality: int = 70,
                 confirm: bool = False, stale_ms: float = 1500, log: Callable[[str], None] = print):
        if not target_app.strip():
            raise ValueError("a client needs a target app")
        self.source = source
        self.target_app = target_app.strip()
        self.fps = max(0.2, min(fps, 30.0))
        self.heartbeat = heartbeat
        self.jpeg_quality = jpeg_quality
        self.confirm = confirm
        self.log = log
        self.clock = SessionClock()
        self.session_id: str | None = None
        self.grid = ChangeGrid()
        self.history = FrameHistory(stale_ms)
        self.mappings: dict[int, Mapping] = {}
        self.latest: Mapping | None = None
        self.rects: list[list[int]] = []
        self.placed: tuple | None = None
        self.seq = 0
        self.last_sent = -1.0
        self.last_jpeg: bytes | None = None
        self.frames_sent = 0
        self.held = HeldState()
        self.reported_held: list[str] = []
        self.queue: asyncio.Queue = asyncio.Queue()
        self.generation = 0
        self.first_frame = asyncio.Event()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="freefall-capture")

    # ---------------------------------------------------------------- lifecycle
    async def run(self, ws, *, text: str | None = None, once: float | None = None) -> str:
        """Drive one session over an open WebSocket. Returns why it ended."""
        await self.send(ws, "session.create", client=CLIENT_NAME, displays=self.source.displays(), modes=[MODE], mode=MODE,
                        input_backend="none", target_app=self.target_app, capabilities=[], drive_consent=False)
        jobs = [asyncio.create_task(c) for c in (self._receive(ws), self._frames(ws), self._commands(ws))]
        if text:
            jobs.append(asyncio.create_task(self._ask(ws, text)))
        if once:
            jobs.append(asyncio.create_task(asyncio.sleep(once, f"done after {once:g} s")))
        try:
            while True:
                done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
                why = next((j.result() for j in done if j.exception() is None and j.result()), None)
                failed = next((j.exception() for j in done if j.exception() is not None), None)
                if failed is not None:
                    return f"disconnected: {printable(failed) or type(failed).__name__}"
                if why:
                    return why
                jobs = [j for j in jobs if not j.done()]
        finally:
            for j in jobs:
                j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            await asyncio.get_running_loop().run_in_executor(self._pool, self.source.close)
            self._pool.shutdown(wait=False)

    async def send(self, ws, kind: str, **data) -> None:
        await ws.send(json.dumps(dict(type=kind, id="evt_" + uuid.uuid4().hex[:20], session=self.session_id, ts=self.clock.now(), data=data)))

    async def _ask(self, ws, text: str) -> None:
        await self.first_frame.wait()  # the brain needs a frame to plan on
        self.log(f"input.text.append {json.dumps(text)}")
        await self.send(ws, "input.text.append", text=text)

    # ------------------------------------------------------------------- frames
    async def _frames(self, ws) -> str:
        loop = asyncio.get_running_loop()
        period, idle = 1.0 / self.fps, False
        while True:
            t0 = loop.time()
            shot = await loop.run_in_executor(self._pool, self.source.grab)
            if self.source.exited:
                return "the target app exited; start a new session for a new one"
            if shot is None and not idle:
                self.log("capture: no window of the target app on screen; sending nothing")
            elif shot is not None:
                if idle:
                    self.log("capture: the target app is back")
                await self.send_frame(ws, shot)
            idle = shot is None
            await asyncio.sleep(max(0.0, period - (loop.time() - t0)))

    async def send_frame(self, ws, shot: Shot) -> bool:
        """Send `shot` when it changed, or as a heartbeat. True when sent."""
        placed = (shot.region, shot.display, shot.rects)
        if placed != self.placed:
            # The same picture somewhere else is a new frame: points map to the screen through its region.
            self.placed = placed
            self.grid.reset()
        changed = self.grid.feed(shot.image)
        now = self.clock.now()
        if changed is None and now - self.last_sent < self.heartbeat:
            return False
        if changed is not None or self.last_jpeg is None:
            self.last_jpeg = encode_jpeg(shot.image, self.jpeg_quality)
        self.seq += 1
        w, h, r = shot.image.width, shot.image.height, shot.region
        await ws.send(HEADER.pack(KIND_JPEG, now, self.seq) + self.last_jpeg)
        # An empty changed_rect marks a heartbeat: same picture, nothing to re-check.
        await self.send(ws, "media.frame.meta", seq=self.seq, width=w, height=h, display=shot.display, scale=1.0,
                        changed_rect=changed or [], region=[float(r.x), float(r.y), float(r.w), float(r.h)], windows=len(shot.rects))
        self.history.record(self.seq, now, changed or [])
        self.latest = self.mappings[self.seq] = Mapping(w, h, float(r.x), float(r.y), float(r.w), float(r.h), shot.display)
        if len(self.mappings) > 64:
            del self.mappings[min(self.mappings)]
        self.rects = shot.rects
        self.last_sent = now
        self.frames_sent += 1
        if self.frames_sent == 1 or self.frames_sent % 20 == 0:
            self.log(f"frame seq={self.seq} {w}x{h} {len(self.last_jpeg) // 1024} KB, {len(shot.rects)} window(s)")
        self.first_frame.set()
        return True

    # ----------------------------------------------------------------- incoming
    async def _receive(self, ws) -> str:
        async for msg in ws:
            if isinstance(msg, bytes):
                continue  # the live agent's voice; this client does not play it
            try:
                event = json.loads(msg)
                kind, data = event["type"], event["data"]
                if not isinstance(kind, str) or not isinstance(data, dict):
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError):
                self.log("ignored a malformed event from the brain")
                continue
            await self.handle(ws, kind, data)
        return "disconnected: the brain closed the session"

    async def handle(self, ws, kind: str, d: dict) -> None:
        if kind == "session.created":
            self.session_id = d.get("session") if isinstance(d.get("session"), str) else None
            self.log(f"session.created brain={printable(d.get('brain'))} provider={printable(d.get('provider'))} "
                     f"decider={printable(d.get('decider'))}")
        elif kind == "computer.label.updated":
            if d.get("label") in ("Paused", "Listening"):
                self.halt()
            self.log(f"label {printable(d.get('label'))}")
        elif kind == "computer.commands":
            for c in d.get("cmds") or []:
                if isinstance(c, dict) and isinstance(c.get("cmd_id"), str) and isinstance(c.get("line"), str):
                    if c.get("frame_seq") is None:
                        c["frame_seq"] = d.get("frame_seq")
                    self.queue.put_nowait((self.generation, c))
        elif kind == "confirm.request":
            # No UI to ask in: the --confirm policy answers, and the default is no.
            self.log(f"confirmation {'approved' if self.confirm else 'denied'} by --confirm policy: {printable(d.get('summary'))}")
            await self.send(ws, "confirm.reply", confirm_id=d.get("confirm_id"), approved=self.confirm)
        elif kind == "ax.query":
            # No accessibility reader yet: no elements, only where the windows are.
            size = [self.latest.shot_w, self.latest.shot_h] if self.latest else None
            await self.send(ws, "ax.result", query_id=d.get("query_id"), app=self.target_app, elements=[], windows=self.rects, frame=size)
        elif kind == "computer.safety.finished":
            self.log(f"safety {printable(d.get('cmd_id'))} {printable(d.get('outcome'))}"
                     + (f": {printable(d.get('reason'))}" if d.get("reason") else ""))
        elif kind == "say":
            self.log(f"say {json.dumps(printable(d.get('text')))}")
        elif kind == "task.updated":
            self.log(f"task {printable(d.get('task_id'))} {printable(d.get('state'))} {json.dumps(printable(d.get('title')))}")
        elif kind == "error":
            self.log(f"error {printable(d.get('code'))}: {printable(d.get('message'))}")

    # ----------------------------------------------------------------- commands
    def is_target(self, name: str) -> bool:
        """True when `name` is the app this session captures: the name it was
        started with, or one the source knows it by (its executable)."""

        def key(text: str) -> str:
            text = text.strip().lower()
            return text[:-4] if text.endswith(".exe") else text

        return key(name) in {key(n) for n in (self.target_app, *getattr(self.source, "names", ())) if n}

    def halt(self) -> None:
        """Drop pending commands and let go of everything held."""
        self.generation += 1
        while not self.queue.empty():
            self.queue.get_nowait()
        release_all(self.held)

    async def _commands(self, ws) -> None:
        """Run queued commands one at a time; acknowledge each."""
        while True:
            generation, c = await self.queue.get()
            if generation != self.generation:
                continue
            result = await self.execute(c)
            if generation != self.generation:
                continue  # halted meanwhile: the brain has moved on
            await self.send(ws, "computer.command.results", results=[result])
            self.log(f"cmd {c['cmd_id']} {'ok' if result['ok'] else 'FAIL'} {printable(c['line'])}"
                     + (f"  error={result['error']}" if result.get("error") else f"  via={result['observed']['via']}"))
            held = self.held.keys + ([f"mouse_{self.held.button}"] if self.held.button else [])
            if held != self.reported_held:
                self.reported_held = held
                await self.send(ws, "client.state", held=held, drive_consent=False)

    async def execute(self, c: dict) -> dict:
        """One command in dry-run: validate it, plan its input, post nothing."""

        def result(ok: bool, error: str | None = None, **observed) -> dict:
            out: dict[str, Any] = dict(cmd_id=c["cmd_id"], ok=ok, at=self.clock.now())
            if error:
                out["error"] = error
            if observed:
                out["observed"] = observed
            return out

        if c.get("mode") != MODE:
            return result(False, "mode_unavailable")
        seq = c.get("frame_seq")
        mapping = (self.mappings.get(seq) if type(seq) is int else None) or self.latest
        parsed = parse_line(c["line"], width=mapping.shot_w if mapping else None, height=mapping.shot_h if mapping else None)
        if not isinstance(parsed, Command):
            return result(False, "bad_command: " + (parsed.reason if isinstance(parsed, Rejected) else "unparsed"))
        a, point = parsed.args, None
        if parsed.verb == "inspect":
            point = (a["x"] + a["w"] // 2, a["y"] + a["h"] // 2)
        elif parsed.verb in POINTER:
            point = (a.get("x", a.get("x1")), a.get("y", a.get("y1")))
        if point and self.history.is_stale(seq if type(seq) is int else None, self.clock.now(), point):
            return result(False, "stale_target")
        if parsed.verb == "wait":
            await asyncio.sleep(a["ms"] / 1000)  # never blocks the receive loop, so Stop still lands
            return result(True, via="noop")
        if parsed.verb == "open":
            # As in the macOS client with a target app: `open` may only name
            # that app, and dry-run opens nothing. Any other name is refused
            # without being looked up, so nothing about this machine leaks.
            if not self.is_target(a["text"]):
                return result(False, "off_target_app")
            return result(True, via="dry-run", open="app")
        try:
            planned = plan_events(parsed, mapping, self.held)
        except ValueError:
            return result(False, "no_frame_mapping")
        via = "dry-run" if parsed.verb in MUTATING or point else "noop"
        if planned:
            return result(True, via=via, planned=[describe(e) for e in planned[:12]])
        return result(True, via=via)


async def connect(url: str, session: ClientSession, **run) -> str:
    """Open the WebSocket to the brain and run `session` on it."""
    from websockets.asyncio.client import connect as dial
    from websockets.exceptions import ConnectionClosed, InvalidHandshake

    try:
        async with dial(url, max_size=16 << 20, proxy=None) as ws:
            session.log(f"connected to {url}, mode {MODE}, target {session.target_app}")
            try:
                return await session.run(ws, **run)
            except ConnectionClosed as exc:
                return f"disconnected: {printable(exc)}"
    except (OSError, InvalidHandshake) as exc:
        session.source.close()
        return f"cannot reach the brain at {url}: {printable(exc)}"
