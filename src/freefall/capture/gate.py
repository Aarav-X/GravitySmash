"""Pure-Pillow image helpers: downscale, JPEG encode and change gating."""
from __future__ import annotations

import io

from PIL import Image, ImageChops, ImageStat

THUMB = (96, 60)


def fit_size(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """Size with the long edge capped at max_edge, aspect kept, never upscaled."""
    long_edge = max(width, height)
    if long_edge <= max_edge:
        return width, height
    s = max_edge / long_edge
    return max(1, round(width * s)), max(1, round(height * s))


def downscale(img: Image.Image, max_edge: int) -> Image.Image:
    size = fit_size(img.width, img.height, max_edge)
    if size == img.size:
        return img
    return img.resize(size, Image.Resampling.BILINEAR)


def encode_jpeg(img: Image.Image, quality: int = 70) -> bytes:
    if img.mode != "RGB":
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality, optimize=False)
    return buf.getvalue()


def thumbnail(img: Image.Image) -> Image.Image:
    return img.convert("L").resize(THUMB, Image.Resampling.BILINEAR)


def diff_score(a: Image.Image | None, b: Image.Image) -> float:
    """Mean absolute difference of two gray thumbnails, 0..255. None -> 255."""
    if a is None:
        return 255.0
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


# A cell (one thumbnail pixel) counts as changed above this abs diff, and
# the frame counts as changed when more than this fraction of cells do.
CELL_DIFF = 8
CHANGED_FRACTION = 0.004


class ChangeGate:
    """Keep a frame when it differs enough from the last kept frame, or when
    `heartbeat_s` has passed so the model never works from a stale view.

    "Differs enough" is mean-abs-diff >= `threshold` OR more than
    `changed_fraction` of thumbnail cells differing by more than
    `cell_diff`; the fraction arm catches small localized changes (a few
    typed characters) whose mean is diluted across the whole frame.
    """

    def __init__(
        self,
        threshold: float = 1.5,
        heartbeat_s: float = 2.0,
        cell_diff: int = CELL_DIFF,
        changed_fraction: float = CHANGED_FRACTION,
    ):
        self.threshold = threshold
        self.heartbeat_s = heartbeat_s
        self.cell_diff = cell_diff
        self.changed_fraction = changed_fraction
        self.last_thumb: Image.Image | None = None
        self.last_kept_t: float | None = None
        self.last_changed_fraction: float = 0.0

    def check(self, img: Image.Image, t: float) -> tuple[bool, bool, float]:
        """Return (keep, changed, score)."""
        th = thumbnail(img)
        if self.last_thumb is None:
            score = diff_score(None, th)
            fraction = 1.0
            changed = True
        else:
            diff = ImageChops.difference(self.last_thumb, th)
            score = float(ImageStat.Stat(diff).mean[0])
            hist = diff.histogram()
            total = sum(hist) or 1
            fraction = sum(hist[self.cell_diff + 1 :]) / total
            changed = score >= self.threshold or fraction > self.changed_fraction
        self.last_changed_fraction = fraction
        heartbeat = self.last_kept_t is None or (t - self.last_kept_t) >= self.heartbeat_s
        keep = changed or heartbeat
        if keep:
            self.last_thumb = th
            self.last_kept_t = t
        return keep, changed, score
