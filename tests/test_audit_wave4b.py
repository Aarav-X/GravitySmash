"""Wave-4b: static-screen backoff in ``Capturer._run``.

Reuses the fake-backend pattern from ``test_audit_coverage.py`` (duck-typed
``grab``/``name``, synthetic PIL images, real ``SessionClock`` so the gate's
real-time heartbeat applies). Thread tests with generous margins: waits are
minimum durations, so grab counts have a tight ceiling but can only drift
down on a loaded box, never up past the schedule.
"""
import time

from PIL import Image

from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate
from freefall.clock import SessionClock
from freefall.types import DisplayGeometry

DISPLAY = DisplayGeometry(1, 0, 0, 200, 100, 1.0)


class FakeBackend:
    """Duck-typed capture backend whose image a test can swap mid-run."""

    name = "fakebackend"

    def __init__(self, img=None):
        self.img = img if img is not None else Image.new("RGB", (200, 100), "black")
        self.calls = 0

    def grab(self, display, max_edge):
        self.calls += 1
        return self.img.copy()


class AlternatingBackend:
    """Every grab differs from the previous, so the gate keeps every frame."""

    name = "alternating"

    def __init__(self):
        self.n = 0

    def grab(self, display, max_edge):
        self.n += 1
        return Image.new("RGB", (64, 64), "white" if self.n % 2 else "black")


def _make(backend, **kw):
    kw.setdefault("gate", ChangeGate(threshold=1.5, heartbeat_s=2.0))
    kw.setdefault("max_edge", 200)
    return Capturer(backend, DISPLAY, SessionClock(), **kw)


def _poll_until(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def test_static_screen_backoff_reduces_grabs_and_stop_is_prompt():
    # fps=20 for 1.2s at a fixed period would be ~24 grabs. With backoff the
    # schedule is: kept frame, 3 drops at x1, drops 4-11 at x2, then x4 --
    # ~13 grabs. Assert well under the no-backoff count, still sampling.
    cap = _make(FakeBackend(), fps=20.0)
    stop_elapsed = None
    try:
        cap.start()
        time.sleep(1.2)
        t0 = time.monotonic()
        cap.stop()  # must wake promptly even mid-backoff wait
        stop_elapsed = time.monotonic() - t0
    finally:
        cap.stop()
    assert stop_elapsed < 1.0, cap.stats
    assert cap.stats["kept"] >= 1, cap.stats
    assert cap.stats["grabs"] >= 3, cap.stats  # still sampling, not stalled
    assert cap.stats["grabs"] <= 16, cap.stats  # no-backoff would be ~24


def test_change_detected_within_heartbeat_after_static_backoff():
    backend = FakeBackend()
    seen = []
    cap = _make(backend, fps=20.0, on_frame=seen.append)
    heartbeat = cap.gate.heartbeat_s
    try:
        cap.start()
        # Static period with backoff engaged (grabs >= 8 implies several
        # consecutive drops past the x2 threshold).
        assert _poll_until(lambda: cap.stats["grabs"] >= 8 and cap.stats["kept"] >= 1, 2.0), cap.stats
        kept_before = cap.stats["kept"]
        seq_before = cap.ring.seq

        backend.img = Image.new("RGB", (200, 100), "white")

        # Worst-case detection latency must stay within heartbeat + slack.
        assert _poll_until(
            lambda: cap.stats["kept"] > kept_before and cap.ring.seq > seq_before,
            heartbeat + 1.0,
        ), cap.stats
        newest = cap.ring.newest()
        assert newest is not None and newest.changed is True
        assert seen and seen[-1] is newest
    finally:
        cap.stop()


def test_kept_frames_do_not_accumulate_backoff():
    # Every grab is changed and kept, so the drop counter must reset on each
    # kept frame and grabs continue at the full fps (10 in 0.5s at fps=20).
    cap = _make(AlternatingBackend(), fps=20.0, max_edge=64)
    try:
        cap.start()
        time.sleep(0.5)
    finally:
        cap.stop()
    assert cap.stats["grabs"] >= 6, cap.stats
    assert cap.stats["kept"] == cap.stats["grabs"], cap.stats
