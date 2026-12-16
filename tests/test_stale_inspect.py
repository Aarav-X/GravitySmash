from io import BytesIO

from PIL import Image

from freefall.commands import parse_line
from freefall.server.dispatch import stale
from freefall.types import Frame


def _jpeg(color: tuple[int, int, int]) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (640, 360), color).save(buf, format="JPEG")
    return buf.getvalue()


def test_inspect_never_marked_stale_on_changed_frame():
    old = Frame(seq=1, t=1.0, jpeg=_jpeg((10, 10, 10)), width=640, height=360)
    latest = Frame(seq=2, t=3.5, jpeg=_jpeg((240, 240, 240)), width=640, height=360)

    assert not stale(parse_line("inspect 250 120 88 60"), old, latest, now=4.0)
    assert stale(parse_line("click 250 120"), old, latest, now=4.0)
