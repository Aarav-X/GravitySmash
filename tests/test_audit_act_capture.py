# Wave-2 audit regressions: press-vs-held, executor release/off-loop,
# interrupt dispatch+throttle, capturer restart, MSS close, gate small
# changes, VAD strided RMS, bounded mic queue, AX messaging timeout.
import asyncio
import sys
import threading
import time
from types import SimpleNamespace
from unittest import mock

from PIL import Image

from freefall.act.ax import AX_TIMEOUT_S, AXElement, element_chain, press
from freefall.act.events import HeldState, plan_events
from freefall.act.executor import Executor
from freefall.act.interrupt import UserInputMonitor
from freefall.act.mapping import Mapping
from freefall.act.quartz import DryRunBackend
from freefall.audio.sources import mic_chunks
from freefall.audio.vad import EnergyVAD, rms_dbfs
from freefall.capture.backends import MSSBackend, SCKBackend
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate
from freefall.clock import SessionClock
from freefall.commands import parse_line
from freefall.safety.killswitch import KillSwitch
from freefall.types import DisplayGeometry

M = Mapping(1280, 800, 0, 0, 1440, 900)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------- press / held

def test_press_respects_held_modifier():
    held = HeldState()
    plan_events(parse_line("hold shift"), M, held)
    evs = plan_events(parse_line("press shift+tab"), M, held)
    assert [(e.kind, e.key) for e in evs] == [("key_down", "tab"), ("key_up", "tab")]
    assert not any(e.kind == "key_up" and e.key == "shift" for e in evs)
    assert held.keys == ["shift"]  # still held afterwards, flags carried
    tab_down = evs[0]
    assert tab_down.flags  # shift flag present on the tab events


def test_press_with_explicit_snapshot():
    evs = plan_events(parse_line("press shift+tab"), M, HeldState(), held_snapshot=["shift"])
    assert [(e.kind, e.key) for e in evs] == [("key_down", "tab"), ("key_up", "tab")]
    # snapshot passed as the (legacy-position) held arg also works
    evs = plan_events(parse_line("press shift+tab"), M, ["shift"])
    assert [(e.kind, e.key) for e in evs] == [("key_down", "tab"), ("key_up", "tab")]


def test_plain_press_unchanged():
    evs = plan_events(parse_line("press shift+tab"), M, HeldState())
    assert [(e.kind, e.key) for e in evs] == [
        ("key_down", "shift"), ("key_down", "tab"), ("key_up", "tab"), ("key_up", "shift"),
    ]


def test_executor_press_after_hold_keeps_modifier():
    async def go():
        backend = DryRunBackend()
        ex = Executor(backend, SessionClock(), live=True)
        await ex.execute(parse_line("hold shift"), None)
        await ex.execute(parse_line("press shift+tab"), None)
        assert ex.held.keys == ["shift"]
        assert not any(e.kind == "key_up" and e.key == "shift" for e in backend.posted)
        assert ("key_down", "tab") in [(e.kind, e.key) for e in backend.posted]
    run(go())


# ------------------------------------------------- executor release / off-loop

def test_backend_raising_mid_press_leaves_nothing_held():
    import pytest

    class Failing(DryRunBackend):
        def post(self, event):
            if event.key == "a":
                raise RuntimeError("unavailable")
            super().post(event)

    backend = Failing()
    ex = Executor(backend, SessionClock(), live=True)
    with pytest.raises(RuntimeError):
        run(ex.execute(parse_line("press cmd+a"), None))
    assert [(e.kind, e.key) for e in backend.posted] == [("key_down", "cmd"), ("key_up", "cmd")]
    assert ex.held.keys == []


def test_failed_press_releases_transient_not_preheld():
    import pytest

    class Failing(DryRunBackend):
        fail = False

        def post(self, event):
            if self.fail and event.key == "a":
                raise RuntimeError("unavailable")
            super().post(event)

    async def go():
        backend = Failing()
        ex = Executor(backend, SessionClock(), live=True)
        await ex.execute(parse_line("hold shift"), None)
        backend.fail = True
        with pytest.raises(RuntimeError):
            await ex.execute(parse_line("press cmd+a"), None)
        # cmd (transient, this command) released; shift (held by plan) kept
        assert ex.held.keys == ["shift"]
        assert ("key_up", "cmd") in [(e.kind, e.key) for e in backend.posted]
        assert ("key_up", "shift") not in [(e.kind, e.key) for e in backend.posted]
    run(go())


def test_backend_posts_off_event_loop_thread():
    posted, threads = [], []

    class Recording:  # no `simple` attr -> executor must use to_thread
        def post(self, event):
            threads.append(threading.get_ident())
            posted.append(event)

    main_thread = threading.get_ident()
    ex = Executor(Recording(), SessionClock(), live=True)
    run(ex.execute(parse_line("press a"), None))
    assert [(e.kind, e.key) for e in posted] == [("key_down", "a"), ("key_up", "a")]
    assert threads and all(t != main_thread for t in threads)


# ------------------------------------------------------------ interrupt

class FakeLoop:
    def __init__(self):
        self.queue = []

    def call_soon_threadsafe(self, cb, *args):
        self.queue.append((cb, args))

    def flush(self):
        while self.queue:
            cb, args = self.queue.pop(0)
            cb(*args)


def test_interrupt_dispatches_via_bound_loop():
    seen = []
    mon = UserInputMonitor(KillSwitch(), on_user_input=seen.append)
    loop = FakeLoop()
    mon.set_event_loop(loop)
    mon.handle("mouse_down", None, tagged=False, now=10.0)
    assert seen == []  # not invoked on the tap thread
    loop.flush()
    assert seen == ["mouse_down"]


def test_interrupt_unbound_calls_directly():
    seen = []
    mon = UserInputMonitor(KillSwitch(), on_user_input=seen.append)
    mon.handle("key_down", 5, tagged=False, now=10.0)
    assert seen == ["key_down"]


def test_interrupt_throttles_callbacks_but_updates_timestamp():
    seen = []
    mon = UserInputMonitor(KillSwitch(), on_user_input=seen.append)
    for i, t in enumerate([0.0, 0.1, 0.2, 0.3, 0.4, 0.6]):
        mon.handle("mouse_move", None, tagged=False, now=t)
        assert mon.last_user_input == t
    assert mon.user_events == 6
    assert seen == ["mouse_move", "mouse_move", "mouse_move"]  # t=0, 0.3, 0.6


def test_interrupt_tagged_still_ignored_under_throttle():
    seen = []
    mon = UserInputMonitor(KillSwitch(), on_user_input=seen.append)
    mon.handle("mouse_move", None, tagged=True, now=0.0)
    mon.handle("mouse_move", None, tagged=False, now=0.05)
    assert seen == ["mouse_move"] and mon.user_events == 1


# ------------------------------------------------------------ capturer

class FakeCaptureBackend:
    name = "fake"

    def __init__(self):
        self.closed = 0

    def grab(self, display, max_edge):
        return Image.new("RGB", (32, 24), "black")

    def close(self):
        self.closed += 1


def _wait_grabs(cap, at_least, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cap.stats["grabs"] >= at_least:
            return True
        time.sleep(0.01)
    return False


def test_capturer_restart_after_stop():
    backend = FakeCaptureBackend()
    cap = Capturer(backend, DisplayGeometry(1, 0, 0, 100, 100), SessionClock(), fps=50.0)
    cap.start()
    try:
        assert _wait_grabs(cap, 2)
        first_thread = cap._thread
        cap.stop()
        assert backend.closed == 1  # stop() calls backend.close()
        n = cap.stats["grabs"]
        cap.start()  # must actually recapture, not exit on the stale stop event
        assert cap._thread is not None and cap._thread is not first_thread
        assert _wait_grabs(cap, n + 2)
    finally:
        cap.stop()


def test_capturer_double_start_is_noop():
    cap = Capturer(FakeCaptureBackend(), DisplayGeometry(1, 0, 0, 100, 100), SessionClock(), fps=50.0)
    cap.start()
    try:
        t = cap._thread
        cap.start()
        assert cap._thread is t
    finally:
        cap.stop()


def test_mss_close_releases_handle_idempotently():
    backend = MSSBackend.__new__(MSSBackend)
    fake = SimpleNamespace(closed=0)
    fake.close = lambda: setattr(fake, "closed", fake.closed + 1)
    backend._mss = fake
    backend.close()
    assert fake.closed == 1 and backend._mss is None
    backend.close()
    assert fake.closed == 1


def test_sck_close_clears_cached_filter():
    backend = SCKBackend.__new__(SCKBackend)
    backend._filter = object()
    backend._filter_display = 3
    backend._filter_at = 123.0
    backend.close()
    assert backend._filter is None and backend._filter_display is None


# ------------------------------------------------------------ gate

def _img_with_patch(value, x=0, y=0, w=8, h=8):
    img = Image.new("L", (96, 60), 0)
    for yy in range(y, y + h):
        for xx in range(x, x + w):
            img.putpixel((xx, yy), value)
    return img.convert("RGB")


def test_gate_small_localized_change_detected_immediately():
    g = ChangeGate(threshold=1.5, heartbeat_s=100.0)
    black = Image.new("RGB", (96, 60), "black")
    assert g.check(black, 0.0)[:2] == (True, True)
    keep, changed, score = g.check(_img_with_patch(32), 0.1)
    assert score < 1.5  # mean alone would miss it (diluted over 5760 cells)
    assert keep and changed  # fraction-of-cells arm catches it


def test_gate_identical_frames_not_changed():
    g = ChangeGate(threshold=1.5, heartbeat_s=100.0)
    black = Image.new("RGB", (96, 60), "black")
    g.check(black, 0.0)
    assert g.check(black, 0.1) == (False, False, 0.0)


def test_gate_heartbeat_still_forces_keep():
    g = ChangeGate(threshold=1.5, heartbeat_s=1.0)
    black = Image.new("RGB", (96, 60), "black")
    assert g.check(black, 0.0)[:2] == (True, True)
    assert g.check(black, 0.5)[:2] == (False, False)
    assert g.check(black, 1.0)[:2] == (True, False)  # heartbeat, unchanged


# ------------------------------------------------------------ VAD

def test_vad_rms_dbfs_values():
    import math

    assert rms_dbfs(b"") == -120.0
    assert rms_dbfs(b"\x00\x00" * 480) == -120.0
    loud = (10000).to_bytes(2, "little", signed=True) * 480
    expected = 20 * math.log10(10000 / 32768.0)
    assert abs(rms_dbfs(loud) - expected) < 0.5
    # trailing odd byte ignored, no crash
    assert abs(rms_dbfs(loud + b"\xff") - expected) < 0.5


def test_vad_strided_rms_still_detects_speech():
    vad = EnergyVAD(rate=16000)
    chunk = (12000).to_bytes(2, "little", signed=True) * 480
    kinds = []
    for _ in range(10):
        kinds += [e.kind for e in vad.feed(chunk) if e.kind != "speech"]
    assert kinds == ["start"]


# ------------------------------------------------------------ mic queue

def test_mic_chunks_bounded_drop_oldest_and_closed_loop_guard():
    captured = {}

    class FakeStream:
        def __init__(self, **kw):
            captured["cb"] = kw["callback"]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    fake_sd = SimpleNamespace(RawInputStream=FakeStream)

    def payload(i):
        return i.to_bytes(2, "little")

    async def go():
        with mock.patch.dict(sys.modules, {"sounddevice": fake_sd}):
            agen = mic_chunks()
            task = asyncio.create_task(agen.__anext__())
            await asyncio.sleep(0)  # generator enters stream, blocks on get
            cb = captured["cb"]
            cb(payload(0), 0, 0, 0)
            first = (await task)[0]
            assert first == payload(0)
            for i in range(1, 151):  # consumer stalled at the yield
                cb(payload(i), 0, 0, 0)
            await asyncio.sleep(0.1)  # let the scheduled puts run
            nxt = (await agen.__anext__())[0]
            # maxsize=100, oldest dropped first: survivors are 51..150
            assert nxt == payload(51)
            await agen.aclose()

    run(go())
    # loop is closed now: the mic callback must swallow, not raise
    captured["cb"](payload(999), 0, 0, 0)


# ------------------------------------------------------------ AX timeout

def test_ax_sets_messaging_timeout():
    timeouts = []
    fake_as = SimpleNamespace(
        AXUIElementCreateSystemWide=lambda: "system",
        AXUIElementCopyElementAtPosition=lambda *a: (0, "elem"),
        AXUIElementCopyAttributeValue=lambda *a: (1, None),
        AXUIElementSetMessagingTimeout=lambda el, s: timeouts.append((el, s)),
        AXUIElementPerformAction=lambda ref, act: 0,
    )
    with mock.patch.dict(sys.modules, {"ApplicationServices": fake_as}):
        chain = element_chain(10, 10)
        assert chain and chain[0].ref == "elem"
        assert ("system", AX_TIMEOUT_S) in timeouts
        assert ("elem", AX_TIMEOUT_S) in timeouts
        assert press(AXElement(ref="elem")) is True
        assert ("elem", AX_TIMEOUT_S) in timeouts
