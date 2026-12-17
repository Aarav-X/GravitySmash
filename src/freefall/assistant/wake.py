"""Local keyword spotter and finite, voice-activated command window."""

import asyncio
import math
from collections import deque
import re
import sys
import time

from . import ROOT, current
from .services import SPEECH_URL
from ..audio.vad import EnergyVAD
from ..audio.utterance import is_stop

WINDOW = 15
COMMAND = re.compile(
    r"(?:(?:can|could|would) you )?(?:please )?(?:open|launch|switch to|bring up|pull up|go|show|click|press|type|scroll|find|search|close|play|pause|toggle|turn|volume|mute|reload|refresh|undo|redo|new tab|next tab|previous tab|when I say|help|explain|work out|look at|select|copy|paste|zoom|move|research|repeat|again)\b",
    re.I,
)


def interpret(router, text, first):
    """A wake hit alone never authorizes a planner task."""
    clean = router.strip(text)
    key = clean.casefold().strip(" .!?,")
    if key in ("that's enough", "that’s enough", "that is enough", "go to sleep", "stop listening"):
        return "sleep"
    if is_stop(clean):
        return "stop"
    if not key and clean != text:
        return "awake"
    if first and clean == text:
        return "ignore"
    if key in router.phrases or COMMAND.match(clean) or (clean != text and key):
        return "command"
    return "ignore"


class Detector:
    def __init__(self, phrase="Yo Chat"):
        path = str(ROOT / "modules/wake")
        if path not in sys.path:
            sys.path.append(path)
        import numpy
        import sherpa_onnx

        self.np = numpy
        self.keyword = "HEY_CHAT" if phrase == "Hey Chat" else "YO_CHAT"
        d = ROOT / "models/wake"
        self.model = sherpa_onnx.KeywordSpotter(
            tokens=str(d / "tokens.txt"),
            keywords_file=str(
                ROOT / "config/wake.txt"
                if phrase == "Yo Chat"
                else ROOT.parent / "scripts/assistant-defaults/hey-chat.txt"
            ),
            keywords_score=2.0,
            keywords_threshold=0.2,
            num_threads=1,
            **{part: str(next(d.glob(part + "*.int8.onnx"))) for part in ("encoder", "decoder", "joiner")},
        )

    def reset(self):
        self.stream = self.model.create_stream()
        # Supply leading context even if speech begins in the very first chunk.
        self.hit(bytes(24000))

    def hit(self, pcm):
        k, s = self.model, self.stream
        s.accept_waveform(24000, self.np.frombuffer(pcm, dtype="<i2").astype(self.np.float32) / 32768)
        while k.is_ready(s):
            k.decode_stream(s)
            if k.get_result(s) == self.keyword:
                return True
        return False


class Window:
    def __init__(self, detector, seconds=WINDOW):
        self.seconds = seconds
        self.detector = detector
        self.pre = deque(maxlen=50)  # 2 seconds at 40 ms per chunk
        self.reset()

    def reset(self):
        self.detector.reset()
        self.pre.clear()
        self.until = 0
        self.first = False
        self.speaking = False
        self.vad = EnergyVAD(rate=24000)

    def extend(self, now):
        self.until = now + self.seconds

    def feed(self, pcm, now):
        if self.until and now >= self.until and not self.speaking:
            self.reset()
        if not self.until:
            self.pre.append(pcm)
            if not self.detector.hit(pcm):
                return None
            self.first = True
            self.extend(now)
            chunks = list(self.pre)
            self.pre.clear()
        else:
            chunks = [pcm]
        for chunk in chunks:
            for event in self.vad.feed(chunk, emit_speech=False):
                self.speaking = event.kind == "start"
                if event.kind == "end":
                    first = self.first
                    if len(event.pcm) >= 20 * 48000:
                        self.reset()
                        return None
                    return event.pcm, first
        return None


class HandsFree:
    def __init__(self, session):
        self.s = session
        self.window = None
        self.timer = None
        self.token = None
        self.processing = None

    def allowed(self):
        s = self.s
        return (
            s.owner
            and s.health
            and s.health.ready("speech")
            and s.live is None
            and s.cfg.stt == "whisper-local"
            and s.cfg.base_url_unchecked("whisper-local") == SPEECH_URL
            and not s.guard_tripped()
            and s.frames_held is None
        )

    async def enable(self, token, seconds="15", phrase="Yo Chat"):
        if seconds not in ("5", "15", "30") or phrase not in ("Yo Chat", "Hey Chat"):
            raise ValueError("Invalid wake settings")
        if self.token or not isinstance(token, str) or not 1 <= len(token) <= 64:
            raise ValueError
        if not self.allowed() or not current(self.s.cfg, self.s.platform):
            await self.s.emit("assistant.state", token=token, state="off", error="Mac speech unavailable")
            return
        self.token = token
        try:
            detector = await asyncio.to_thread(Detector, phrase)
            if self.token != token:
                return
            self.window = Window(detector, int(seconds))
            self.s.drop_audio()
            await self.report()
        except Exception:
            await self.disable("Check local wake model")

    async def disable(self, error=""):
        if not self.token:
            return
        token, self.token = self.token, None
        self.window = None
        if self.timer:
            self.timer.cancel()
        if self.processing and self.processing is not asyncio.current_task() and not self.processing.done():
            self.processing.cancel()
        await self.s.emit("assistant.state", token=token, state="off", error=error)

    async def report(self):
        if not self.window:
            return
        if self.timer:
            self.timer.cancel()
        remaining = self.window.until - time.monotonic()
        if self.window.until and remaining <= 0 and not self.window.speaking:
            self.window.reset()
        if self.window.until:
            self.timer = asyncio.get_running_loop().call_later(
                max(0.25, min(1, remaining)), lambda: asyncio.create_task(self.report())
            )
        await self.s.emit(
            "assistant.state",
            token=self.token,
            state="active" if self.window.until else "waiting",
            seconds=str(max(0, math.ceil(remaining))),
            speaking="yes" if self.window.speaking else "no",
        )

    def feed(self, pcm):
        if not self.window:
            return
        if len(pcm) != 1920 or not self.allowed():
            asyncio.create_task(self.disable("Hands-free paused"))
            return
        if self.s.transcription and not self.s.transcription.done():
            return
        before = bool(self.window.until), self.window.speaking
        try:
            segment = self.window.feed(pcm, time.monotonic())
        except Exception:
            asyncio.create_task(self.disable("Wake detector unavailable"))
            return
        if before != (bool(self.window.until), self.window.speaking):
            asyncio.create_task(self.report())
        if segment:
            data, first = segment
            self.processing = self.s.transcription = asyncio.create_task(self.s.listen(data, handsfree=first))

    async def accept(self, router, text, first):
        if not self.window or not self.allowed() or not router:
            return False
        action = interpret(router, text, first)
        if action == "stop":
            await self.s.stop()
            return False
        if action == "sleep":
            self.window.reset()
            await self.report()
            return False
        if action == "ignore":
            if first:
                self.window.reset()
                await self.report()
                if not self.s.turn_busy():
                    await self.s.assistant_notice("Missed that · repeat the wake phrase and command")
            return False
        self.window.first = False
        self.window.extend(time.monotonic())
        await self.report()
        if action == "awake":
            await self.s.assistant_notice(f"Listening for {self.window.seconds} seconds")
        return action == "command"

    def completed(self, job):
        window = self.window
        if (
            window
            and window.until
            and not window.first
            and not job.cancelled()
            and not job.exception()
            and job.result()
        ):
            window.extend(time.monotonic())
            asyncio.create_task(self.report())
