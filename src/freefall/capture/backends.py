"""Screen grab backend for local runs: mss, which returns a PIL image already
at the target size (scaled on the CPU)."""

from __future__ import annotations


from PIL import Image

from ..types import DisplayGeometry
from .gate import downscale


class CaptureError(RuntimeError):
    pass


class MSSBackend:
    name = "mss"

    def __init__(self) -> None:
        import mss

        # mss objects are thread-affine on Windows (capture runs on the
        # Capturer thread), so create one per grab instead of sharing it.
        self._mss = mss.MSS

    def grab(self, display: DisplayGeometry, max_edge: int) -> Image.Image:
        region = {
            "left": int(display.x),
            "top": int(display.y),
            "width": int(display.width_pt),
            "height": int(display.height_pt),
        }
        with self._mss() as sct:
            shot = sct.grab(region)
        # ScreenShot.bgra copies the whole buffer. Pillow can read raw directly
        # and still give us an independent RGB image.
        pixels = getattr(shot, "raw", None)
        if pixels is None:
            pixels = shot.bgra
        img = Image.frombytes("RGB", shot.size, pixels, "raw", "BGRX")
        return downscale(img, max_edge)


def make_backend(prefer: str = "auto"):
    if prefer not in ("auto", "mss"):
        raise CaptureError(f"unknown capture backend {prefer}")
    try:
        return MSSBackend()
    except Exception as exc:
        raise CaptureError(f"mss: {exc}") from exc
