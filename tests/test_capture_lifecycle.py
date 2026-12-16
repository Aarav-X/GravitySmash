import threading
from types import SimpleNamespace

from PIL import Image

from freefall.capture.capturer import Capturer
from freefall.clock import SessionClock
from freefall.types import DisplayGeometry


def make_capture():
    backend = SimpleNamespace(name="test", grab=lambda *_: Image.new("RGB", (8, 8)))
    return Capturer(backend, DisplayGeometry(0, 0, 0, 8, 8), SessionClock())


def test_stop_inside_frame_callback():
    cap = make_capture()
    done = threading.Event()

    def finish(frame):
        cap.stop()
        done.set()

    cap.on_frame = finish
    cap.start()
    try:
        assert done.wait(2)
        assert not cap.stats["errors"]
    finally:
        cap.stop()
