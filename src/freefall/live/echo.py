"""Conservative playback matching for the OpenAI Live microphone stream."""

from __future__ import annotations

import math
import operator
import sys
from array import array

_RATE = 24000
_STRIDE = 8  # 3 kHz after averaging. Keep the search small on the audio path.
_LAG = 0.4  # delivery to the client, output buffering and room echo


def _samples(pcm: bytes | bytearray) -> array:
    samples = array("h", pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    return samples


def _downsample(pcm: bytes | bytearray) -> list[int]:
    samples = _samples(pcm)
    return [sum(samples[i : i + _STRIDE]) for i in range(0, len(samples) - _STRIDE + 1, _STRIDE)]


def _dot(a: list[int], b: list[int]) -> int:
    if sys.version_info >= (3, 12):
        return math.sumprod(a, b)
    return sum(map(operator.mul, a, b))


class PlaybackMatch:
    """Match mic chunks against recent PCM16 playback without muting barge-in.

    Audio can arrive faster than it plays. Track the expected playout end,
    keeping a bounded reference for the queued reply plus the acoustic delay.
    Never retain the user's mic audio.
    """

    def __init__(self) -> None:
        self.reference = bytearray()
        self.end = 0.0
        self.delay: int | None = None

    def clear(self) -> None:
        self.reference.clear()
        self.end = 0.0
        self.delay = None

    def append(self, pcm: bytes, now: float) -> None:
        if not pcm or len(pcm) % 2:
            return
        if now > self.end + _LAG:
            self.clear()
        self.end = max(now, self.end) + len(pcm) / (2 * _RATE)
        self.reference.extend(pcm)
        # Keep at most 12 s (576 KB), even if delivery outruns playback.
        del self.reference[: -12 * 2 * _RATE]

    def filter(self, pcm: bytes, now: float) -> bytes:
        if now > self.end + _LAG:
            self.clear()
        # The app sends 20–40 ms. Pass short tails and unexpected packets through.
        if not self.reference or not 960 <= len(pcm) <= 1920 or len(pcm) % 2:
            return pcm
        end = len(self.reference) - round(max(0.0, self.end - now) * _RATE) * 2
        if end < len(pcm):
            return pcm
        start = max(0, end - len(pcm) - int(_LAG * _RATE) * 2)
        mic = _downsample(pcm)
        power = _dot(mic, mic)
        if not power:
            return pcm
        ref = _downsample(self.reference[start:end])
        n = len(mic)
        energy = _dot(ref[:n], ref[:n])
        # Predict where this packet would land with zero device latency.
        expected = round((now - self.end) * _RATE) + (len(self.reference) - len(pcm)) // 2
        best = 0.76**2
        offset = None
        for i in range(len(ref) - n + 1):
            if i:
                energy += ref[i + n - 1] ** 2 - ref[i - 1] ** 2
            if energy > power:
                score = _dot(mic, ref[i : i + n]) ** 2 / (power * energy)
                candidate = start // 2 + i * _STRIDE
                if self.delay is not None and abs(expected - candidate - self.delay) < _RATE // 40:
                    score *= 1.08
                if score > best:
                    best = score
                    offset = candidate
        if offset is None:
            self.delay = None
            return pcm

        # A similar pitch alone isn't enough. Check the original samples,
        # relaxing the match only for consecutive chunks at the same delay.
        delay = expected - offset
        aligned = self.delay is not None and abs(delay - self.delay) < _RATE // 40
        self.delay = delay if best >= 0.85**2 else None
        threshold = 0.92 if aligned else 0.98
        raw = _samples(pcm).tolist()
        target = _dot(raw, raw)
        first = max(0, offset - _STRIDE // 2)
        last = offset + _STRIDE // 2
        reference = _samples(self.reference[first * 2 : last * 2 + len(pcm)]).tolist()
        for i in range(len(reference) - len(raw) + 1):
            part = reference[i : i + len(raw)]
            strength = _dot(part, part)
            if strength > target and _dot(raw, part) ** 2 >= threshold**2 * strength * target:
                return bytes(len(pcm))
        return pcm
