"""Shared value types used across providers, deciders, capture and the brain.

Kept dependency-free so every module (and every provider adapter) can import it.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass
class Message:
    """One chat message. `content` is plain text; images travel separately."""

    role: Literal["system", "user", "assistant"]
    content: str


@dataclass
class DisplayGeometry:
    """Where a captured display sits in global screen space.

    Quartz global coordinates: origin at the top-left of the main display,
    Y grows downward, units are points (not Retina pixels). CGEvent uses this
    space directly, so no Y flip is needed for injection.
    """

    display_id: int
    x: float
    y: float
    width_pt: float
    height_pt: float
    scale: float = 2.0  # backing pixels per point (Retina = 2)
    is_main: bool = True


@dataclass
class Frame:
    """One captured, downscaled, JPEG-encoded screen frame."""

    jpeg: bytes
    width: int  # screenshot pixel space the model sees (<= 1280 long edge)
    height: int
    t: float  # session clock seconds at capture
    seq: int = 0
    display: DisplayGeometry | None = None
    changed: bool = True  # passed the change gate
    diff: float = 0.0  # change score vs previous kept frame (0..255)
    label: str = ""  # e.g. "screen 1 of 2 (cursor here)"
    meta: dict[str, Any] = field(default_factory=dict)
    # Lazily-filled b64/data_url caches, keyed on the identity of `jpeg`
    # (bytes are immutable, so an identical object means identical content).
    # Excluded from repr/eq so caching never changes a Frame's value semantics.
    _b64_cache: str | None = field(default=None, repr=False, compare=False)
    _b64_source: bytes | None = field(default=None, repr=False, compare=False)
    _data_url_cache: str | None = field(default=None, repr=False, compare=False)

    @property
    def mime(self) -> str:
        return "image/jpeg"

    def b64(self) -> str:
        if self._b64_cache is not None and self._b64_source is self.jpeg:
            return self._b64_cache
        encoded = base64.b64encode(self.jpeg).decode("ascii")
        self._b64_cache = encoded
        self._b64_source = self.jpeg
        self._data_url_cache = None
        return encoded

    def data_url(self) -> str:
        if self._data_url_cache is not None and self._b64_source is self.jpeg:
            return self._data_url_cache
        url = f"data:image/jpeg;base64,{self.b64()}"
        self._data_url_cache = url
        return url


@dataclass
class ToolSpec:
    """Optional function/tool description. The MVP drives models with the
    line-command grammar, so most adapters ignore tools."""

    name: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
