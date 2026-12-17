"""Live mode with local parts only: the user's own speech-to-text, planner and
voice, chained (README: Live mode, `live_provider = "local"`).

    mic PCM ─> EnergyVAD ─> turn ends ─> speech-to-text (whisper-local)
                  │ start                     │ real turn?
                  v                           v
             activity on         planner chat completions with tools
                                 (cfg.provider, OpenAI-compatible, streamed)
                                     │ text            │ tool calls
                                     v                 v
                             sentences ─> TTS     LiveAgent tools
                             (tts-local, loopback)

The realtime backends (Gemini Live, OpenAI Realtime) send the voice and the
screen to a hosted model. This one keeps the voice on this computer: speech
to text and the spoken replies run on loopback servers, and only the text of
a turn and the newest screen frame go to the planner the user chose.

Talking over the reply: when the
user starts to speak, `activity` on tells the client to pause the voice.
When they stop, the turn is judged. Nothing heard, the reply's own sound come
back through the microphone, or a voice much quieter than the user's (a
television, someone across the room) only resumes it (`activity` off). A
real turn interrupts: `interrupted` (the client drops what it has not played),
then `activity` off, the transcript, and the new reply. Once a reply's own
sound was taken for a turn, talking over that reply no longer pauses it.
While the voice is paused its playback clock stands still: the reply is still
"speaking" however long the user talks over it, and voice that arrives in the
pause is queued behind what was left.

The pause before a turn ends: the VAD waits 500 ms of silence (shorter cut
people off). In that wait the utterance so far is transcribed early
(audio/early.py, `stt_early`), and when no reply is being written or spoken
and no confirmation waits, the planner is asked at once on it (one request
per pause; EarlyCounts keeps how many were used and thrown away). What it
streams is held back, unread, until the turn is final and asks exactly that
(same history, same words, same frame, or a frame that came at most
OLDER_FRAME_S after it was asked: the turn then keeps the frame it was asked
with); then the turn reads it as if it had just asked. Anything else (they went on talking, an echo, a "stop", an answer
to a confirmation) closes the request, so the planner's server stops on it.

After tools that posted input, the planner's next step gets a frame captured
after that input (LiveAgent.screen_after), or is told in words that the screen
did not change or that no frame came in time.

When the speech to text, planner or voice server fails, the user is told in
plain words which part does not answer (an `error` event the client shows),
once while it stays down, again a minute later, and again after it came back.

Confirmations by voice: while the safety gate waits for the user's OK on a
line (confirm.request), the question is spoken, in words that hold no answer
("yes", "go ahead", "stop" ...), so its own sound coming back can never answer
it. The next utterance is the answer, not a turn: a clear yes approves, a
clear no declines, anything else declines (never approved on doubt). Nothing
heard, its own sound or a quieter voice is no answer. A click in the app
still answers, and whichever comes first counts.
"""

from __future__ import annotations

import array
import asyncio
import json
import math
import re
import sys
import time
from contextlib import aclosing, suppress
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Sequence

import httpx

from ..audio.early import EarlyTranscriber, early_enabled
from ..audio.stt import LocalURLError, loopback_url, make_stt, voice_stays_local
from ..audio.utterance import clean_transcript, heard_speech, is_stop
from ..audio.vad import EnergyVAD, rms_dbfs
from ..config import split_spec
from ..providers.base import ProviderError
from ..providers.openai_compatible import OLLAMA_THINK_OFF, OpenAICompatibleProvider
from ..redact import redact_provider_text
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, resample_pcm16

RATE = 24_000
TTS_VENDOR = "tts-local"
DEFAULT_VOICE = "af_heart"
# A turn this much quieter than the user's own level is someone else's.
QUIETER_DB = 10.0
# The reply's voice may still be playing this long after its last chunk.
PLAYBACK_SLACK_S = 0.3
# Speech needed before the voice pauses, so a click or a cough does not.
HOLD_AFTER_S = 0.2
# Over a reply whose own sound came back once, only speech this much louder
# than the user's level pauses it; the rest still interrupts when it ends.
ECHOED_MARGIN_DB = 3.0
CHUNK_BYTES = RATE * 2 * 60 // 1000  # 60 ms of PCM16 per audio_out event
MAX_TOOL_ROUNDS = 8
LAST_STEP = (
    "[Freefall] That was the last step for this request. Without tools, tell the user in a few words "
    "what you found or did, and what is still left to do."
)
KEEP_MESSAGES = 24
# The most a reply may write. The config's max_tokens raises it: a planner
# server may think only when a call allows enough (some allow it from 1024 tokens up).
MAX_TOKENS = 400
# An early request asked with the frame before the newest is still taken when
# it was asked at most this long ago: frames are a second apart anyway.
OLDER_FRAME_S = 0.25
# After tools that did not act, a frame that came while they ran: it is the
# screen now, not a result of them.
SCREEN_NOW = "[Freefall] The screen now."

# A part that does not answer is said again after this long, if the user is
# still talking to it.
NOTICE_REPEAT_S = 60.0
# What the user is told (an `error` event, shown as a notice): which part does
# not answer and what still works. Fixed words: no transcript, key, address
# or server reply can be in them.
NOTICES = {
    "speech": "Live cannot hear you: speech to text does not answer. Typing still works.",
    "planner": "Live cannot reply: the planner model does not answer. Try again in a moment.",
    "voice": "The voice server does not answer, so replies come as text only.",
}

SPOKEN_STYLE = (
    "\n\nAnswer the user by writing your reply: it is read aloud to them. Write plain spoken sentences: "
    "no markdown, lists, code or emoji. Ask one short question when you need something from the user. "
    "Use say only for text they must read on screen; it is read aloud too."
)

# The end of a sentence in streamed text: . ! ? or … followed by a space,
# or a line break. A long clause is cut at a comma so the voice starts sooner.
_SENTENCE = re.compile(r"(.+?(?:[.!?…]+[\"')\]]*(?=\s)|\n))", re.S)
_MARKUP = re.compile(r"[*_`#>|~]+")


def turn_level(pcm: bytes, rate: int = RATE) -> float:
    """How loud a turn was, in dBFS: the level a fifth of its 20 ms frames
    reach, so its pauses do not count."""
    s = array.array("h")
    s.frombytes(pcm[: len(pcm) // 2 * 2])
    frame = max(1, rate // 50)
    levels = []
    for i in range(0, len(s) - frame + 1, frame):
        acc = sum(x * x for x in s[i : i + frame]) / frame / (32768.0 * 32768.0)
        levels.append(10 * math.log10(acc + 1e-12))
    if not levels:
        return -120.0
    levels.sort()
    return levels[int(len(levels) * 0.8)]


class LoudnessGate:
    """The user's own level, learned from their turns: a louder turn is taken
    at once (whoever is nearest the microphone is the user), a quieter one
    moves it down slowly, and one more than QUIETER_DB below it is not
    theirs. Kept in memory for the session only."""

    def __init__(self) -> None:
        self.level: float | None = None

    def admit(self, db: float) -> bool:
        if self.level is None or db >= self.level:
            self.level = db
            return True
        if db < self.level - QUIETER_DB:
            return False
        self.level = self.level * 0.8 + db * 0.2
        return True

    def would_admit(self, db: float) -> bool:
        """What admit would answer, without learning from it (an early run:
        the turn itself is judged, once, when it ends)."""
        return self.level is None or db >= self.level - QUIETER_DB


class Outages:
    """Which part does not answer, so the user hears about it once while it
    stays down, again after NOTICE_REPEAT_S if they are still talking to it,
    and again when it fails after it had answered."""

    def __init__(self, clock: Callable[[], float]):
        self.clock = clock
        self._told: dict[str, float] = {}

    def failed(self, part: str) -> bool:
        """True when the user should be told now."""
        now = self.clock()
        told = self._told.get(part)
        if told is not None and now - told < NOTICE_REPEAT_S:
            return False
        self._told[part] = now
        return True

    def answered(self, part: str) -> None:
        self._told.pop(part, None)


class _Screened:
    """Speech to text for an early run: what heard_speech or the loudness gate
    would turn away at the end of the turn is not transcribed early either."""

    def __init__(self, stt, gate: LoudnessGate):
        self.stt, self.gate = stt, gate

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not (heard_speech(pcm, rate) and self.gate.would_admit(turn_level(pcm, rate))):
            return ""
        return await self.stt.transcribe(pcm, rate)


@dataclass
class EarlyCounts:
    """Planner requests sent in the pause before a turn ended. The planner's
    machine does other work too, so the thrown away ones are counted."""

    started: int = 0
    used: int = 0
    discarded: int = 0


_END = object()


class _EarlyPlan:
    """One planner request sent in the pause before a turn ends. What it
    streams is kept unread: nothing is shown, spoken, run or added to the
    history until the turn is final and asks exactly this. Closing it cancels
    the request, which closes its connection: the server stops on it."""

    def __init__(
        self, run: asyncio.Task, base: list[dict], content: list[dict], asked_t: float, stream: AsyncIterator[dict]
    ):
        self.run = run  # the early transcription it answers
        self.base = base  # the history it was asked on (a new list on every change)
        self.content = content
        self.asked_t = asked_t
        self.adopted = False
        self.dropped = False
        self._items: asyncio.Queue = asyncio.Queue()
        self.task = asyncio.get_running_loop().create_task(self._read(stream))

    def answers(self, history: list[dict], content: list[dict], now: float) -> list[dict] | None:
        """The user message the turn takes with this request, or None. Its
        own when it asks exactly this; the request's own when only the frame
        is newer now, and by little (OLDER_FRAME_S): the history then holds
        the frame the planner saw."""
        if self.base is not history:
            return None
        if self.content == content:
            return content

        def split(c: list[dict]) -> tuple[list[dict], list[dict]]:
            return [p for p in c if p.get("type") == "image_url"], [p for p in c if p.get("type") != "image_url"]

        (asked_image, asked_words), (image, words) = split(self.content), split(content)
        if asked_image and image and asked_words == words and now - self.asked_t <= OLDER_FRAME_S:
            return self.content
        return None

    async def _read(self, stream: AsyncIterator[dict]) -> None:
        try:
            async with aclosing(stream) as events:
                async for ev in events:
                    self._items.put_nowait(ev)
        except Exception as exc:
            self._items.put_nowait(exc)  # raised where the turn reads it, as if it had asked itself
        else:
            self._items.put_nowait(_END)

    async def events(self) -> AsyncIterator[dict]:
        while (item := await self._items.get()) is not _END:
            if isinstance(item, Exception):
                raise item
            yield item

    def close(self) -> None:
        if not self.task.done():
            self.task.cancel()


@dataclass
class _Utterance:
    """The utterance the VAD has open: its early transcription, and the
    planner request asked on it."""

    stt: EarlyTranscriber | None
    plan: _EarlyPlan | None = None


def _with_message(history: list[dict], message: dict) -> list[dict]:
    """The history with `message` appended, as a new list: the newest image
    only, cut at a user message so a tool call is never split from its
    result. The messages of `history` are not changed (an early request may
    have been asked on it)."""
    if isinstance(message.get("content"), list) and any(p.get("type") == "image_url" for p in message["content"]):
        history = [
            dict(
                m,
                content=[
                    p if p.get("type") != "image_url" else {"type": "text", "text": "[an earlier screen]"}
                    for p in m["content"]
                ],
            )
            if isinstance(m.get("content"), list)
            else m
            for m in history
        ]
    out = [*history, message]
    if len(out) > KEEP_MESSAGES:
        cut = len(out) - KEEP_MESSAGES
        while cut < len(out) and out[cut]["role"] != "user":
            cut += 1
        if cut < len(out):
            out = out[cut:]
    return out


def _words(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


# A spoken answer to a confirmation: the whole utterance is made of these
# (with "please" and the like around them), like audio/utterance.is_stop.
APPROVE = ("yes", "yeah", "yep", "sure", "go ahead", "do it", "okay", "ok", "o k", "confirm", "approve", "allow")
DENY = ("no", "nope", "don't", "dont", "do not", "cancel", "stop", "deny", "wait", "never mind")
_FILLER = {"please", "thanks", "thank", "you", "freefall", "hey", "and", "then", "now"}
_PHRASES = sorted(
    [(tuple(p.split()), True) for p in APPROVE] + [(tuple(p.split()), False) for p in DENY],
    key=lambda e: -len(e[0]),
)
# No spoken question may hold one of these: its echo could answer it.
ANSWER_WORDS = {w for p in APPROVE + DENY for w in re.findall(r"[a-z]+", p)}
DECLINED_UNCLEAR = "All right, I won't."
# A yes or no that started this soon after a confirmation was settled (a click
# came first) was meant for it: it is no new turn.
SETTLED_GRACE_S = 2.0
# Quoted text in a line (what it types, an app's name) is never read out.
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')


def _answer_words(text: str) -> list[str]:
    return re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower().replace("\u2019", "'"))


def confirm_answer(text: str) -> bool | None:
    """True for a clear yes, False for a clear no, None for anything else."""
    words = [w for w in _answer_words(text) if w not in _FILLER]
    if not words:
        return None
    kinds, i = set(), 0
    while i < len(words):
        for phrase, kind in _PHRASES:
            if tuple(words[i : i + len(phrase)]) == phrase:
                kinds.add(kind)
                i += len(phrase)
                break
        else:
            return None
    return kinds.pop() if len(kinds) == 1 else None


def confirm_question(summary: str) -> str:
    """The confirmation, spoken: what the line does, then the question, in
    words that hold no answer. A summary that holds one (a button named OK
    or Cancel) is not read out, and neither is quoted text: it can be what
    the line types (a password)."""
    # Coordinates and element numbers are never read out; a length is.
    plain = re.sub(r"#?\b\d+(?:\.\d+)?\b(?! characters?\b)", " ", _QUOTED.sub(" ", summary).replace("(", ", "))
    plain = " ".join(re.sub(r"[\"'`()\[\]{}<>#*_]", " ", plain).split()).replace(" ,", ",").strip(" ,.")[:120]
    if not plain or {w for w in re.findall(r"[a-z]+", plain.lower())} & ANSWER_WORDS:
        return "I need your permission for the step shown on screen. Should I proceed?"
    return f"I need your permission to {plain}. Should I proceed?"


def echo_of(heard: str, spoken: str) -> bool:
    """Whether what was heard is the reply's own voice come back through the
    microphone: most of its words are the reply's."""
    h = _words(heard)
    if len(h) < 3:
        return False
    said = set(_words(spoken))
    return sum(w in said for w in h) / len(h) >= 0.7


def sentences(buffer: str, final: bool = False) -> tuple[list[str], str]:
    """Split streamed text into whole sentences to speak and the rest."""
    out = []
    pos = 0
    for m in _SENTENCE.finditer(buffer):
        out.append(m.group(1))
        pos = m.end()
    rest = buffer[pos:]
    if not out and len(rest) > 160 and "," in rest[40:]:
        cut = rest.index(",", 40) + 1
        out.append(rest[:cut])
        rest = rest[cut:]
    if final and rest.strip():
        out.append(rest)
        rest = ""
    spoken = [" ".join(_MARKUP.sub("", s).split()) for s in out]
    return [s for s in spoken if re.search(r"\w", s)], rest


def openai_tools(tools: Sequence[ToolSpec]) -> list[dict]:
    return [
        {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
        for t in tools
    ]


class LocalTTS:
    """OpenAI-compatible /v1/audio/speech on a server bound to loopback
    (tts_server.py serving Kokoro, or any server that speaks it). As for
    whisper-local: the URL must be 127.0.0.1 or ::1, redirects are never
    followed, proxy settings are ignored and no key is sent, so what is
    spoken never leaves the computer."""

    def __init__(self, base_url: str, voice: str = DEFAULT_VOICE, transport: httpx.AsyncBaseTransport | None = None):
        try:
            self.base_url = loopback_url(base_url)
        except LocalURLError as exc:
            raise ValueError(f"local text to speech must listen on 127.0.0.1: {exc}") from None
        self.voice = voice or DEFAULT_VOICE
        self._client = httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(30.0, connect=2.0),
            transport=transport,
        )

    async def speak(self, text: str) -> AsyncIterator[bytes]:
        """PCM16 24 kHz mono, in CHUNK_BYTES pieces, as the server makes it."""
        body = {"model": "kokoro", "input": text, "voice": self.voice, "response_format": "pcm", "speed": 1.0}
        try:
            async with self._client.stream("POST", f"{self.base_url}/audio/speech", json=body) as resp:
                if resp.is_redirect or 300 <= resp.status_code < 400:
                    raise ProviderError(f"local text to speech redirected (HTTP {resp.status_code}); not followed")
                if resp.status_code >= 400:
                    raise ProviderError(f"local text to speech error (HTTP {resp.status_code})")
                pending = b""
                async for data in resp.aiter_bytes():
                    pending += data
                    while len(pending) >= CHUNK_BYTES:
                        yield pending[:CHUNK_BYTES]
                        pending = pending[CHUNK_BYTES:]
                if len(pending) >= 2:
                    yield pending[: len(pending) // 2 * 2]
        except httpx.TransportError as exc:
            where = httpx.URL(self.base_url).netloc.decode("ascii")
            raise ProviderError(f"no local text to speech server answers at {where} ({type(exc).__name__})") from None

    async def aclose(self) -> None:
        await self._client.aclose()


class LocalLiveBackend:
    max_fps = 1.0
    audio_rate = RATE
    prefers_crops = False

    def __init__(
        self,
        planner: OpenAICompatibleProvider,
        stt,
        tts: LocalTTS,
        *,
        silence_ms: int = 300,
        planner_transport: httpx.AsyncBaseTransport | None = None,
        early: bool = False,
        max_tokens: int = MAX_TOKENS,
    ):
        self.planner = planner
        self.model = planner.model
        self.name = f"local:{planner.name}"
        self.stt = stt
        self.tts = tts
        # Spoken replies only when the client plays them (live.start speak:
        # true, set by the session); otherwise text only, and no TTS calls.
        self.voice_out = True
        # Below 500 ms the VAD cuts off words said after a short pause.
        self.vad = EnergyVAD(rate=RATE, hangover_ms=max(500, silence_ms))
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=10.0, read=120.0, write=30.0, pool=10.0),
            trust_env=not _loopback(planner.base_url),
            transport=planner_transport,
        )
        # Playback and pauses are timed on this clock (tests drive their own).
        self.clock: Callable[[], float] = time.monotonic
        self.q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self.gate = LoudnessGate()
        self.system = ""
        self.tools: list[dict] = []
        self.history: list[dict] = []  # replaced, never changed in place (_with_message)
        self.frame: Frame | None = None
        self.frames_sent = 0
        self.reconnects = 0
        self.turns: asyncio.Queue[tuple[bytes, bool, float, _Utterance | None] | None] = asyncio.Queue()
        self.notes: list[str] = []
        # Set by LiveAgent: what the screen shows after these tool calls (a
        # frame and its label, or words alone). None: no one waits.
        self.observe: Callable[[list[str]], Awaitable[tuple[Frame | None, str]]] | None = None
        # Early transcription, and the planner asked in the same pause (stt_early).
        self.early = early
        self.max_tokens = max_tokens
        self.early_counts = EarlyCounts()
        self.outages = Outages(lambda: self.clock())
        self._worker: asyncio.Task | None = None
        self._turn: asyncio.Task | None = None
        self._results: dict[str, asyncio.Future] = {}
        self._open = False  # the VAD has an utterance open
        self._utt: _Utterance | None = None  # ... and this is it
        self._pending = 0  # utterances ended and not judged yet
        self._open_voiced_s = 0.0  # its speech so far
        self._open_tail = bytearray()  # its last half second, for its level
        self._open_held = False  # it paused the voice (activity on was sent)
        self._holds = 0  # utterances that paused the voice and are not judged yet
        self._paused_at: float | None = None  # the voice is paused since (activity on)
        self._play_end = 0.0  # when the client should have played all it got
        self._spoken: list[str] = []  # the text of this reply and the one before
        self._echoed = False  # this reply's sound was once taken for a turn
        self._last_heard = ""
        # The confirmation the next utterance answers: (confirm_id, resolve).
        self._confirm: tuple[str, Callable[[bool], None]] | None = None
        self._settled_at = -math.inf  # when the last one was settled
        self._say: asyncio.Queue | None = None  # the reply's sentences, while one is written
        self._side: set[asyncio.Task] = set()  # speech outside a reply, early work
        self._voices: set[asyncio.Task] = set()  # ... the speech
        self._open_started = 0.0
        self.closed = False

    # ---------------------------------------------------------------- protocol
    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self.system = system + SPOKEN_STYLE
        self.tools = openai_tools(tools)
        self._worker = asyncio.get_running_loop().create_task(self._listen())

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        pcm = resample_pcm16(pcm, rate, RATE)
        events = self.vad.feed(pcm, emit_speech=False)
        for ev in events:
            if ev.kind == "start":
                self._open, self._open_held = True, False
                self._open_started = self.clock()
                self._open_voiced_s = self.vad.start_ms / 1000
                self._open_tail = bytearray(pcm[-RATE:])
                self._open_utterance()
        if self._open and not any(ev.kind == "start" for ev in events):
            if rms_dbfs(pcm) > max(self.vad.min_db, self.vad.noise_db + self.vad.margin_db):
                self._open_voiced_s += len(pcm) / 2 / RATE
            self._open_tail = (self._open_tail + pcm)[-RATE:]
            if not any(ev.kind == "end" for ev in events):
                self._feed_early(pcm)
        if self._open and not self._open_held and self._open_voiced_s >= HOLD_AFTER_S and self._may_hold():
            await self._hold()
        for ev in events:
            if ev.kind == "end":
                utt, self._utt = self._utt, None
                self._pending += 1
                await self.turns.put((ev.pcm, self._open_held, self._open_started, utt))
                self._open, self._open_held = False, False

    def _may_hold(self) -> bool:
        """Talking over a reply whose own sound came back once only lowers it
        (the client does that from its own microphone), unless the speech is
        clearly louder than the user's level."""
        if not (self._echoed and self.speaking()):
            return True
        level = self.gate.level
        return level is not None and turn_level(bytes(self._open_tail)) >= level + ECHOED_MARGIN_DB

    async def _hold(self) -> None:
        """Pause the voice for this utterance until it is judged. The client
        keeps what arrives meanwhile and plays it after."""
        self._open_held = True
        self._holds += 1
        if self._holds == 1:
            self._paused_at = self.clock()
            await self.q.put(LiveEvent("activity", active=True))

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        if "crop" in frame.meta:
            return False
        self.frame = frame
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        """A note for the model (a delegated task ended): a turn of its own,
        after the reply in progress."""
        self.notes.append(text)
        if self._turn is not None and not self._turn.done():
            return
        # Notes kept after a "stop" go first.
        self._start_turn([{"type": "text", "text": self.notes.pop(0)}], image=False)

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        fut = self._results.get(call_id)
        if fut is not None and not fut.done():
            fut.set_result(result)

    async def events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self.q.get()
            yield ev
            if ev.kind == "closed":
                return

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        utt, self._utt = self._utt, None
        if utt is not None:
            self._let_go(utt)
        for task in (self._turn, self._worker, *self._side):
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError, Exception):
                    await task
        await self._http.aclose()
        await self.tts.aclose()
        c = self.early_counts
        if c.started:
            print(
                f"live: early planner requests: {c.started} sent, {c.used} used, {c.discarded} discarded",
                file=sys.stderr,
                flush=True,
            )
        await self.q.put(LiveEvent("closed"))

    # ---------------------------------------------------------------- hearing
    def replying(self) -> bool:
        return self._turn is not None and not self._turn.done()

    def _now(self) -> float:
        """The playback clock: it stands still while the voice is paused."""
        return self._paused_at if self._paused_at is not None else self.clock()

    def speaking(self) -> bool:
        """A reply is being written, or its voice may still be playing."""
        return self.replying() or self._now() < self._play_end + PLAYBACK_SLACK_S

    async def _resume(self, held: bool) -> None:
        """An utterance was judged: the voice goes on once none holds it."""
        if not held:
            return
        self._holds = max(0, self._holds - 1)
        if self._holds or self._open_held:
            return
        if self._paused_at is not None:
            if self._play_end + PLAYBACK_SLACK_S > self._paused_at:
                # What was left when it paused, and what came in the pause, plays from now.
                self._play_end += self.clock() - self._paused_at
            self._paused_at = None
        await self.q.put(LiveEvent("activity", active=False))

    async def _listen(self) -> None:
        """Judge each utterance in order, as it ends."""
        while True:
            item = await self.turns.get()
            if item is None:
                return
            pcm, held, started, utt = item
            try:
                await self._heard(pcm, held, started, utt)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await self._resume(held)
                await self._fail("speech", exc)
            finally:
                self._pending -= 1
                if utt is not None:
                    self._let_go(utt)

    async def _heard(self, pcm: bytes, held: bool, started: float = 0.0, utt: _Utterance | None = None) -> None:
        speaking = self.speaking()
        text = ""
        if heard_speech(pcm, RATE) and self.gate.admit(turn_level(pcm)):
            text = clean_transcript(await self._transcribe(pcm, utt.stt if utt is not None else None))
        if self._confirm is not None:
            return await self._answer(text, held, started)
        if text and started < self._settled_at + SETTLED_GRACE_S and confirm_answer(text) is not None:
            # A yes or no for the confirmation a click settled meanwhile.
            await self._resume(held)
            return
        echo = speaking and echo_of(text, " ".join(self._spoken))
        # Over a reply, the question just asked heard again is not a new one.
        if not text or echo or (speaking and text == self._last_heard):
            self._echoed = self._echoed or echo
            await self._resume(held)
            return
        self._last_heard = text
        # A reply may have started while it was transcribed (a delegated
        # task's note): one turn at a time.
        if speaking or self.speaking():
            await self.interrupt()
        await self._resume(held)
        await self.q.put(LiveEvent("transcript_in", text=text, final=True))
        if speaking and is_stop(text):
            return  # "stop" over a reply: the voice stops, nothing new is asked; notes wait
        self._start_turn([{"type": "text", "text": text}], image=True, plan=utt.plan if utt is not None else None)

    async def _transcribe(self, pcm: bytes, early: EarlyTranscriber | None) -> str:
        """The early transcript when nothing was said after it, else the
        whole utterance's."""
        text = await early.take() if early is not None else None
        if text is None:
            text = await self.stt.transcribe(pcm, RATE)
        self.outages.answered("speech")
        return text

    # ------------------------------------------------------- the pause, early
    def _open_utterance(self) -> None:
        stt = None
        if self.early:
            v = self.vad
            stt = EarlyTranscriber(
                _Screened(self.stt, self.gate), RATE, margin_db=v.margin_db, min_db=v.min_db, noise_db=v.noise_db
            )
        self._utt = _Utterance(stt)
        self._feed_early(self.vad.utterance())

    def _feed_early(self, chunk: bytes) -> None:
        utt = self._utt
        if utt is None or utt.stt is None:
            return
        runs = utt.stt.stats.started
        utt.stt.feed(chunk, self.vad.utterance)
        if utt.plan is not None and utt.stt.run is not utt.plan.run:
            # They went on talking: it answers half of what they say.
            self._drop_plan(utt.plan)
            utt.plan = None
        if utt.stt.stats.started != runs and utt.stt.run is not None:
            self._side_task(self._plan_early(utt, utt.stt.run))

    async def _plan_early(self, utt: _Utterance, run: asyncio.Task) -> None:
        """The early transcript is in: ask the planner now what the turn will
        ask when the VAD closes it, unless something else may come first."""
        await asyncio.wait([run])
        if run.cancelled() or run.exception() is not None:
            return
        text = clean_transcript(run.result() or "")
        if not text or utt is not self._utt or utt.stt is None or utt.stt.run is not run or utt.plan is not None:
            return
        if self.closed or self._pending or self.speaking() or self._confirm is not None:
            # A turn waits to be judged, a reply is out, or these words answer a question.
            return
        content = self._content([{"type": "text", "text": text}], image=True)
        asked = _with_message(self.history, {"role": "user", "content": content})
        utt.plan = _EarlyPlan(run, self.history, content, self.clock(), self._stream(self._payload(asked)))
        self._side.add(utt.plan.task)
        utt.plan.task.add_done_callback(self._side.discard)
        self.early_counts.started += 1

    def _drop_plan(self, plan: _EarlyPlan) -> None:
        if plan.adopted or plan.dropped:
            return
        plan.dropped = True
        plan.close()
        self.early_counts.discarded += 1

    def _let_go(self, utt: _Utterance) -> None:
        """The utterance was judged (or Live closed): its early work not taken is dropped."""
        if utt.plan is not None:
            self._drop_plan(utt.plan)
        if utt.stt is not None:
            utt.stt.cancel()

    # ----------------------------------------------------------- confirmation
    def ask_by_voice(self, confirm_id: str, summary: str, resolve: Callable[[bool], None]) -> str:
        """The safety gate waits for the user's OK on a line: speak the
        question and take the next utterance as the answer. Returns the
        question, for the transcript."""
        question = confirm_question(summary)
        self._confirm = (confirm_id, resolve)
        self._speak(question)
        return question

    def confirm_settled(self, confirm_id: str) -> None:
        """Answered (by voice or in the app) or timed out: the next utterance
        is a turn again."""
        self._settled_at = self.clock()
        if self._confirm is not None and self._confirm[0] == confirm_id:
            self._confirm = None

    async def _answer(self, text: str, held: bool, started: float) -> None:
        """An utterance while a confirmation waits: the answer, never a turn,
        never an interrupt of the tool that waits on it."""
        overlapped = self._play_end > 0 and started < self._play_end + PLAYBACK_SLACK_S
        spoken = " ".join(self._spoken)
        # Nothing heard (or a quieter voice: not transcribed), or the
        # question's or reply's own sound while it played: no answer.
        if not text or (overlapped and (echo_of(text, spoken) or set(_words(text)) <= set(_words(spoken)))):
            await self._resume(held)
            return
        confirm_id, resolve = self._confirm
        self._confirm = None
        answer = confirm_answer(text)
        await self._resume(held)
        await self.q.put(LiveEvent("transcript_in", text=text, final=True))
        resolve(answer is True)
        # Metadata only: what was said never goes to the log.
        outcome = {True: "approved", False: "declined"}.get(answer, "unclear, declined")
        print(f"live: confirmation {confirm_id[:8]} answered by voice ({outcome})", file=sys.stderr, flush=True)
        if answer is None:
            self._speak(DECLINED_UNCLEAR)

    def _speak(self, text: str) -> None:
        """Say something outside the model's words: after the sentences of
        the reply being written, or on its own."""
        self._spoken.append(text)
        self._spoken = self._spoken[-3:]
        if self._say is not None and self.replying():
            self._say.put_nowait(text)
            return
        say: asyncio.Queue[str | None] = asyncio.Queue()
        say.put_nowait(text)
        say.put_nowait(None)
        voice = self._side_task(self._voice(say))
        self._voices.add(voice)
        voice.add_done_callback(self._voices.discard)

    def _side_task(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self._side.add(task)
        task.add_done_callback(self._side.discard)
        return task

    async def interrupt(self) -> None:
        """Barge-in: the reply and its voice stop, then the client drops the
        voice it has: none of the old reply can come after `interrupted`. A
        pause still in force goes on until no utterance holds it. Notes that
        wait behind the reply stay queued for the next one."""
        turn, self._turn = self._turn, None
        stopping = [t for t in (turn, *self._voices) if t is not None and not t.done()]
        for task in stopping:
            task.cancel()
        if stopping:
            await asyncio.wait(stopping)
        self._play_end = 0.0
        await self.q.put(LiveEvent("interrupted"))

    # ----------------------------------------------------------------- a turn
    def _content(self, content: list[dict], image: bool) -> list[dict]:
        if image and self.frame is not None:
            return [{"type": "image_url", "image_url": {"url": self.frame.data_url()}}, *content]
        return content

    def _start_turn(self, content: list[dict], *, image: bool, plan: _EarlyPlan | None = None) -> None:
        content = self._content(content, image)
        stale = self._utt.plan if self._utt is not None else None
        if stale is not None and stale is not plan:
            # The history changes now: the open utterance's early request was asked on the old one.
            self._drop_plan(stale)
            self._utt.plan = None
        if plan is not None and (taken := plan.answers(self.history, content, self.clock())) is not None:
            content = taken
            plan.adopted = True
            self.early_counts.used += 1
        else:
            plan = None  # asked on something else: the caller drops it
        self._spoken = self._spoken[-1:]
        self._echoed = False
        self._turn = asyncio.get_running_loop().create_task(self._run_turn(content, plan))

    async def _run_turn(self, content: list[dict], plan: _EarlyPlan | None = None) -> None:
        self._add({"role": "user", "content": content})
        say: asyncio.Queue[str | None] = asyncio.Queue()
        self._say = say
        voice = asyncio.get_running_loop().create_task(self._voice(say))
        self._spoken.append("")
        try:
            for i in range(MAX_TOOL_ROUNDS):
                # The first request may have gone out in the pause before the
                # turn ended: the same request, read from where it is.
                text, calls = await self._complete(say, plan if i == 0 else None)
                self.outages.answered("planner")
                # Metadata only: how the planner answered, never what it said.
                names = ", ".join(c["name"] for c in calls) or "none"
                print(f"live: planner step {i + 1}: {len(text)} chars, tools: {names}", file=sys.stderr, flush=True)
                message: dict[str, Any] = {"role": "assistant", "content": text or None}
                if calls:
                    message["tool_calls"] = [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": c["arguments"]},
                        }
                        for c in calls
                    ]
                self._add(message)
                if not calls:
                    break
                await self._call_tools(calls, say)
            else:
                # Out of steps: the user still hears what was found or done.
                self._add({"role": "user", "content": [{"type": "text", "text": LAST_STEP}]})
                text, _ = await self._complete(say, tools=False)
                self._add({"role": "assistant", "content": text or None})
            say.put_nowait(None)
            await voice
        except asyncio.CancelledError:
            voice.cancel()
            try:
                await asyncio.wait([voice])  # it makes no more sound once the turn has stopped
            finally:
                self._settle_calls()
            raise
        except Exception as exc:
            voice.cancel()
            self._settle_calls()
            await self._fail("planner", exc)
        await self.q.put(LiveEvent("turn_complete"))
        if self.notes and self._turn is asyncio.current_task():
            note = self.notes.pop(0)
            self._start_turn([{"type": "text", "text": note}], image=False)

    def _payload(self, history: list[dict] | None = None, tools: bool = True) -> dict:
        p: dict[str, Any] = {
            "model": self.planner.model,
            "messages": [{"role": "system", "content": self.system}, *(self.history if history is None else history)],
            "stream": True,
            "max_tokens": self.max_tokens,
            "temperature": 0.3,
            "tools": self.tools,
            "tool_choice": "auto" if tools else "none",
            "stream_options": {"include_usage": True},
        }
        if self.planner.think_off:
            p.update(OLLAMA_THINK_OFF)
        elif self.planner.reasoning_effort:
            p["reasoning_effort"] = self.planner.reasoning_effort
        return p

    async def _stream(self, payload: dict) -> AsyncIterator[dict]:
        """One streamed completion: its events, as the server sends them."""
        url = f"{self.planner.base_url}/chat/completions"
        async with self._http.stream("POST", url, headers=self.planner.headers(), json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", "replace")
                raise ProviderError(f"HTTP {resp.status_code} from the planner: {redact_provider_text(body)[:200]}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                if isinstance(ev, dict):
                    yield ev

    async def _complete(
        self, say: asyncio.Queue, plan: _EarlyPlan | None = None, tools: bool = True
    ) -> tuple[str, list[dict]]:
        """One streamed completion (or the early one, `plan`): text to the
        transcript and the voice, tool calls gathered by index."""
        text, pending = "", ""
        calls: dict[int, dict] = {}
        stream = plan.events() if plan is not None else self._stream(self._payload(tools=tools))
        try:
            async with aclosing(stream) as events:
                async for ev in events:
                    if ev.get("error"):
                        err = ev["error"]
                        msg = err.get("message", "") if isinstance(err, dict) else str(err)
                        raise ProviderError(f"planner error: {redact_provider_text(msg)[:200]}")
                    for choice in ev.get("choices") or []:
                        delta = choice.get("delta") or {}
                        piece = delta.get("content")
                        if piece:
                            text += piece
                            self._spoken[-1] += piece
                            await self.q.put(LiveEvent("transcript_out", text=piece))
                            whole, pending = sentences(pending + piece)
                            for s in whole:
                                say.put_nowait(s)
                        for tc in delta.get("tool_calls") or []:
                            c = calls.setdefault(
                                int(tc.get("index", len(calls))), {"id": "", "name": "", "arguments": ""}
                            )
                            c["id"] = tc.get("id") or c["id"]
                            fn = tc.get("function") or {}
                            c["name"] += fn.get("name") or ""
                            c["arguments"] += fn.get("arguments") or ""
                    u = ev.get("usage")
                    if isinstance(u, dict):
                        usage = Usage(
                            in_text=int(u.get("prompt_tokens") or 0), out_text=int(u.get("completion_tokens") or 0)
                        )
                        await self.q.put(LiveEvent("usage", usage=usage))
        finally:
            if plan is not None:
                plan.close()
        for s in sentences(pending, final=True)[0]:
            say.put_nowait(s)
        out = []
        for i, c in sorted(calls.items()):
            c["id"] = c["id"] or f"call_{id(self)}_{len(self.history)}_{i}"
            out.append(c)
        return text, out

    async def _call_tools(self, calls: list[dict], say: asyncio.Queue) -> None:
        loop = asyncio.get_running_loop()
        for c in calls:
            try:
                args = json.loads(c["arguments"] or "{}")
            except ValueError:
                args = {"_raw": c["arguments"]}
            if not isinstance(args, dict):
                args = {"_raw": c["arguments"]}
            self._results[c["id"]] = loop.create_future()
            await self.q.put(LiveEvent("tool_call", call_id=c["id"], name=c["name"], args=args))
            if c["name"] == "say" and isinstance(args.get("text"), str):
                # Models answer through say as often as in words: it is spoken too.
                self._spoken[-1] += " " + args["text"]
                for line in sentences(args["text"], final=True)[0]:
                    say.put_nowait(line)
        seen = self.frame
        for c in calls:
            result = await self._results[c["id"]]
            self._results.pop(c["id"], None)
            self._add({"role": "tool", "tool_call_id": c["id"], "content": json.dumps(result)[:4000]})
        await self._screen_after([c["id"] for c in calls], seen)

    async def _screen_after(self, call_ids: list[str], seen: Frame | None) -> None:
        """The screen for the next step. After tools that posted input, only
        a frame captured after it, or words that say why there is none: an
        older frame never goes out as their result."""
        frame, note = (None, "") if self.observe is None else await self.observe(call_ids)
        if frame is None and not note and self.frame is not None and self.frame is not seen:
            frame, note = self.frame, SCREEN_NOW
        if frame is not None:
            self.frame = frame
            image = {"type": "image_url", "image_url": {"url": frame.data_url()}}
            self._add({"role": "user", "content": [image, {"type": "text", "text": note}]})
        elif note:
            self._add({"role": "user", "content": [{"type": "text", "text": note}]})

    def _settle_calls(self) -> None:
        """A turn stopped with tools still out: the agent cancels them, and
        the history answers every call, so the next request is well formed."""
        cancelled = []
        for cid, fut in list(self._results.items()):
            del self._results[cid]
            if fut.done() and not fut.cancelled():
                result = fut.result()  # it ran; the turn stopped before reading it
            else:
                fut.cancel()
                cancelled.append(cid)
                result = {"ok": False, "error": "interrupted"}
            self._add({"role": "tool", "tool_call_id": cid, "content": json.dumps(result)[:4000]})
        if cancelled:
            self.q.put_nowait(LiveEvent("tool_cancel", args={"ids": cancelled}))

    def _add(self, message: dict) -> None:
        self.history = _with_message(self.history, message)

    async def _fail(self, part: str, exc: BaseException) -> None:
        """A part did not answer. Kept for the metrics; the user is told
        which part, in fixed words, when Outages says so."""
        args: dict[str, Any] = {"part": part}
        if self.outages.failed(part):
            args.update(code=f"live_{part}", notice=NOTICES[part])
            # Metadata only: no transcript, address or server reply in the log.
            print(f"live: {part} does not answer ({type(exc).__name__})", file=sys.stderr, flush=True)
        detail = redact_provider_text(f"{type(exc).__name__}: {exc}")
        await self.q.put(LiveEvent("error", text=f"{part}: {detail}"[:200], args=args))

    # ------------------------------------------------------------------ voice
    async def _voice(self, say: asyncio.Queue) -> None:
        """Speak each sentence as it is complete; the client plays sentence
        N while N+1 is made. After a failure the rest of this reply is text
        only; the next reply tries the voice again."""
        failed = False
        while (s := await say.get()) is not None:
            if not self.voice_out or failed:
                continue
            try:
                async for pcm in self.tts.speak(s):
                    # Voice that arrives while it is paused waits behind what was left.
                    self._play_end = max(self._now(), self._play_end) + len(pcm) / 2 / RATE
                    await self.q.put(LiveEvent("audio_out", audio=pcm))
                self.outages.answered("voice")
            except Exception as exc:
                failed = True  # the transcript still arrives
                await self._fail("voice", exc)


def _loopback(url: str) -> bool:
    from ..config import _is_loopback

    try:
        return _is_loopback(httpx.URL(url).host)
    except Exception:
        return False


def create(model: str, config, silence_ms: int = 300, **kw) -> LocalLiveBackend:
    """`local` (the planner the user chose) or `local:<provider spec>`."""
    from ..providers import get_provider

    spec = model or config.provider
    vendor, _ = split_spec(spec)
    planner = get_provider(spec, config)
    if not isinstance(planner, OpenAICompatibleProvider):
        raise ValueError(
            f"local live mode needs an OpenAI-compatible planner (openai-compatible, vllm, ...), not {vendor!r}"
        )
    if not voice_stays_local(config) and split_spec(config.stt)[0] != "fake":
        raise ValueError(
            "local live mode needs speech to text on this computer: set stt to whisper-local or a local model"
        )
    tts = LocalTTS(config.base_url_unchecked(TTS_VENDOR), getattr(config, "tts_voice", DEFAULT_VOICE))
    kw.setdefault("early", early_enabled(config))
    kw.setdefault("max_tokens", max(MAX_TOKENS, int(getattr(config, "max_tokens", 0) or 0)))
    return LocalLiveBackend(planner, make_stt(config.stt, config), tts, silence_ms=silence_ms, **kw)
