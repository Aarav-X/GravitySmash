"""Note / Record: long voice notes with screen context, written as Markdown.

Unlike push to talk there is no 120 s cap: audio is cut into ~20 s pieces,
each transcribed on its own thread and appended to a `.part` file, so a crash
or a long meeting never loses what was already said.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from ..notes import NoteSession, NoteWriter

RATE = 24000
PIECE_SECONDS = 20


def active_window_title() -> str:
    """Title of the foreground window ("" when unknown or not Windows)."""
    if sys.platform != "win32":
        return ""
    try:
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, buf, 256)
        return buf.value
    except Exception:
        return ""


class NoteRecorder:
    """Feed PCM16 mono 24 kHz chunks with `feed`; `stop` writes the note."""

    def __init__(
        self,
        writer: NoteWriter,
        transcribe: Callable[[bytes], str],
        context: Callable[[], str] = active_window_title,
        piece_seconds: int = PIECE_SECONDS,
        on_error: Callable[[str], None] = lambda _m: None,
    ):
        self.writer = writer
        self._transcribe = transcribe
        self._context = context
        self._piece = piece_seconds * RATE * 2
        self._on_error = on_error
        self._buf = bytearray()
        self._session: NoteSession | None = None
        self._t0 = 0.0
        self._threads: list[threading.Thread] = []
        self._lock = threading.Lock()

    @property
    def recording(self) -> bool:
        return self._session is not None

    def start(self, title: str = "Voice note") -> None:
        if self._session is not None:
            return
        ctx = self._context()
        self._session = self.writer.create(title, context=f"Active window: {ctx}" if ctx else None)
        self._t0 = time.monotonic()
        self._buf.clear()

    def feed(self, pcm: bytes) -> None:
        if self._session is None or not pcm:
            return
        self._buf.extend(pcm)
        if len(self._buf) >= self._piece:
            self._cut()

    def _cut(self) -> None:
        piece, self._buf = bytes(self._buf), bytearray()
        t = time.monotonic() - self._t0 - len(piece) / (RATE * 2)
        th = threading.Thread(target=self._work, args=(piece, max(0.0, t)), daemon=True)
        self._threads.append(th)
        th.start()

    def _work(self, piece: bytes, t: float) -> None:
        try:
            text = self._transcribe(piece).strip()
        except Exception as exc:
            self._on_error(f"transcription failed: {type(exc).__name__}")
            return
        if text and self._session is not None:
            with self._lock:
                self._session.add_segment(text, t)

    def stop(self, summary: str | None = None) -> Path | None:
        s = self._session
        if s is None:
            return None
        if self._buf:
            self._cut()
        for th in self._threads:
            th.join(timeout=60)
        self._threads.clear()
        self._session = None
        return s.finish(summary)


def make_transcriber(cfg_stt: str, stt_language: str = "") -> Callable[[bytes], str]:
    """A blocking `pcm -> text` using the same STT backends as push to talk.

    Keys come from the environment (the app exports its stored keys)."""
    from ..audio.stt import make_stt
    from .settings import auto_stt
    from ..config import Config

    config = Config()
    if stt_language:
        config.stt_language = stt_language
    spec = cfg_stt or auto_stt(config) or config.stt
    stt = make_stt(spec, config)

    def run(pcm: bytes) -> str:
        return asyncio.run(stt.transcribe(pcm, RATE))

    return run
