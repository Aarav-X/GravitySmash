"""Windows audio capture (MicRecorder) and TTS playback (SpeechSpeaker) helpers."""

from __future__ import annotations

import ctypes
import queue
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from typing import Any

WAVE_MAPPER = 0xFFFFFFFF
WAVE_FORMAT_PCM = 1
CALLBACK_FUNCTION = 0x00030000
WIM_DATA = 0x3C0

VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_SPACE = 0x20


class _WaveFormatEx(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHdr(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


_WAVE_IN_PROC = (
    ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.UINT, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t)
    if sys.platform == "win32"
    else None
)


def _configure_winmm(winmm: Any) -> Any:
    """Attach explicit 64-bit-safe argtypes and restype to WinMM waveIn functions."""
    if getattr(winmm, "_freefall_configured", False):
        return winmm
    p_handle = ctypes.POINTER(wintypes.HANDLE)
    p_wfx = ctypes.POINTER(_WaveFormatEx)
    p_hdr = ctypes.POINTER(_WaveHdr)

    winmm.waveInOpen.argtypes = [p_handle, wintypes.UINT, p_wfx, ctypes.c_size_t, ctypes.c_size_t, wintypes.DWORD]
    winmm.waveInOpen.restype = wintypes.UINT

    for fn in (winmm.waveInPrepareHeader, winmm.waveInAddBuffer, winmm.waveInUnprepareHeader):
        fn.argtypes = [wintypes.HANDLE, p_hdr, wintypes.UINT]
        fn.restype = wintypes.UINT

    for fn in (winmm.waveInStart, winmm.waveInReset, winmm.waveInClose):
        fn.argtypes = [wintypes.HANDLE]
        fn.restype = wintypes.UINT

    winmm._freefall_configured = True
    return winmm


_VK_NAMES = {
    "ctrl": VK_CONTROL,
    "control": VK_CONTROL,
    "alt": VK_MENU,
    "shift": 0x10,
    "win": 0x5B,
    "space": VK_SPACE,
    "tab": 0x09,
    "enter": 0x0D,
    "esc": 0x1B,
}


def parse_hotkey(spec: str) -> tuple[int, ...] | None:
    """"ctrl+alt+space" -> virtual-key codes, or None when the chord is not usable
    (empty, unknown key, or no modifier: a bare letter would fire while typing)."""
    codes: list[int] = []
    for part in (p.strip().lower() for p in spec.split("+")):
        if part in _VK_NAMES:
            codes.append(_VK_NAMES[part])
        elif len(part) == 1 and part.isalnum():
            codes.append(ord(part.upper()))
        elif part.startswith("f") and part[1:].isdigit() and 1 <= int(part[1:]) <= 12:
            codes.append(0x70 + int(part[1:]) - 1)
        else:
            return None
    if len(codes) < 2 or not any(c in (VK_CONTROL, VK_MENU, 0x10, 0x5B) for c in codes):
        return None
    return tuple(codes)


def hotkey_down(spec: str = "ctrl+alt+space") -> bool:
    """True while the chord is held on Windows (default: push to talk)."""
    if sys.platform != "win32":
        return False
    codes = parse_hotkey(spec) or parse_hotkey("ctrl+alt+space")
    u32 = ctypes.windll.user32
    return all((u32.GetAsyncKeyState(vk) & 0x8000) != 0 for vk in codes)


class MicRecorder:
    """Records 24 kHz mono PCM16 audio via sounddevice (if installed) or WinMM."""

    def __init__(self, rate: int = 24000, channels: int = 1, chunk_ms: int = 100):
        self.rate = rate
        self.channels = channels
        self.chunk_samples = max(240, int(rate * chunk_ms / 1000))
        self._q: queue.Queue[bytes] = queue.Queue(maxsize=64)
        self._lock = threading.Lock()
        self._stopping = False
        self._sd_stream: Any = None
        self._winmm: Any = None
        self._hwi: wintypes.HANDLE | None = None
        self._bufs: list[tuple[_WaveHdr, ctypes.Array]] = []
        self._cb_ref: Any = None
        self.backend = "none"

    def start(self) -> bool:
        self.stop()
        with self._lock:
            self._stopping = False
        while not self._q.empty():
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        if self._try_sounddevice():
            self.backend = "sounddevice"
            return True
        if sys.platform == "win32" and self._start_winmm():
            self.backend = "winmm"
            return True
        self.backend = "none"
        return False

    def _push(self, pcm: bytes) -> None:
        if not pcm:
            return
        try:
            self._q.put_nowait(pcm)
        except queue.Full:
            try:
                self._q.get_nowait()
                self._q.put_nowait(pcm)
            except queue.Empty:
                pass

    def _try_sounddevice(self) -> bool:
        try:
            import sounddevice as sd  # type: ignore
        except Exception:
            return False
        try:
            def callback(indata, _frames, _time_info, _status):
                self._push(bytes(indata))

            stream = sd.RawInputStream(
                samplerate=self.rate,
                channels=self.channels,
                dtype="int16",
                blocksize=self.chunk_samples,
                callback=callback,
            )
            stream.start()
            self._sd_stream = stream
            return True
        except Exception:
            self._sd_stream = None
            return False

    def _start_winmm(self) -> bool:
        if _WAVE_IN_PROC is None:
            return False
        winmm = _configure_winmm(ctypes.windll.winmm)
        wfx = _WaveFormatEx(
            wFormatTag=WAVE_FORMAT_PCM,
            nChannels=self.channels,
            nSamplesPerSec=self.rate,
            nAvgBytesPerSec=self.rate * self.channels * 2,
            nBlockAlign=self.channels * 2,
            wBitsPerSample=16,
            cbSize=0,
        )
        hwi = wintypes.HANDLE()
        by_ptr: dict[int, tuple[_WaveHdr, ctypes.Array]] = {}

        def on_wave(_handle, msg, _inst, param1, _param2):
            if msg != WIM_DATA:
                return
            entry = by_ptr.get(int(param1))
            if entry is None:
                return
            hdr, _raw = entry
            with self._lock:
                if self._stopping or self._hwi is None or not self._hwi.value:
                    return
                n = int(hdr.dwBytesRecorded)
                if n > 0 and hdr.lpData:
                    self._push(ctypes.string_at(hdr.lpData, n))
                hdr.dwBytesRecorded = 0
                if not self._stopping and self._hwi is not None and self._hwi.value:
                    winmm.waveInAddBuffer(self._hwi, ctypes.byref(hdr), ctypes.sizeof(_WaveHdr))

        cb = _WAVE_IN_PROC(on_wave)
        cb_addr = ctypes.cast(cb, ctypes.c_void_p).value or 0
        rc = winmm.waveInOpen(ctypes.byref(hwi), WAVE_MAPPER, ctypes.byref(wfx), cb_addr, 0, CALLBACK_FUNCTION)
        if rc != 0 or not hwi.value:
            return False

        buf_bytes = self.chunk_samples * self.channels * 2
        entries: list[tuple[_WaveHdr, ctypes.Array]] = []
        try:
            for _ in range(4):
                raw = (ctypes.c_ubyte * buf_bytes)()
                hdr = _WaveHdr(
                    lpData=ctypes.cast(raw, ctypes.c_void_p).value,
                    dwBufferLength=buf_bytes,
                )
                if winmm.waveInPrepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(_WaveHdr)) != 0:
                    raise OSError("waveInPrepareHeader failed")
                if winmm.waveInAddBuffer(hwi, ctypes.byref(hdr), ctypes.sizeof(_WaveHdr)) != 0:
                    raise OSError("waveInAddBuffer failed")
                entries.append((hdr, raw))
                by_ptr[ctypes.addressof(hdr)] = (hdr, raw)
            if winmm.waveInStart(hwi) != 0:
                raise OSError("waveInStart failed")
        except Exception:
            with self._lock:
                self._stopping = True
            winmm.waveInReset(hwi)
            for hdr, _ in entries:
                winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(_WaveHdr))
            winmm.waveInClose(hwi)
            return False

        with self._lock:
            self._winmm = winmm
            self._hwi = hwi
            self._bufs = entries
            self._cb_ref = cb
        return True

    def drain(self) -> list[bytes]:
        chunks: list[bytes] = []
        while True:
            try:
                chunks.append(self._q.get_nowait())
            except queue.Empty:
                break
        return chunks

    def stop(self) -> None:
        if self._sd_stream is not None:
            try:
                self._sd_stream.stop()
                self._sd_stream.close()
            except Exception:
                pass
            self._sd_stream = None

        with self._lock:
            self._stopping = True
            winmm = self._winmm
            hwi = self._hwi
            bufs = list(self._bufs)

        if winmm is not None and hwi is not None and hwi.value:
            try:
                winmm.waveInReset(hwi)
            except Exception:
                pass
            for hdr, _ in bufs:
                try:
                    winmm.waveInUnprepareHeader(hwi, ctypes.byref(hdr), ctypes.sizeof(_WaveHdr))
                except Exception:
                    pass
            try:
                winmm.waveInClose(hwi)
            except Exception:
                pass

        with self._lock:
            self._winmm = None
            self._hwi = None
            self._bufs = []
            self._cb_ref = None
        self.backend = "none"


class SpeechSpeaker:
    """Non-blocking Windows TTS helper for `say` utterances."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._last_text = ""
        self._last_ts = 0.0

    def speak(self, text: str) -> None:
        cleaned = " ".join((text or "").split())
        if not cleaned or sys.platform != "win32":
            return
        now = time.monotonic()
        if cleaned == self._last_text and now - self._last_ts < 2.0:
            return
        self._last_text = cleaned
        self._last_ts = now
        self.stop()
        safe = cleaned.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.Speak('{safe}')"
        )
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-Command", ps],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            with self._lock:
                self._proc = proc
        except Exception:
            pass

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
