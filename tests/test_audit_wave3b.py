"""Wave-3 tests: voice partial throttle + Dexter connection pooling."""

import array
import asyncio
import math
from io import BytesIO
from types import SimpleNamespace

import msgpack
from PIL import Image

from freefall.audio import FakeSTT, VoicePipeline, write_wav
from freefall.audio.sources import wav_chunks
from freefall.decide.fake import FakeDecider
from freefall.point.dexter import DexterPointer
from freefall.point.wire import Rect

RATE = 16000


# --------------------------------------------------------------- voice throttle
def _tone(seconds, amp=8000, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def _silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def test_voice_partial_throttle_limits_transcribe_calls(tmp_path):
    """A long utterance with a fast partial_every_s must not re-transcribe the
    growing buffer every fraction of a second: first partial only after ~2 s
    of utterance, then at most one partial per >=1 s of new audio."""
    path = tmp_path / "long.wav"
    write_wav(path, _tone(4.0) + _silence(0.8), RATE)
    stt = FakeSTT("search for jev in the browser please right now")
    intents = []
    pipe = VoicePipeline(
        stt,
        FakeDecider({"addressed_to_agent": 0.95, "intent_complete": 0.9}),
        partial_every_s=0.25,  # old behaviour: a partial every ~0.25 s (~16 uploads)
        on_intent=intents.append,
    )
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=True, chunk_ms=30)))
    partials = [e for e in events if e.kind == "partial"]
    finals = [e for e in events if e.kind == "final"]
    assert finals  # final transcription unchanged
    assert partials and partials[0].t >= 1.8  # no partial in the first ~2 s
    assert len(partials) <= 4
    assert stt.calls == len(partials) + 1  # partials + the one final
    assert stt.calls <= 5
    assert intents  # intent still fires, from a throttled partial


# --------------------------------------------------------------- Dexter pooling
W, H = 400, 300


def _jpeg(w=W, h=H):
    im = Image.new("RGB", (w, h), "black")
    im.paste((200, 200, 200), (100, 80, 300, 220))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def _pack(kind, **fields):
    return msgpack.packb({"type": kind, **fields}, use_bin_type=True)


_SERVER_CONFIG = dict(
    protocol_version=106, control_hz=30,
    image_schedule=dict(request_stride=4, images_per_request=1, image_stride=1, image_on_every_capture=True),
    play=dict(button_threshold=0.5, cursor_deadzone=0.0, scroll_threshold=0.5, scroll_gain=1.0),
    combine=dict(name="play_steps", numbers={}), model="dexter-1-0.8b", allowed_features=[],
)


class _FakeWS:
    """In-memory dexter-server speaking just enough protocol for point()."""

    def __init__(self):
        self._q: asyncio.Queue = asyncio.Queue()
        self.kinds: list[str] = []
        self.closed = False
        self.broken = False

    async def send(self, data):
        if self.broken:
            raise OSError("broken pipe")
        raw = msgpack.unpackb(data, raw=False)
        kind = raw["type"]
        self.kinds.append(kind)
        if kind == "config":
            await self._q.put(_pack("server_config", **_SERVER_CONFIG))
        elif kind == "view":
            await self._q.put(_pack("view_set", capture=Rect(10, 10, 100, 80).to_map()))
        elif kind == "warmup":
            await self._q.put(_pack("warmup_done"))
        elif kind == "session_begin":
            await self._q.put(_pack("session_ready", session_id=raw["session_id"]))
        elif kind == "session_end":
            await self._q.put(_pack("session_ended", session_id=raw["session_id"]))
        elif kind == "obs" and raw.get("request"):
            await self._q.put(_pack("obs_ack", session_id=raw["session_id"], frame_id=raw["frame_id"]))
            rows = [[0.5, 0.5, 0.0, 0.0, 0.0] for _ in range(4)]
            await self._q.put(_pack("actions", session_id=raw["session_id"], rows=rows,
                                    first_frame_id=raw["frame_id"] + 2, read_frame_id=raw["frame_id"],
                                    inference_ms=1.0, step_status="complete"))

    async def recv(self):
        return await self._q.get()

    async def close(self):
        self.closed = True


class _Ring:
    def __init__(self, w=W, h=H):
        self.frame = SimpleNamespace(jpeg=_jpeg(w, h), width=w, height=h, seq=1, t=0.0)

    def newest(self):
        return self.frame


def _make_pointer(made):
    async def connect(url):
        ws = _FakeWS()
        made.append(ws)
        return ws

    return DexterPointer("ws://127.0.0.1:8770/ws", max_seconds=5, connect=connect)


async def _dispatch_ok(line):
    return True


def test_dexter_pool_reuses_one_connection_across_points():
    async def go():
        made = []
        p = _make_pointer(made)
        r1 = await p.point("Click OK", frames=_Ring(), dispatch=_dispatch_ok)
        r2 = await p.point("Click OK again", frames=_Ring(), dispatch=_dispatch_ok)
        assert r1.status == "done" and r2.status == "done"
        assert len(made) == 1  # one connect for two point() calls
        ws = made[0]
        assert ws.kinds.count("config") == 1
        assert ws.kinds.count("view") == 1
        assert ws.kinds.count("warmup") == 1
        assert ws.kinds.count("session_begin") == 2  # fresh session per point
        assert ws.kinds.count("session_end") == 2
        await p.aclose()
        assert ws.closed

    asyncio.run(go())


def test_dexter_pool_resends_view_on_frame_size_change():
    async def go():
        made = []
        p = _make_pointer(made)
        r1 = await p.point("Click OK", frames=_Ring(400, 300), dispatch=_dispatch_ok)
        r2 = await p.point("Click OK again", frames=_Ring(800, 600), dispatch=_dispatch_ok)
        assert r1.status == "done" and r2.status == "done"
        assert len(made) == 1
        ws = made[0]
        assert ws.kinds.count("view") == 2  # resent when the frame size changed
        assert ws.kinds.count("config") == 1  # still only on connect
        assert ws.kinds.count("warmup") == 1
        await p.aclose()

    asyncio.run(go())


def test_dexter_pool_broken_socket_reconnects_and_succeeds():
    async def go():
        made = []
        p = _make_pointer(made)
        r1 = await p.point("Click OK", frames=_Ring(), dispatch=_dispatch_ok)
        assert r1.status == "done"
        made[0].broken = True  # pooled socket dies before the next point()
        r2 = await p.point("Click OK again", frames=_Ring(), dispatch=_dispatch_ok)
        assert r2.status == "done"
        assert len(made) == 2  # reconnected once, cleanly
        assert made[0].closed  # broken pooled socket was closed and dropped
        assert made[1].kinds.count("config") == 1  # full setup on reconnect
        assert made[1].kinds.count("session_begin") == 1
        await p.aclose()

    asyncio.run(go())
