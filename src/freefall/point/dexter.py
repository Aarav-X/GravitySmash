"""DexterPointer: a fast pointer lane backed by a dexter-server.

The planner hands over one short instruction (`Click the "Apply" button`).
This client streams the target app's frames and a virtual cursor to a
dexter-server (local MLX on a Mac, or a GPU box) at the server's control rate,
asks for a step every few frames, and turns each step into Freefall command
lines that the caller dispatches through the safety gate and the client.

Privacy: frames come only from the session ring, which the client fills with
target-app frames masked to that app's windows. The session never builds a
pointer without a target app. An optional guard box refuses any frame lit
outside it before it leaves the brain.

The cursor Dexter sees is virtual: the last point this lane commanded. In
background mode the real pointer never moves, so a small arrow is drawn at the
virtual point on each frame sent, like the cursor Dexter was trained to see.
"""
from __future__ import annotations

import asyncio
import ipaddress
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from io import BytesIO
from urllib.parse import urlsplit

from PIL import Image, ImageDraw

from . import wire
from .gestures import Lane, classify, presses_twice, to_px
from .wire import Rect

JPEG_QUALITY = 50  # what Dexter's own client sends
LIT = 24
WARMUP_TIMEOUT_S = 240.0  # first MLX forward pass compiles kernels
STEP_TIMEOUT_S = 10.0
OPEN_TIMEOUT_S = 10.0
CURSOR = [(0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12)]
PRESSES = ("click", "double", "drag", "scroll")
LINES_QUEUE_MAXSIZE = 64
MAX_LINES_PER_SESSION = 2048


def _offer_line(queue: "asyncio.Queue", line: str) -> str:
    """Offer one decided line to the bounded sender queue.

    Returns "queued", "coalesced" (a move replaced the oldest queued move),
    "dropped" (an incoming move had nowhere to go), or "overflow" (a
    non-move line arrived while the queue was full of non-moves).
    The drain-and-restore below is synchronous, so the sender task cannot
    consume a line halfway through it.
    """
    try:
        queue.put_nowait(line)
        return "queued"
    except asyncio.QueueFull:
        pass
    is_move = line.split()[:1] == ["move"]
    items: list = []
    while not queue.empty():
        items.append(queue.get_nowait())
    if is_move:
        for i, item in enumerate(items):
            if isinstance(item, str) and item.split()[:1] == ["move"]:
                del items[i]
                break
        else:
            for item in items:
                queue.put_nowait(item)
            return "dropped"
    for item in items:
        queue.put_nowait(item)
    if is_move:
        queue.put_nowait(line)
        return "coalesced"
    return "overflow"


class PointerError(ValueError):
    """Bad pointer config or a dexter-server this client cannot use."""


class _DeadlineExceeded(PointerError):
    """The overall point() deadline (setup + warmup + play) ran out."""


@dataclass
class PointResult:
    status: str  # done | pressed (dry-run) | impossible | timeout | stopped | error
    detail: str = ""
    steps: int = 0
    step_ms: list[float] = field(default_factory=list)  # request sent -> step received
    inference_ms: list[float] = field(default_factory=list)  # as the server reports it
    lines: list[str] = field(default_factory=list)
    setup_ms: float = 0.0  # connect + view + warmup + session
    first_press_ms: float | None = None  # instruction -> first click-like line
    capture: Rect | None = None

    def summary(self) -> str:
        s = f"pointer {self.status}"
        if self.detail:
            s += f" ({self.detail})"
        if self.step_ms:
            ordered = sorted(self.step_ms)
            s += f", {self.steps} steps, step median {ordered[len(ordered) // 2]:.0f} ms, max {ordered[-1]:.0f} ms"
        if self.inference_ms:
            ordered = sorted(self.inference_ms)
            s += f", inference median {ordered[len(ordered) // 2]:.0f} ms"
        s += f", setup {self.setup_ms:.0f} ms"
        if self.first_press_ms is not None:
            s += f", first press {self.first_press_ms:.0f} ms"
        return s


def check_url(url: str) -> str:
    """Validate a dexter-server URL. Errors never echo the URL: it may hold a secret."""
    try:
        parts = urlsplit(url)
        has_userinfo = parts.username is not None or parts.password is not None or "@" in parts.netloc
    except ValueError:
        raise PointerError("dexter url is not a valid URL") from None
    # First, so no later error can print a URL that carries a key.
    if has_userinfo or "@" in url.split("/ws", 1)[0]:
        raise PointerError("dexter url must not carry a user or password; set FREEFALL_DEXTER_KEY instead")
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise PointerError(f"dexter url must be ws:// or wss://host:port/ws (got scheme {parts.scheme or 'none'!r})")
    if parts.path != "/ws" or parts.query or parts.fragment:
        raise PointerError("dexter-server speaks on the /ws path only")
    return url


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False  # any other name may resolve off this Mac


async def probe(url: str, key: str | None = None, timeout: float = 3.0, connect: Callable | None = None,
              allow_cleartext: bool = True) -> str:
    """One config handshake, no frames. Returns a plain status line.

    No frames are sent, so the cleartext-remote refusal does not apply to a
    probe by default; callers that probe a configured pointer have already
    gated the URL through pointer_url(). Pass allow_cleartext=False to
    enforce the DexterPointer rule here too.
    """
    pointer = DexterPointer(url, key=key, connect=connect, allow_cleartext=allow_cleartext)
    t0 = time.perf_counter()
    try:
        ws = await asyncio.wait_for(pointer._open(), timeout)
    except Exception as exc:
        raise PointerError(f"cannot reach {url} ({type(exc).__name__})") from exc
    try:
        await ws.send(wire.config(pointer.package_version))
        _, cfg = await pointer._expect(ws, {"server_config"}, timeout)
    except PointerError:
        raise
    except Exception as exc:
        raise PointerError(f"{url} answered but not as a dexter-server ({type(exc).__name__}: {str(exc)[:120]})") from exc
    finally:
        try:
            await ws.close()
        except Exception:
            pass
    ms = (time.perf_counter() - t0) * 1000
    return f"model {cfg.model or 'unnamed'}, {cfg.control_hz} Hz, handshake {ms:.0f} ms"


def cleartext_remote(url: str) -> bool:
    """ws:// to a host other than this Mac: frames would cross the network unencrypted."""
    parts = urlsplit(url)
    return parts.scheme == "ws" and not is_loopback(parts.hostname)


def lit_bbox(img: Image.Image) -> tuple[int, int, int, int] | None:
    return img.convert("L").point(lambda v: 255 if v > LIT else 0).getbbox()


@dataclass
class _Steps:
    """Request pacing, ported from Dexter's step player."""

    stride: int
    last_request: int | None = None
    awaiting: bool = False
    request_after: int = 0
    steps_end: int = 0
    rows: deque = field(default_factory=deque)  # (frame_id, row) to report as state

    def due(self, frame: int) -> bool:
        if self.last_request is None:
            return True
        return not self.awaiting and frame >= self.request_after and frame - self.last_request >= self.stride

    def requested(self, frame: int) -> None:
        self.last_request = frame
        self.awaiting = True

    def take(self, actions: wire.Actions, frame: int) -> None:
        start = max(frame, self.steps_end)
        end = start + len(actions.rows)
        self.steps_end = end
        self.awaiting = False
        offset = actions.first_frame_id - actions.read_frame_id
        self.request_after = end if presses_twice(actions.rows) else start + max(1, len(actions.rows) - offset)
        self.rows.extend((start + i, row) for i, row in enumerate(actions.rows))


class DexterPointer:
    name = "dexter"

    def __init__(self, url: str, *, key: str | None = None, max_seconds: float = 20.0,
                 guard: Callable[[bytes], None] | None = None, draw_cursor: bool = True,
                 package_version: str = "freefall", connect: Callable | None = None,
                 max_presses: int = 2, max_scrolls: int = 10, allow_cleartext: bool = False,
                 lines_queue_maxsize: int = LINES_QUEUE_MAXSIZE,
                 max_lines_per_session: int = MAX_LINES_PER_SESSION):
        self.url = check_url(url)
        self.allow_cleartext = allow_cleartext
        if cleartext_remote(self.url) and not allow_cleartext:
            raise PointerError(
                "dexter url would send app frames to another host unencrypted; "
                "use wss://, an SSH tunnel to a loopback port, or allow_cleartext=True")
        self.lines_queue_maxsize = lines_queue_maxsize
        self.max_lines_per_session = max_lines_per_session
        self.key = key
        self.max_seconds = max_seconds
        self.max_presses = max_presses  # clicks, double clicks, right clicks, drags per instruction
        self.max_scrolls = max_scrolls
        self.guard = guard
        self.draw_cursor = draw_cursor
        self.package_version = package_version
        self._connect = connect
        # Pooled socket state: the ws (and its config/view) is reused between
        # point() calls instead of reconnecting every time. See _acquire_ws.
        self._ws = None
        self._cfg = None
        self._view_size: tuple[int, int] | None = None
        self._capture: Rect | None = None
        self._pool_lock: asyncio.Lock | None = None

    # ------------------------------------------------------------ frames
    def _source(self, frame) -> Image.Image:
        """Decode one ring frame after the guard passed it."""
        if self.guard is not None:
            self.guard(frame.jpeg)
        with Image.open(BytesIO(frame.jpeg), formats=["JPEG"]) as im:
            im.load()
            return im.convert("RGB")

    def _encode(self, img: Image.Image, capture: Rect, cursor: tuple[int, int] | None) -> bytes:
        crop = img.crop((capture.x, capture.y, capture.x + capture.w, capture.y + capture.h))
        if self.draw_cursor and cursor is not None:
            cx, cy = cursor[0] - capture.x, cursor[1] - capture.y
            pts = [(cx + dx, cy + dy) for dx, dy in CURSOR]
            ImageDraw.Draw(crop).polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0))
        buf = BytesIO()
        crop.save(buf, "JPEG", quality=JPEG_QUALITY)
        return buf.getvalue()

    # ------------------------------------------------------------ socket
    async def _open(self):
        if self._connect is not None:
            return await self._connect(self.url)
        from websockets.asyncio.client import connect

        headers = {"Authorization": f"Bearer {self.key}"} if self.key else None
        return await connect(self.url, additional_headers=headers, compression=None, max_size=1 << 20,
                             open_timeout=OPEN_TIMEOUT_S, proxy=None)

    @staticmethod
    async def _expect(ws, kinds: set[str], timeout: float, deadline: float | None = None):
        own_deadline = time.monotonic() + timeout
        overall = own_deadline if deadline is None else min(own_deadline, deadline)
        while True:
            left = overall - time.monotonic()
            if left <= 0:
                if deadline is not None and time.monotonic() >= deadline:
                    raise _DeadlineExceeded(f"dexter-server deadline exceeded waiting for {'/'.join(sorted(kinds))}")
                raise PointerError(f"no {'/'.join(sorted(kinds))} from dexter-server in {timeout:.0f} s")
            try:
                raw = await asyncio.wait_for(ws.recv(), left)
            except (TimeoutError, asyncio.TimeoutError):
                if deadline is not None and time.monotonic() >= deadline - 1e-9:
                    raise _DeadlineExceeded(f"dexter-server deadline exceeded waiting for {'/'.join(sorted(kinds))}") from None
                raise PointerError(f"no {'/'.join(sorted(kinds))} from dexter-server in {timeout:.0f} s") from None
            kind, value = wire.decode(raw)
            if kind in kinds:
                return kind, value
            if kind not in ("obs_ack", "keepalive", "actions"):
                raise PointerError(f"unexpected {kind} from dexter-server")

    # ------------------------------------------------------------ run
    # ------------------------------------------------------------ pooled socket
    @staticmethod
    def _ws_is_open(ws) -> bool:
        if ws is None:
            return False
        if getattr(ws, "closed", False):
            return False
        # websockets' ClientConnection: close_code stays None while open.
        return getattr(ws, "close_code", None) is None

    async def _discard_pooled(self) -> None:
        ws, self._ws = self._ws, None
        self._cfg = None
        self._view_size = None
        self._capture = None
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def aclose(self) -> None:
        """Close the pooled dexter-server socket, if any. Safe to call repeatedly."""
        if self._pool_lock is None:
            await self._discard_pooled()
            return
        async with self._pool_lock:
            await self._discard_pooled()

    async def _acquire_ws(self, deadline: float):
        """Return (ws, fresh): the pooled socket when still open, else a new one."""
        if self._ws_is_open(self._ws) and self._cfg is not None:
            return self._ws, False
        await self._discard_pooled()
        ws = await asyncio.wait_for(self._open(), timeout=max(0.01, deadline - time.monotonic()))
        self._ws = ws
        return ws, True

    async def point(self, instruction: str, *, frames, dispatch: Callable[[str], Awaitable[bool]],
                    should_stop: Callable[[], bool] = lambda: False, stop_after_press: bool = False) -> PointResult:
        """Run one instruction to done, impossible, timeout or a stop.

        stop_after_press: end with status "pressed" once the first click,
        double click, right click, drag or scroll line ran. Dry-run uses it:
        nothing changes on screen there, so Dexter would never see "done".

        The dexter-server socket is pooled on this instance and reused
        between calls (serialized by a lock); a fresh session_begin is still
        sent per call, and config/view/warmup only on (re)connect or when
        the frame size changed.
        """
        if not instruction.strip():
            return PointResult("error", "empty instruction")
        t_start = time.perf_counter()
        # One overall deadline from entry: setup, warmup and play all share
        # the pointer_max_seconds budget, so a stalled warmup cannot spend
        # WARMUP_TIMEOUT_S before the play timer even starts.
        deadline = time.monotonic() + self.max_seconds
        frame = frames.newest()
        if frame is None:
            return PointResult("error", "no frame")
        try:
            img = self._source(frame)
        except Exception as exc:
            return PointResult("error", f"frame guard: {exc}")
        if self._pool_lock is None:
            self._pool_lock = asyncio.Lock()
        async with self._pool_lock:
            return await self._point_locked(instruction, frames, dispatch, should_stop,
                                            stop_after_press, frame, img, t_start, deadline)

    async def _point_locked(self, instruction, frames, dispatch, should_stop, stop_after_press,
                            frame, img, t_start, deadline) -> PointResult:
        self._stop_after_press = stop_after_press
        try:
            ws, fresh = await self._acquire_ws(deadline)
        except (TimeoutError, asyncio.TimeoutError):
            return PointResult("timeout", f"no done after {self.max_seconds:.0f} s")
        except Exception as exc:
            return PointResult("error", f"cannot reach dexter-server at {self.url}: {type(exc).__name__}")
        played = [False]

        async def retry() -> PointResult | None:
            """One retry on a fresh connection, only when clean (pooled socket,
            nothing played yet, time left in the entry deadline)."""
            if fresh or played[0] or deadline - time.monotonic() <= 0.05:
                return None
            await self._discard_pooled()
            try:
                ws2, _ = await self._acquire_ws(deadline)
            except (TimeoutError, asyncio.TimeoutError):
                return PointResult("timeout", f"no done after {self.max_seconds:.0f} s")
            except Exception as exc:
                return PointResult("error", f"cannot reach dexter-server at {self.url}: {type(exc).__name__}")
            try:
                return await self._session(ws2, instruction, frames, frame, img, dispatch,
                                           should_stop, t_start, deadline, True, [False])
            except _DeadlineExceeded:
                await self._discard_pooled()
                return PointResult("timeout", f"no done after {self.max_seconds:.0f} s")
            except (PointerError, wire.WireError) as exc:
                await self._discard_pooled()
                return PointResult("error", str(exc)[:300])
            except (OSError, TimeoutError) as exc:
                await self._discard_pooled()
                return PointResult("error", f"dexter-server connection: {type(exc).__name__}")
            except Exception as exc:  # websockets.ConnectionClosed and friends
                await self._discard_pooled()
                return PointResult("error", f"dexter-server: {type(exc).__name__}: {str(exc)[:200]}")
            except BaseException:
                await self._discard_pooled()
                raise

        try:
            return await self._session(ws, instruction, frames, frame, img, dispatch, should_stop,
                                       t_start, deadline, fresh, played)
        except _DeadlineExceeded:
            await self._discard_pooled()
            return PointResult("timeout", f"no done after {self.max_seconds:.0f} s")
        except (PointerError, wire.WireError) as exc:
            retried = await retry()
            if retried is not None:
                return retried
            await self._discard_pooled()
            return PointResult("error", str(exc)[:300])
        except (OSError, TimeoutError) as exc:
            retried = await retry()
            if retried is not None:
                return retried
            await self._discard_pooled()
            return PointResult("error", f"dexter-server connection: {type(exc).__name__}")
        except Exception as exc:  # websockets.ConnectionClosed and friends
            retried = await retry()
            if retried is not None:
                return retried
            await self._discard_pooled()
            return PointResult("error", f"dexter-server: {type(exc).__name__}: {str(exc)[:200]}")
        except BaseException:
            await self._discard_pooled()
            raise

    async def _session(self, ws, instruction, frames, frame, img, dispatch, should_stop, t_start, deadline=None, fresh=True, played=None) -> PointResult:
        if deadline is None:
            deadline = time.monotonic() + self.max_seconds
        size = (frame.width, frame.height)
        if fresh or self._cfg is None:
            # Full setup only on (re)connect: config + view + warmup.
            await ws.send(wire.config(self.package_version))
            _, cfg = await self._expect(ws, {"server_config"}, OPEN_TIMEOUT_S, deadline)
            if not cfg.image_on_every_capture or cfg.combine != "play_steps":
                raise PointerError("this dexter-server does not serve a step model")
            self._cfg = cfg
            need_view = True
            need_warmup = True
        else:
            # Pooled socket: the server kept our config; only a frame-size
            # change needs a fresh view (no config, no warmup).
            cfg = self._cfg
            need_view = self._view_size != size or self._capture is None
            need_warmup = False
        if need_view:
            display = Rect(0, 0, *size)
            box = lit_bbox(img)
            wanted = Rect(box[0], box[1], box[2] - box[0], box[3] - box[1]) if box else display
            await ws.send(wire.view(display, wanted))
            kind, value = await self._expect(ws, {"view_set", "view_refused"}, OPEN_TIMEOUT_S, deadline)
            if kind == "view_refused" and wanted != display:
                await ws.send(wire.view(display, display))
                kind, value = await self._expect(ws, {"view_set", "view_refused"}, OPEN_TIMEOUT_S, deadline)
            if kind == "view_refused":
                raise PointerError(f"dexter-server refused the {size[0]}x{size[1]} frame: {value}")
            capture: Rect = value
            if capture.x < 0 or capture.y < 0 or capture.x + capture.w > size[0] or capture.y + capture.h > size[1]:
                raise PointerError(f"dexter-server set a view {capture} outside the {size[0]}x{size[1]} frame")
            self._capture = capture
            self._view_size = size
        else:
            assert self._capture is not None  # need_view covered the None case above
            capture = self._capture
        lane = Lane(capture, cursor=(capture.x + capture.w // 2, capture.y + capture.h // 2))
        if need_warmup:
            await ws.send(wire.warmup(self._encode(img, capture, lane.cursor)))
            await self._expect(ws, {"warmup_done"}, WARMUP_TIMEOUT_S, deadline)
        sid = "ff_" + uuid.uuid4().hex[:20]
        await ws.send(wire.session("session_begin", sid))
        await self._expect(ws, {"session_ready"}, OPEN_TIMEOUT_S, deadline)
        result = PointResult("timeout", capture=capture)
        result.setup_ms = (time.perf_counter() - t_start) * 1000
        try:
            if played is not None:
                played[0] = True
            await self._play(ws, sid, cfg, instruction, frames, frame, img, lane, dispatch, should_stop, result, deadline)
        finally:
            result.lines = list(lane.sent)
            try:
                remaining = deadline - time.monotonic()
                if remaining > 0.05:
                    await ws.send(wire.session("session_end", sid))
                    await self._expect(ws, {"session_ended"}, min(2.0, remaining), deadline)
            except Exception:
                pass
        return result

    async def _play(self, ws, sid, cfg, instruction, frames, frame, img, lane, dispatch, should_stop, result, deadline=None):
        if deadline is None:
            deadline = time.monotonic() + self.max_seconds
        hz = cfg.control_hz
        steps = _Steps(cfg.request_stride)
        queue: asyncio.Queue = asyncio.Queue(maxsize=self.lines_queue_maxsize)
        failed: list[str] = []
        requested_at: dict[int, float] = {}
        state = [0.5, 0.5, 0.0, 0.0, 0.0]
        cx, cy = lane.cursor
        state[0], state[1] = (cx - lane.capture.x) / lane.capture.w, (cy - lane.capture.y) / lane.capture.h
        t0 = time.perf_counter()
        ending: list[str] = []
        used = {False: 0, True: 0}  # click-like presses, scrolls
        dropped: list[str] = []
        lines_received = [0]  # flood guard: total lines generated this session

        def drop(reason: str) -> None:
            """End with an error and send none of the lines still queued."""
            dropped.append(reason)
            result.status, result.detail = "error", reason
            while not queue.empty():
                queue.get_nowait()

        def frame_now() -> int:
            return int((time.perf_counter() - t0) * hz)

        closing = asyncio.Event()  # set in finally: drain (clean) or drop+cancel

        async def sender() -> None:
            # In order, one at a time: each line waits for the gate and the client.
            # The short get() poll lets a closing sender notice an empty queue
            # without needing a sentinel that may not fit in a full queue.
            while True:
                if dropped or (closing.is_set() and queue.empty()):
                    return
                try:
                    line = await asyncio.wait_for(queue.get(), timeout=0.05)
                except (TimeoutError, asyncio.TimeoutError):
                    continue
                if line is None or dropped:
                    return
                try:
                    ok = await dispatch(line)
                except Exception as exc:
                    ok = False
                    failed.append(f"{line}: {type(exc).__name__}")
                if not ok:
                    failed.append(line)
                    return
                if result.first_press_ms is None and line.split()[0] in PRESSES:
                    result.first_press_ms = (time.perf_counter() - t0) * 1000
                    if self._stop_after_press:
                        ending.append("pressed")
                        return

        async def receiver() -> None:
            while True:
                kind, value = wire.decode(await ws.recv())
                if kind != "actions":
                    if kind in ("obs_ack", "keepalive"):
                        continue
                    raise PointerError(f"unexpected {kind} during a session")
                if value.session_id != sid:
                    raise PointerError("actions for another session")
                sent = requested_at.pop(value.read_frame_id, None)
                if sent is not None:
                    result.step_ms.append((time.perf_counter() - sent) * 1000)
                result.inference_ms.append(value.inference_ms)
                result.steps += 1
                steps.take(value, frame_now())
                if value.step_status in ("complete", "impossible"):
                    ending.append("done" if value.step_status == "complete" else "impossible")
                    return
                g = classify(value.rows, lane.held, cfg.button_threshold, cfg.scroll_threshold, cfg.scroll_gain)
                for line in lane.lines(g):
                    lines_received[0] += 1
                    if lines_received[0] > self.max_lines_per_session:
                        drop(f"line limit ({self.max_lines_per_session}) reached")
                        if not ending:
                            ending.append("error")
                        return
                    verb = line.split()[0]
                    used[verb == "scroll"] += verb in PRESSES
                    if used[False] > self.max_presses or used[True] > self.max_scrolls:
                        # The screen did not show the effect Dexter wanted, so it
                        # presses again. Never repeat a click without limit.
                        result.detail = f"press limit ({self.max_presses} clicks, {self.max_scrolls} scrolls) reached"
                        ending.append("stopped")
                        return
                    if _offer_line(queue, line) == "overflow":
                        drop("line queue full")
                        if not ending:
                            ending.append("error")
                        return

        await ws.send(wire.instruction(sid, instruction, 0))
        send_task = asyncio.create_task(sender())
        recv_task = asyncio.create_task(receiver())
        seq = frame.seq
        cached: tuple = (None, b"")
        last_frame_id = -1
        try:
            while True:
                if ending:
                    result.status = ending[0]
                    break
                if recv_task.done():
                    recv_task.result()  # raises what broke the stream
                    result.status = ending[0] if ending else "error"
                    break
                if failed or send_task.done():
                    result.status, result.detail = "stopped", f"command not run: {failed[0] if failed else '?'}"
                    break
                await asyncio.sleep(0)  # let the sender and receiver run between ticks
                if should_stop():
                    result.status, result.detail = "stopped", "interrupted"
                    break
                if time.monotonic() >= deadline:
                    result.status, result.detail = "timeout", f"no done after {self.max_seconds:.0f} s"
                    break
                fid = frame_now()
                if fid <= last_frame_id:
                    await asyncio.sleep((last_frame_id + 1) / hz - (time.perf_counter() - t0))
                    continue
                last_frame_id = fid
                newest = frames.newest()
                if newest is not None and newest.seq != seq:
                    if (newest.width, newest.height) != (frame.width, frame.height):
                        # The app crop changed (window resized or moved to
                        # another display): pending points are in the old frame.
                        drop("frame size changed")
                        break
                    try:
                        img = self._source(newest)  # guard every new frame
                    except Exception as exc:
                        drop(f"frame guard refused a frame mid-run: {str(exc)[:200]}")
                        break
                    seq = newest.seq
                while steps.rows and steps.rows[0][0] <= fid:
                    _, row = steps.rows.popleft()
                    state = [row[0], row[1], float(row[2] > cfg.button_threshold),
                             float(row[3] > cfg.button_threshold),
                             row[4] if abs(row[4]) >= cfg.scroll_threshold else 0.0]
                request = steps.due(fid)
                if request:
                    steps.requested(fid)
                    requested_at[fid] = time.perf_counter()
                key = (seq, _cursor_px(state, lane.capture))
                if key != cached[0]:
                    cached = (key, self._encode(img, lane.capture, key[1]))
                jpeg = cached[1]
                await ws.send(wire.obs(sid, jpeg, tuple(state), fid, fid / hz, request))
                state[4] = 0.0  # a scroll is reported once
        finally:
            recv_task.cancel()
            await asyncio.gather(recv_task, return_exceptions=True)
            clean = result.status in ("done", "pressed") and not dropped and not failed
            closing.set()
            if clean:
                # Let lines already decided finish, but only within the
                # remaining overall budget (and never past STEP_TIMEOUT_S).
                remaining = deadline - time.monotonic()
                drain_s = min(STEP_TIMEOUT_S, remaining) if remaining > 0 else 0.0
                try:
                    await asyncio.wait_for(send_task, timeout=drain_s)
                except (TimeoutError, asyncio.TimeoutError):
                    send_task.cancel()
                    await asyncio.gather(send_task, return_exceptions=True)
                except Exception:
                    await asyncio.gather(send_task, return_exceptions=True)
            else:
                # Timeout / error / stop: drop queued lines at once and cancel
                # the sender, then await it so no task outlives this result.
                while not queue.empty():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                send_task.cancel()
                await asyncio.gather(send_task, return_exceptions=True)
            if failed and result.status not in ("stopped", "error"):
                result.status, result.detail = "stopped", f"command not run: {failed[0]}"


def _cursor_px(state, capture: Rect) -> tuple[int, int]:
    return to_px(state[0], state[1], capture)
