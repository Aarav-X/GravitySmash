"""Hands-free listening for planners without a realtime voice model.

    mic PCM -> local VAD -> one utterance -> speech-to-text -> wake word? -> Session.start

Spec: `deepseek:hands-free`. It takes the place of `LiveAgent` in the session
but has no model of its own: what follows the wake word becomes an ordinary
task for the planner, with the same safety gate, confirmations and modes.

Finding the wake word needs a transcript, so every utterance the microphone
picks up goes to the speech-to-text company while this is on. Utterances
without the wake word are then dropped: never shown, logged or planned.
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from difflib import SequenceMatcher

from typing import Sequence

from ..audio.stt import DeepSeekTranscription
from ..audio.vad import EnergyVAD
from ..config import split_spec
from ..providers.base import ProviderError

DEFAULT_WAKE_WORD = "Freefall"
RATE = 24_000
HANGOVER_MS = 700  # a pause inside a sentence must not end it
MAX_UTTERANCE_S = 30.0
MIN_SPEECH_S = 0.3  # shorter sounds are clicks and coughs, not words
ARMED_S = 8.0  # "Freefall." then a pause: the next utterance is the request
MAX_FAILURES = 3

# The default name as speech-to-text writes it, accents removed. A French speaker's
# "Freefall" comes back as "Frefale", "Frifal", "Frival", "Fressal" or, after
# "hey", "Effraie fal". Only at the start of an utterance, so talking about
# Freefall does not trigger it.
WAKE = re.compile(
    r"^\W*(?:(?:hey|he|eh|et|ef|ok|okay|dis|di|this|hello|salut|bonjour)\W*)?"
    r"fr(?:ee|ea|ei|ie|aie|ai|e|i)\W*(?:(?:ff?|ph)(?:a|o|au|aw)|(?:v|ss?)a)ll?e?s?\b\W*",
)
GREETINGS = {"hey", "eh", "ok", "okay", "dis"}  # allowed before a chosen name
FUZZY = 0.85  # "Marcelle" is "Marcel"; "marche" is not
MAX_WAKE_WORDS = 12
STOP = re.compile(r"^(?:stop|stoppe|arrete|annule|cancel|pause)(?: (?:tout|toi|ca|it|now|everything))?$")


def fold(text: str) -> str:
    """Lower case without accents, one character per input character."""
    return "".join((unicodedata.normalize("NFD", c)[0].lower() or c)[0] for c in text)


def after_wake_word(text: str, names: Sequence[str] = (DEFAULT_WAKE_WORD,)) -> str | None:
    """What follows the wake word ("" when nothing does), None without it.

    `names`: the wake word, then other spellings the user saved because
    speech-to-text writes it that way."""
    folded = fold(text)
    wanted = {"".join(re.findall(r"\w+", fold(n))) for n in names} - {""}
    if "freefall" in wanted and (m := WAKE.match(folded)):
        return text[m.end():].strip()
    words = list(re.finditer(r"\w+", folded))
    best, end = 0.0, 0
    for first in (0, 1) if words and words[0].group() in GREETINGS else (0,):
        heard = ""
        for w in words[first:first + 6]:  # "Jar vis": a name may come back in pieces
            heard += w.group()
            for name in wanted:
                score = 1.0 if heard == name else 0.0
                if not score and min(len(heard), len(name)) >= 5:
                    score = SequenceMatcher(None, heard, name).ratio()
                if score >= FUZZY and score > best:
                    best, end = score, w.end()
    return re.sub(r"^\W+", "", text[end:]).strip() if best else None


def check_wake_words(value) -> list[str]:
    """The names a client sent; the default when it sent none."""
    if value is None:
        return [DEFAULT_WAKE_WORD]
    if not isinstance(value, list) or len(value) > MAX_WAKE_WORDS or not all(
        isinstance(w, str) and len(w) <= 40 and w.isprintable() for w in value
    ):
        raise ValueError("invalid wake words")
    return [w for w in value if re.search(r"\w", w)] or [DEFAULT_WAKE_WORD]


def is_stop(text: str) -> bool:
    return bool(STOP.match(" ".join(re.findall(r"\w+", fold(text)))))


def is_hands_free(spec: str) -> bool:
    return split_spec(spec)[0] == "deepseek"


class HandsFree:
    max_fps = 0.0  # frames only go out with a task

    def __init__(self, session, stt, names: Sequence[str] = (DEFAULT_WAKE_WORD,), test: bool = False):
        """test: report the first utterance as it was heard, start nothing, end."""
        self.s = session
        self.stt = stt
        self.names = list(names)
        self.test = test
        self.name = "deepseek:hands-free"
        self.backend = self  # the session reads `live.backend.name`
        self.vad = EnergyVAD(rate=RATE, hangover_ms=HANGOVER_MS, max_utterance_s=MAX_UTTERANCE_S)
        self.audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=500)
        self.utterances: asyncio.Queue[bytes] = asyncio.Queue(maxsize=4)
        self.armed_until = -1e9
        self.failures = 0
        self.generation = 0  # bumped by a stop: transcripts from before it are dropped
        self.loops: list[asyncio.Task] = []

    async def start(self) -> None:
        self.loops = [asyncio.create_task(self._listen()), asyncio.create_task(self._transcribe())]

    async def close(self) -> None:
        for t in self.loops:
            t.cancel()
        await asyncio.gather(*self.loops, return_exceptions=True)

    def cancel_tools(self) -> None:
        """A stop: forget what was said before it."""
        self.generation += 1
        self.armed_until = -1e9
        while not self.utterances.empty():
            self.utterances.get_nowait()

    def feed_audio(self, pcm: bytes) -> None:
        try:
            self.audio_q.put_nowait(pcm)
        except asyncio.QueueFull:
            pass

    async def _listen(self) -> None:
        while True:
            for ev in self.vad.feed(await self.audio_q.get()):
                if ev.kind == "start":
                    await self.s.emit("live.activity", who="user", active=True)
                elif ev.kind == "end":
                    await self.s.emit("live.activity", who="user", active=False)
                    if len(ev.pcm) / 2 / RATE - HANGOVER_MS / 1000 >= MIN_SPEECH_S and not self.utterances.full():
                        self.utterances.put_nowait(ev.pcm)

    async def _transcribe(self) -> None:
        while True:
            pcm = await self.utterances.get()
            if self.s.guard_tripped():
                continue
            generation = self.generation
            try:
                text = await self.stt.transcribe(pcm, RATE)
                self.failures = 0
            except Exception as exc:
                self.s.last_error = f"hands-free: {type(exc).__name__}: {exc}"[:300]  # local only
                self.failures += 1
                if self.failures >= MAX_FAILURES:
                    # From another task: live_stop() cancels this one.
                    self.ending = asyncio.create_task(self._give_up())
                    return
                continue
            if self.test:
                if not text.strip():
                    continue
                await self.s.emit("live.transcript", role="user", text=text.strip()[:400], final=True,
                                  wake=after_wake_word(text, self.names) is not None)
                self.ending = asyncio.create_task(self._end_test())
                return
            if generation == self.generation and not self.s.guard_tripped():
                await self._heard(text)

    async def _end_test(self) -> None:
        if self.s.live is self:
            await self.s.live_stop()

    async def _give_up(self) -> None:
        if self.s.live is self:
            await self.s.live_stop(notify=False)
            await self.s.emit("live.state", on=False, provider=self.name,
                              error="Live stopped: DeepSeek cannot transcribe. Check your key, credit and network.")

    async def _heard(self, text: str) -> None:
        s = self.s
        now = s.clock.now()
        request = after_wake_word(text, self.names)
        working = s.job is not None and not s.job.done()
        if working and is_stop(text if request is None else request):
            await s.stop()
            return
        if request is None:
            if now > self.armed_until or not text.strip():
                return
            request = text.strip()
        self.armed_until = -1e9
        if not re.search(r"\w", request):
            self.armed_until = now + ARMED_S
            await s.emit("live.transcript", role="agent", text="Yes?", final=True)
            return
        if is_stop(request):
            return  # nothing is running
        await s.emit("live.transcript", role="user", text=request[-400:], final=True)
        if working:
            await s.emit("live.transcript", role="agent", text=f"Still working. Say “{self.names[0]}, stop” first.", final=True)
            return
        s.request_pointer = None  # no pointer comes with hands-free speech
        try:
            await s.start(request)
        except Exception as exc:
            s.last_error = f"hands-free: {type(exc).__name__}: {exc}"[:300]
            await s.emit("error", code="audio", message="Cannot start this task")


def create(session, config, wake_words=None, test: bool = False) -> HandsFree:
    key = config.api_key("deepseek")
    if not key:
        raise ProviderError("no DeepSeek API key (set DEEPSEEK_API_KEY)")
    return HandsFree(session, DeepSeekTranscription(key, config.base_url("deepseek")),
                     check_wake_words(wake_words), test)
