"""Find a named control by its text on the frame, on this computer.

Many apps expose little or nothing through accessibility (Electron and web
views, games, canvas apps, remote desktops), so a spoken "click Export" had to
go to a model even when "Export" is plainly written on screen. This reads the
newest frame's text with the OS's own text recognition (Apple Vision on
macOS) and accepts a target only when it is unambiguous:

- the words the user said, minus articles and a trailing role word ("the
  Search button" -> "search"), must be a whole recognised line: a label,
  not a word inside a sentence or a heading ("Search results for Jev" is
  never "Search"), so a misread label can never send the click to a
  longer line that happens to contain the word;
- recognition slips are tolerated only where they cannot change which
  label is meant: one wrong letter in a word of five or more letters
  ("Searchl"), and single-character glyphs at either end of the line (a
  magnifier icon read as "Q");
- two matches (two "Reply" buttons) are refused rather than guessed: the
  caller falls back to the model;
- each matched word needs a recognition confidence of at least
  MIN_CONFIDENCE.

Nothing leaves the computer: the frame is already in the brain's memory, and
recognition runs in-process. A match only ever becomes a point; it is clicked
through the same safety gate and mode as anything else, and text read from
the screen is never treated as an instruction.

Needs the `ocr` extra (pyobjc-framework-Vision) on macOS. Without it,
`default_reader()` is None and callers skip this tier.
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Callable, Protocol

from .types import Frame

MIN_CONFIDENCE = 0.5
MAX_TARGET_WORDS = 6
LEADING = {"the", "a", "an", "my", "this", "that"}
ROLE_WORDS = {
    "button",
    "link",
    "tab",
    "field",
    "box",
    "menu",
    "icon",
    "checkbox",
    "option",
    "item",
    "label",
    "text",
    "entry",
}


@dataclass(frozen=True)
class Word:
    text: str
    x: int  # frame pixels, origin top-left
    y: int
    w: int
    h: int
    confidence: float = 1.0


@dataclass(frozen=True)
class Line:
    text: str
    words: tuple[Word, ...]
    confidence: float = 1.0


@dataclass(frozen=True)
class TextHit:
    x: int  # centre of the matched words, frame pixels
    y: int
    text: str  # the words as recognised on screen
    exact: bool  # the line is exactly the target, with no tolerated slips
    ms: float = 0.0


class TextReader(Protocol):
    name: str

    def read(self, jpeg: bytes, width: int, height: int) -> list[Line]: ...


def tokens(text: str) -> list[str]:
    """Lower-case words without accents or punctuation: "Save…" -> ["save"]."""
    s = unicodedata.normalize("NFKD", text.replace("’", "'").lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", s)


def target_tokens(target: str) -> list[str]:
    """What the user named, as words to look for: "the Search button" -> ["search"]."""
    toks = tokens(target)
    while toks and toks[0] in LEADING:
        toks = toks[1:]
    if len(toks) > 1 and toks[-1] in ROLE_WORDS:
        toks = toks[:-1]
    return toks


def _span_box(words: tuple[Word, ...]) -> tuple[int, int]:
    x0 = min(w.x for w in words)
    y0 = min(w.y for w in words)
    x1 = max(w.x + w.w for w in words)
    y1 = max(w.y + w.h for w in words)
    return (x0 + x1) // 2, (y0 + y1) // 2


def _one_edit(a: str, b: str) -> bool:
    """At most one substitution, insertion or deletion apart."""
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i + (len(a) == len(b)) :] == b[i + 1 :]


def _same_word(seen: str, said: str) -> bool:
    return seen == said or (min(len(seen), len(said)) >= 5 and _one_edit(seen, said))


def find_text(target: str, lines: list[Line], *, min_confidence: float = MIN_CONFIDENCE) -> TextHit | None:
    """The one label on screen that reads `target`, or None (missing, ambiguous or unsure)."""
    want = target_tokens(target)
    if not want or len(want) > MAX_TARGET_WORDS:
        return None
    hits: list[TextHit] = []
    for line in lines:
        # Recognised words, split further where OCR glued punctuation on.
        parts: list[tuple[str, Word]] = [(t, w) for w in line.words for t in tokens(w.text)]
        while parts and len(parts[0][0]) == 1 and len(parts) > len(want):
            parts = parts[1:]  # an icon read as a letter: "Q Search"
        while parts and len(parts[-1][0]) == 1 and len(parts) > len(want):
            parts = parts[:-1]
        if len(parts) != len(want) or not all(_same_word(t, w) for (t, _), w in zip(parts, want)):
            continue
        span = tuple(dict.fromkeys(w for _, w in parts))
        if min(w.confidence for w in span) < min_confidence:
            continue
        x, y = _span_box(span)
        exact = [t for t, _ in parts] == want and len(parts) == len(tokens(line.text))
        hits.append(TextHit(x, y, " ".join(w.text for w in span), exact=exact))
    # The same label recognised twice at one spot is still one place.
    spots = {(h.x // 8, h.y // 8) for h in hits}
    return hits[0] if len(spots) == 1 else None


class VisionReader:
    """Apple Vision text recognition (VNRecognizeTextRequest), word boxes in frame pixels."""

    name = "vision"

    def __init__(self, accurate: bool = True):
        import Vision  # noqa: F401  (fails here, not mid-request, when the extra is missing)

        self.accurate = accurate

    def read(self, jpeg: bytes, width: int, height: int) -> list[Line]:
        import Vision
        from Foundation import NSData, NSMakeRange

        data = NSData.dataWithBytes_length_(jpeg, len(jpeg))
        handler = Vision.VNImageRequestHandler.alloc().initWithData_options_(data, None)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(
            Vision.VNRequestTextRecognitionLevelAccurate if self.accurate else Vision.VNRequestTextRecognitionLevelFast
        )
        # UI labels are not prose: correction turns "Jev" into "Jew" or "Dev".
        req.setUsesLanguageCorrection_(False)
        ok, _err = handler.performRequests_error_([req], None)
        if not ok:
            return []

        def to_px(box) -> tuple[int, int, int, int]:
            (bx, by), (bw, bh) = box.origin, box.size
            # Normalised, origin bottom-left -> frame pixels, origin top-left.
            return (
                round(bx * width),
                round((1.0 - by - bh) * height),
                max(1, round(bw * width)),
                max(1, round(bh * height)),
            )

        out: list[Line] = []
        for obs in req.results() or []:
            cands = obs.topCandidates_(1)
            if not cands:
                continue
            cand = cands[0]
            text = str(cand.string())
            conf = float(cand.confidence())
            words: list[Word] = []
            for m in re.finditer(r"\S+", text):
                rect, _e = cand.boundingBoxForRange_error_(NSMakeRange(m.start(), m.end() - m.start()), None)
                if rect is None:
                    continue
                x, y, w, h = to_px(rect.boundingBox())
                words.append(Word(m.group(), x, y, w, h, conf))
            if words:
                out.append(Line(text, tuple(words), conf))
        return out


class FakeReader:
    """Fixed lines, for tests."""

    name = "fake"

    def __init__(self, lines: list[Line] | None = None):
        self.lines = lines or []
        self.calls = 0

    def read(self, jpeg: bytes, width: int, height: int) -> list[Line]:
        self.calls += 1
        return list(self.lines)


@dataclass
class TextFinder:
    """Reads each frame at most once and answers find() from that reading."""

    reader: TextReader
    stats: dict[str, int] = field(default_factory=lambda: {"reads": 0, "hits": 0, "misses": 0})
    _key: tuple | None = None
    _lines: list[Line] = field(default_factory=list)
    _lock: asyncio.Lock | None = None

    async def lines(self, frame: Frame) -> list[Line]:
        key = (frame.seq, frame.t, len(frame.jpeg), frame.width, frame.height)
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            if key != self._key:
                self._lines = await asyncio.to_thread(self.reader.read, frame.jpeg, frame.width, frame.height)
                self._key = key
                self.stats["reads"] += 1
            return self._lines

    async def find(self, target: str, frame: Frame) -> TextHit | None:
        if not target_tokens(target):
            return None
        t0 = time.perf_counter()
        try:
            hit = find_text(target, await self.lines(frame))
        except Exception:
            hit = None  # recognition failed: callers fall back to the model
        self.stats["hits" if hit else "misses"] += 1
        if hit is None:
            return None
        return TextHit(hit.x, hit.y, hit.text, hit.exact, (time.perf_counter() - t0) * 1000)


_default: TextFinder | None = None
_tried = False


def default_finder(factory: Callable[[], TextReader] | None = None) -> TextFinder | None:
    """The process-wide finder, or None where no text recognition is available."""
    global _default, _tried
    if factory is not None:
        return TextFinder(factory())
    if not _tried:
        _tried = True
        if sys.platform == "darwin":
            try:
                _default = TextFinder(VisionReader())
            except Exception:
                _default = None
    return _default
