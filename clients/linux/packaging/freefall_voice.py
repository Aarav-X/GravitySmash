#!/usr/bin/env python3
from __future__ import annotations

import array
import asyncio
import os
import queue
import select
import sys
import termios
import time
import tty
import wave

RATE = 24000
BLOCK_MS = 30
BLOCK = RATE * BLOCK_MS // 1000


def center_pcm(pcm: bytes) -> bytes:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return b""
    mean = sum(samples) / len(samples)
    out = array.array("h", (int(max(-32768, min(32767, round(x - mean)))) for x in samples))
    return out.tobytes()


def record(path: str) -> int:
    import sounddevice as sd
    from freefall.audio.vad import EnergyVAD

    max_wait = float(os.environ.get("FREEFALL_RECORD_MAX_WAIT_S", "20"))
    max_utterance = float(os.environ.get("FREEFALL_RECORD_MAX_S", "20"))
    q: queue.Queue[bytes] = queue.Queue()

    def callback(indata, frames, t, status):
        q.put(bytes(indata))

    vad = EnergyVAD(
        rate=RATE,
        margin_db=12.0,
        min_db=-40.0,
        start_ms=150,
        hangover_ms=800,
        max_utterance_s=max_utterance,
    )
    settle_blocks = 12
    fd = sys.stdin.fileno()
    old_attrs = termios.tcgetattr(fd) if sys.stdin.isatty() else None
    if old_attrs is not None:
        tty.setcbreak(fd)
    print("Listening... speak now. Silence or Enter stops.", file=sys.stderr, flush=True)
    pcm = bytearray()
    started_at: float | None = None
    ended = False
    interrupted = False
    try:
        with sd.RawInputStream(
            samplerate=RATE,
            channels=1,
            dtype="int16",
            blocksize=BLOCK,
            callback=callback,
        ):
            deadline = time.monotonic() + max_wait
            while time.monotonic() < deadline and not ended:
                if sys.stdin.isatty() and select.select([fd], [], [], 0.0)[0]:
                    key = os.read(fd, 1)
                    if key in (b"\n", b"\r", b" "):
                        interrupted = True
                        break
                try:
                    raw = q.get(timeout=0.04)
                except queue.Empty:
                    continue
                if settle_blocks > 0:
                    settle_blocks -= 1
                    continue
                chunk = center_pcm(raw)
                if not chunk:
                    continue
                for ev in vad.feed(chunk):
                    if ev.kind == "start":
                        started_at = time.monotonic()
                        print("\rSpeaking...", end="", file=sys.stderr, flush=True)
                    elif ev.kind == "end":
                        pcm.extend(ev.pcm)
                        ended = True
                        break
            for ev in vad.flush():
                if ev.kind == "end":
                    pcm.extend(ev.pcm)
                    ended = True
    finally:
        if old_attrs is not None:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_attrs)
    if not pcm:
        print("\nNo speech heard.", file=sys.stderr)
        return 1
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(pcm))
    print(f"\nRecorded {len(pcm) / 2 / RATE:.1f} s.", file=sys.stderr)
    if interrupted and started_at is None:
        return 1
    return 0


def transcribe(path: str, spec: str | None = None) -> int:
    from freefall.audio.local_speech import is_local, problem
    from freefall.audio.sources import read_wav
    from freefall.audio.stt import make_stt
    from freefall.audio.utterance import clean_transcript, heard_speech
    from freefall.config import load_config

    pcm, rate = read_wav(path)
    if not heard_speech(pcm, rate):
        print("No speech heard.", file=sys.stderr)
        return 2
    cfg = load_config()
    stt_spec = spec or cfg.stt
    if is_local(stt_spec):
        why = problem(stt_spec)
        if why:
            print(why, file=sys.stderr)
            return 3
    try:
        stt = make_stt(stt_spec, cfg)
        text = clean_transcript(asyncio.run(stt.transcribe(pcm, rate)))
    except Exception as exc:
        print(f"Transcription failed: {exc}", file=sys.stderr)
        return 3
    if not text:
        print("No speech heard.", file=sys.stderr)
        return 2
    print(text)
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: freefall_voice.py record FILE | transcribe FILE [STT_SPEC]", file=sys.stderr)
        return 2
    if argv[0] == "record":
        return record(argv[1])
    if argv[0] == "transcribe":
        return transcribe(argv[1], argv[2] if len(argv) > 2 else None)
    print(f"unknown command {argv[0]}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        raise SystemExit(130) from None
