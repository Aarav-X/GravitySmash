"""Audit wave-2 tests: Gemini rotation, Dexter deadline/queue, Realtime error
shapes, live backend event robustness, Found expiry, resample fast path.
All fakes: no network, no unix sockets."""
from __future__ import annotations

import asyncio
import array
import json
import math
import time
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import msgpack
import pytest
from PIL import Image
from websockets.exceptions import ConnectionClosedOK
from websockets.frames import Close

from freefall.live.base import error_text as live_error_text
from freefall.live.base import resample_pcm16
from freefall.live.gemini import GeminiLiveBackend
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.qwen import QwenOmniBackend
from freefall.live.resolve import Found, Resolver, is_fresh
from freefall.point.dexter import DexterPointer, PointerError, PointResult, _offer_line
from freefall.point.gestures import Lane
from freefall.point.wire import Rect
from freefall.providers.base import ProviderError
from freefall.providers.gemini_live import GeminiLiveSession, LiveSessionConfig
from freefall.providers.openai_realtime import OpenAIRealtime


# --------------------------------------------------------------- resample
def _reference_resample(pcm: bytes, src: int, dst: int) -> bytes:
    if src == dst or not pcm:
        return pcm
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    n = len(a)
    m = max(1, int(n * dst / src))
    out = array.array("h", bytes(2 * m))
    ratio = src / dst
    for i in range(m):
        x = i * ratio
        j = int(x)
        f = x - j
        s0 = a[j] if j < n else a[-1]
        s1 = a[j + 1] if j + 1 < n else s0
        out[i] = int(s0 + (s1 - s0) * f)
    return out.tobytes()


def _pcm(n: int) -> bytes:
    a = array.array("h", [int(12000 * math.sin(i / 7.0)) for i in range(n)])
    return a.tobytes()


def test_resample_integer_ratio_downsample_matches_reference():
    pcm = _pcm(4800)
    got = resample_pcm16(pcm, 48000, 16000)
    assert got == _reference_resample(pcm, 48000, 16000)
    assert len(got) == 1600 * 2


def test_resample_non_integer_and_upsample_match_reference():
    pcm = _pcm(4410)
    assert resample_pcm16(pcm, 44100, 16000) == _reference_resample(pcm, 44100, 16000)
    pcm2 = _pcm(1600)
    assert resample_pcm16(pcm2, 16000, 48000) == _reference_resample(pcm2, 16000, 48000)
    assert resample_pcm16(pcm2, 16000, 16000) == pcm2


# --------------------------------------------------------------- Found expiry
def test_found_positional_construction_still_works():
    f = Found(10, 20, "Search", "ax", 3.5)
    assert f.frame_seq is None and f.found_at is None
    assert f.as_dict() == {"x": 10, "y": 20, "label": "Search", "via": "ax", "ms": 3.5}


def test_is_fresh_seq_and_ttl():
    f = Found(1, 2, "x", "ax", 1.0, frame_seq=5, found_at=100.0)
    assert is_fresh(f, 5, 10.0, now=105.0)
    assert f.is_fresh(5, 10.0, now=105.0)
    assert not is_fresh(f, 6, 10.0, now=105.0)  # frame moved on
    assert not is_fresh(f, 5, 10.0, now=111.0)  # TTL expired
    assert is_fresh(f)  # no criteria: nothing to be stale against
    bare = Found(1, 2, "x", "ax", 1.0)
    assert not is_fresh(bare, 5)  # cannot prove same frame
    assert not is_fresh(bare, None, 10.0, now=100.0)  # cannot prove age


def test_resolver_stamps_frame_seq_and_found_at():
    async def ax():
        return [{"x": 10, "y": 10, "w": 20, "h": 10, "role": "AXSearchField", "title": "Search"}]

    resolver = Resolver(ax, None, lambda: SimpleNamespace(seq=7))
    found = asyncio.run(resolver.find("search", wait_s=0.1))
    assert found is not None and found.frame_seq == 7 and found.found_at is not None
    assert is_fresh(found, 7, 60.0)


# --------------------------------------------------------------- Gemini Live
def test_gemini_recv_message_timeout_raises_provider_error():
    class HangWS:
        async def recv(self):
            await asyncio.sleep(30)
            return "{}"

    async def go():
        session = GeminiLiveSession(model="gemini-4-live", api_key="k", recv_timeout_s=0.05)
        session._ws = HangWS()
        with pytest.raises(ProviderError, match="timed out"):
            await session.recv_message()

    asyncio.run(go())


def test_gemini_rotate_budget_and_backoff():
    cfg = LiveSessionConfig(max_reconnects=2, rotation_backoff_base_s=0.1, rotation_backoff_cap_s=0.25)
    delays: list[float] = []

    async def fake_sleep(d):
        delays.append(d)

    async def go():
        session = GeminiLiveSession(model="gemini-4-live", api_key="k", config=cfg)
        session.state.resumption_handle = "h1"
        session.state.resumption_handle_at = session._clock()
        session.sleep = fake_sleep
        session._backoff_jitter = lambda d: 0.0
        session.connect = AsyncMock(return_value=None)
        assert await session._rotate() is True
        assert await session._rotate() is True
        assert await session._rotate() is False  # budget exhausted in window
        return session

    session = asyncio.run(go())
    assert delays == [0.1, 0.2]
    assert session.state.reconnect_count == 2


def test_gemini_connect_failure_clears_half_open_socket():
    async def go():
        session = GeminiLiveSession(model="gemini-4-live", api_key="k")
        ws = AsyncMock()
        ws.send = AsyncMock(side_effect=RuntimeError("setup boom"))
        cm = AsyncMock()
        cm.__aenter__.return_value = ws
        with patch("freefall.providers.gemini_live.connect", return_value=cm):
            with pytest.raises(RuntimeError, match="setup boom"):
                await session.connect()
            assert session._ws is None and session._ws_cm is None
            session.sleep = AsyncMock(return_value=None)
            session._backoff_jitter = lambda d: 0.0
            assert await session._rotate() is False
            assert session._ws is None and session._ws_cm is None

    asyncio.run(go())


# --------------------------------------------------------------- OpenAI Realtime provider
def _rt_ws(recv_items):
    ws = AsyncMock()
    ws.send = AsyncMock(return_value=None)
    ws.recv = AsyncMock(side_effect=list(recv_items))
    cm = AsyncMock()
    cm.__aenter__.return_value = ws
    return ws, cm


def test_openai_realtime_missing_key_is_provider_error(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def go():
        provider = OpenAIRealtime(api_key=None)
        with pytest.raises(ProviderError, match="OPENAI_API_KEY"):
            async for _ in provider.stream([SimpleNamespace(role="user", content="hi")]):
                pass

    asyncio.run(go())


@pytest.mark.parametrize("err", ["boom-str", {"code": "rate_limited", "message": "slow"}, {}, None])
def test_openai_realtime_error_shapes(err):
    payload = {"type": "error"}
    if err is not None or True:
        payload["error"] = err
    ws, cm = _rt_ws([json.dumps(payload)])

    async def go():
        provider = OpenAIRealtime(api_key="k")
        with patch("freefall.providers.openai_realtime.connect", return_value=cm):
            with pytest.raises(ProviderError, match="Realtime error"):
                async for _ in provider.stream([SimpleNamespace(role="user", content="hi")]):
                    pass

    asyncio.run(go())


# --------------------------------------------------------------- live backends
async def _collect(gen):
    return [ev async for ev in gen]


def test_live_openai_events_malformed_json_and_none_ws_become_closed():
    async def go():
        backend = OpenAIRealtimeBackend(api_key="k")
        ws = SimpleNamespace(recv=AsyncMock(return_value="not json{"))
        backend._ws = ws
        events = await _collect(backend.events())
        assert [e.kind for e in events] == ["error", "closed"]
        backend._ws = None
        events = await _collect(backend.events())
        assert [e.kind for e in events] == ["error", "closed"]
        assert "not connected" in events[0].text

    asyncio.run(go())


def test_live_openai_events_error_payload_shapes():
    closed = ConnectionClosedOK(Close(1000, ""), None)

    async def go():
        backend = OpenAIRealtimeBackend(api_key="k")
        ws = SimpleNamespace(recv=AsyncMock(side_effect=[
            json.dumps({"type": "error", "error": "boom-str"}),
            json.dumps({"type": "error", "error": {"message": "slow down"}}),
            json.dumps({"type": "error"}),
            closed,
        ]))
        backend._ws = ws
        events = await _collect(backend.events())
        texts = [e.text for e in events if e.kind == "error"]
        assert texts[0] == "boom-str" and texts[1] == "slow down" and texts[2] == "unknown"
        assert events[-1].kind == "closed"

    asyncio.run(go())


def test_qwen_inherits_safe_events():
    async def go():
        backend = QwenOmniBackend(api_key="k")
        backend._ws = SimpleNamespace(recv=AsyncMock(return_value="garbage"))
        events = await _collect(backend.events())
        assert [e.kind for e in events] == ["error", "closed"]
        assert live_error_text("x") == "x"

    asyncio.run(go())


def test_live_gemini_events_str_error_payload():
    class FakeSession:
        def __init__(self):
            self.items = [{"error": "boom-str"}, {"error": {"status": "UNAVAILABLE"}}]

        async def recv_message(self):
            if self.items:
                return self.items.pop(0)
            raise ProviderError("done")

    async def go():
        backend = GeminiLiveBackend(api_key="k")
        backend.session = FakeSession()
        events = await _collect(backend.events())
        texts = [e.text for e in events if e.kind == "error"]
        assert texts[0] == "boom-str" and texts[1] == "UNAVAILABLE"
        assert events[-1].kind == "closed"

    asyncio.run(go())


# --------------------------------------------------------------- Dexter: cleartext
def test_dexter_cleartext_remote_refused_at_construction():
    with pytest.raises(PointerError, match="unencrypted"):
        DexterPointer("ws://10.0.0.5:8765/ws")
    with pytest.raises(PointerError, match="unencrypted"):
        DexterPointer("ws://gpu.example:8765/ws")
    DexterPointer("ws://127.0.0.1:8770/ws")  # loopback always fine
    DexterPointer("ws://10.0.0.5:8765/ws", allow_cleartext=True)
    DexterPointer("wss://gpu.example/ws")


# --------------------------------------------------------------- Dexter: queue helper
def test_offer_line_coalesces_moves_and_overflows_non_moves():
    q: asyncio.Queue = asyncio.Queue(maxsize=3)
    q.put_nowait("move 1 1")
    q.put_nowait("click 2 2")
    q.put_nowait("move 3 3")
    assert _offer_line(q, "move 4 4") == "coalesced"
    assert [q.get_nowait() for _ in range(3)] == ["click 2 2", "move 3 3", "move 4 4"]

    q2: asyncio.Queue = asyncio.Queue(maxsize=2)
    q2.put_nowait("click 1 1")
    q2.put_nowait("click 2 2")
    assert _offer_line(q2, "click 3 3") == "overflow"
    assert _offer_line(q2, "move 9 9") == "dropped"  # no old move to replace
    assert [q2.get_nowait() for _ in range(2)] == ["click 1 1", "click 2 2"]


# --------------------------------------------------------------- Dexter: deadline + play fakes
W, H = 400, 300


def _jpeg():
    im = Image.new("RGB", (W, H), "black")
    im.paste((200, 200, 200), (100, 80, 300, 220))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _frame(seq=1):
    return SimpleNamespace(jpeg=_jpeg(), width=W, height=H, seq=seq, t=0.0)


class _Ring:
    def __init__(self, frame):
        self._frame = frame

    def newest(self):
        return self._frame


def _pack(kind, **fields):
    return msgpack.packb({"type": kind, **fields}, use_bin_type=True)


_SERVER_CONFIG = dict(
    protocol_version=106, control_hz=30,
    image_schedule=dict(request_stride=4, images_per_request=1, image_stride=1, image_on_every_capture=True),
    play=dict(button_threshold=0.5, cursor_deadzone=0.0, scroll_threshold=0.5, scroll_gain=1.0),
    combine=dict(name="play_steps", numbers={}), model="dexter-1-0.8b", allowed_features=[],
)


def test_dexter_deadline_covers_warmup_stall():
    class StallWS:
        def __init__(self):
            self._q: asyncio.Queue = asyncio.Queue()

        async def send(self, data):
            kind = msgpack.unpackb(data, raw=False)["type"]
            if kind == "config":
                await self._q.put(_pack("server_config", **_SERVER_CONFIG))
            elif kind == "view":
                await self._q.put(_pack("view_set", capture=Rect(10, 10, 100, 80).to_map()))
            # warmup: never answered -> recv stalls

        async def recv(self):
            return await self._q.get()

        async def close(self):
            pass

    async def go():
        ws = StallWS()

        async def connect(url):
            return ws

        seen: list[str] = []

        async def dispatch(line):
            seen.append(line)
            return True

        p = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=0.4, connect=connect)
        t0 = time.monotonic()
        result = await p.point("Click OK", frames=_Ring(_frame()), dispatch=dispatch)
        elapsed = time.monotonic() - t0
        assert elapsed < 3, elapsed  # not WARMUP_TIMEOUT_S=240
        assert result.status == "timeout"
        assert seen == []

    asyncio.run(go())


def _rows(x, y, click=False):
    left = (1, 0, 0, 0) if click else (0, 0, 0, 0)
    return [[x, y, float(left[i]), 0.0, 0.0] for i in range(4)]


class _PlayWS:
    def __init__(self, sid, rows_fn, pace=0.001):
        self.sid = sid
        self.rows_fn = rows_fn
        self.pace = pace
        self.n = 0

    async def send(self, data):
        pass

    async def recv(self):
        await asyncio.sleep(self.pace)
        self.n += 1
        return _pack("actions", session_id=self.sid, rows=self.rows_fn(self.n),
                     first_frame_id=self.n + 2, read_frame_id=self.n, inference_ms=1.0)


def _play_cfg():
    return SimpleNamespace(control_hz=1000, request_stride=1, button_threshold=0.5,
                           scroll_threshold=0.5, scroll_gain=1.0)


async def _run_play(pointer, dispatch, rows_fn, seconds):
    frame = _frame()
    ws = _PlayWS("s1", rows_fn)
    lane = Lane(Rect(0, 0, W, H), cursor=(200, 150))
    img = Image.open(BytesIO(frame.jpeg)).convert("RGB")
    result = PointResult("timeout")
    t0 = time.monotonic()
    await pointer._play(ws, "s1", _play_cfg(), "Click OK", _Ring(frame), frame, img, lane,
                         dispatch, lambda: False, result, time.monotonic() + seconds)
    elapsed = time.monotonic() - t0
    pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()]
    return result, elapsed, pending


def test_dexter_timeout_drops_queue_and_awaits_sender():
    async def go():
        dispatched: list[str] = []
        block = asyncio.Event()

        async def dispatch(line):
            dispatched.append(line)
            await block.wait()  # sender stalls on the first line
            return True

        p = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=0.35, lines_queue_maxsize=8)
        result, elapsed, pending = await _run_play(
            p, dispatch, lambda n: _rows(0.2 if n % 2 else 0.8, 0.5), seconds=0.35)
        assert result.status == "timeout"
        assert elapsed < 3  # queued lines were dropped, not drained for 10 s
        assert len(dispatched) == 1
        assert pending == []

    asyncio.run(go())


def test_dexter_non_move_overflow_stops_lane_with_error():
    async def go():
        async def dispatch(line):
            await asyncio.Event().wait()
            return True

        p = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=5, lines_queue_maxsize=4, max_presses=100)
        result, elapsed, pending = await _run_play(
            p, dispatch, lambda n: _rows(0.2 if n % 2 else 0.8, 0.5, click=True), seconds=5)
        assert result.status == "error" and "queue" in result.detail
        assert elapsed < 3 and pending == []

    asyncio.run(go())


def test_dexter_line_flood_cap_stops_lane():
    async def go():
        async def dispatch(line):
            return True

        p = DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=5, max_lines_per_session=10)
        result, elapsed, pending = await _run_play(
            p, dispatch, lambda n: _rows(0.2 if n % 2 else 0.8, 0.5), seconds=5)
        assert result.status == "error" and "line limit" in result.detail
        assert elapsed < 3 and pending == []

    asyncio.run(go())
