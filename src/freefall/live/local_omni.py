"""Live mode on a self-hosted model that hears and sees, over plain Chat
Completions (`local-omni:<model>`).

For servers with no realtime endpoint, such as llama.cpp's `llama-server`
running Qwen3-Omni: the model takes each spoken turn as audio (no separate
speech-to-text) together with the newest screen, and answers with text and
tool calls. Nothing goes to a cloud company: the microphone and the screen go
only to the URL in `base_urls.local-omni` (default http://127.0.0.1:8080/v1,
llama-server's own default).

How a turn works:

- **Turns are detected here.** The microphone is checked for speech locally
  (`agent.voiced`); after `silence_ms` of quiet following speech, the turn's
  audio (with a short lead-in, so the first syllable is not cut) is sent as a
  16 kHz WAV `input_audio` part with the newest full screen as `image_url`.
  Speaking while a reply streams cancels it (barge-in).
- **Tool calls run as on the realtime backends.** Once every call of a reply
  has its result, the model is asked again with the screen after the action.
  A server that leaves `<tool_call>{...}</tool_call>` in the text (no tool
  parser) is understood too.
- **The server's cache keeps working.** The history only grows: nothing sent
  earlier is changed, so a server with prompt caching (llama.cpp) reads only
  the new turn. The screen goes with the newest message only and is not kept
  in the history. When the history gets long, the oldest turns are dropped in
  one go, so the cache is rebuilt rarely.
- **One line per reply in the brain log** (seconds, tokens read, tool names and
  how each call ended), never what was said or typed.
- **Text out.** The reply is a transcript (shown in the overlay; the app may
  read it aloud). llama.cpp does not run Qwen3-Omni's speech head.
- **No key needed.** If `LOCAL_OMNI_API_KEY` is set it is sent as a bearer token.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import sys
import time
import uuid
import wave
from collections import deque
from typing import Any, AsyncIterator, Sequence

from ..providers._http import post_json, sse_json
from ..providers.base import ProviderError
from ..types import Frame, ToolSpec
from .base import LiveEvent, Usage, resample_pcm16

VENDOR = "local-omni"
DEFAULT_BASE_URL = "http://127.0.0.1:8080/v1"
RATE = 16_000  # Qwen3-Omni's audio encoder; servers resample other rates anyway
MIN_SPEECH_MS = 200  # ignore blips shorter than this
LEAD_IN_MS = 300  # audio kept from just before speech was detected
MAX_TURN_S = 30  # a turn this long is sent even without a pause
MAX_MESSAGES = 48  # past this, the history is cut back to KEEP_MESSAGES
KEEP_MESSAGES = 24
LOAD_TIMEOUT_S = 300.0  # a large model loads on the first request
TOOL_TAG = "<tool_call>"
# Small local models often announce an action and end the reply there; on
# this backend a reply without a tool call ends the turn, so say it plainly.
ACT_NOW = (
    "\n\nThis connection is turn based: a reply without a tool call ends your turn and nothing happens "
    "until the user speaks again. When you say you will do something, call the tool for it in the same reply. "
    "Keep spoken text to one short sentence."
)
_TOOL_RE = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def wav16(pcm: bytes, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _held_back(text: str) -> int:
    """Length of a trailing partial `<tool_call>` tag, kept back from the transcript."""
    for n in range(min(len(text), len(TOOL_TAG) - 1), 0, -1):
        if TOOL_TAG.startswith(text[-n:]):
            return n
    return 0


class LocalOmniBackend:
    max_fps = 1.0  # frames are only held here; one is sent per turn
    audio_rate = RATE
    prefers_crops = False
    vendor = VENDOR

    def __init__(
        self,
        model: str,
        *,
        api_key: str | None = None,
        base_url: str = DEFAULT_BASE_URL,
        silence_ms: int = 300,
        speak: bool = False,
        max_tokens: int = 512,
    ):
        self.model = model
        self.name = f"{VENDOR}:{model}"
        self._key = api_key
        self.base_url = base_url.rstrip("/")
        self.silence_ms = max(silence_ms, 500)  # whole turns: wait for a real pause
        self.speak = speak
        self.max_tokens = max_tokens
        self.frames_sent = 0
        self.reconnects = 0
        self._system = ""
        self._tools: list[dict] = []
        self._history: list[dict] = []
        self._q: asyncio.Queue[LiveEvent] = asyncio.Queue()
        self._lead: deque[bytes] = deque()
        self._lead_ms = 0.0
        self._turn = bytearray()
        self._speaking = False
        self._speech_ms = 0.0
        self._quiet_ms = 0.0
        self._pending: Frame | None = None
        self._screen: dict | None = None
        self._screen_msg: dict | None = None
        self._notes: list[str] = []
        self._awaiting: set[str] = set()
        self._reply: asyncio.Task | None = None
        self._closed = False
        self._last_send = time.monotonic()

    @property
    def idle_s(self) -> float:
        return time.monotonic() - self._last_send

    def headers(self) -> dict[str, str]:
        h = {"content-type": "application/json"}
        if self._key:
            h["authorization"] = f"Bearer {self._key}"
        return h

    # ------------------------------------------------------------ lifecycle
    async def connect(self, system: str, tools: Sequence[ToolSpec]) -> None:
        self._system = system + ACT_NOW
        self._tools = [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in tools
        ]
        self._history.clear()
        self._awaiting.clear()
        self._notes.clear()
        self._pending = None
        self._screen = self._screen_msg = None
        self._reset_turn()
        self._closed = False
        # Load the model now (a router such as llama-server loads on demand),
        # so the first spoken turn does not wait for it or time out.
        try:
            await post_json(
                self.base_url + "/chat/completions",
                headers=self.headers(),
                payload={"model": self.model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1},
                base_url=self.base_url,
                timeout=LOAD_TIMEOUT_S,
            )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(f"can't reach the {VENDOR} server at {self.base_url}: {type(exc).__name__}") from exc

    async def close(self) -> None:
        self._closed = True
        await self._cancel_reply()

    def events(self) -> AsyncIterator[LiveEvent]:
        return self._events()

    async def _events(self) -> AsyncIterator[LiveEvent]:
        while True:
            ev = await self._q.get()
            yield ev
            if ev.kind == "closed":
                return

    # ------------------------------------------------------------ input
    def _reset_turn(self) -> None:
        self._lead.clear()
        self._lead_ms = 0.0
        self._turn = bytearray()
        self._speaking = False
        self._speech_ms = self._quiet_ms = 0.0

    async def send_audio(self, pcm: bytes, rate: int) -> None:
        from .agent import voiced

        chunk = resample_pcm16(pcm, rate, RATE)
        ms = len(chunk) / 2 / RATE * 1000
        loud = voiced(chunk)
        if not self._speaking:
            self._lead.append(chunk)
            self._lead_ms += ms
            while self._lead and self._lead_ms - len(self._lead[0]) / 2 / RATE * 1000 >= LEAD_IN_MS + MIN_SPEECH_MS:
                self._lead_ms -= len(self._lead.popleft()) / 2 / RATE * 1000
            if not loud:
                self._speech_ms = 0.0
                return
            self._speech_ms += ms
            if self._speech_ms < MIN_SPEECH_MS:
                return
            self._speaking = True
            self._quiet_ms = 0.0
            self._turn = bytearray(b"".join(self._lead))
            self._lead.clear()
            self._lead_ms = 0.0
            if self._reply is not None and not self._reply.done():
                await self._cancel_reply()
                await self._q.put(LiveEvent("interrupted"))
            await self._q.put(LiveEvent("activity", active=True))
            return
        self._turn += chunk
        self._quiet_ms = 0.0 if loud else self._quiet_ms + ms
        if self._quiet_ms >= self.silence_ms or len(self._turn) / 2 / RATE >= MAX_TURN_S:
            audio = bytes(self._turn)
            self._reset_turn()
            await self._q.put(LiveEvent("activity", active=False))
            await self._user_turn(audio)

    async def send_frame(self, frame: Frame, note: str = "") -> bool:
        if "crop" in frame.meta:
            return False
        self._pending = frame
        self.frames_sent += 1
        return True

    async def send_text(self, text: str) -> None:
        """A note from Freefall (a delegated task ended, ...): asked about at
        once when nothing is in flight, else sent with the next turn."""
        if not text:
            return
        if self._busy():
            self._notes.append(text)
            return
        self._add({"role": "user", "content": self._content(text=text)})
        self._start_reply()

    async def send_tool_result(self, call_id: str, name: str, result: dict) -> None:
        if call_id not in self._awaiting:
            return  # answered already (the user spoke again first)
        self._awaiting.discard(call_id)
        _log(f"{name} -> {_outcome(result)}")
        self._add({"role": "tool", "tool_call_id": call_id, "content": json.dumps(result)})
        if not self._awaiting and not self._speaking:
            content = self._content(text="The screen after the action.")
            self._add({"role": "user", "content": content})
            self._start_reply()

    # ------------------------------------------------------------ turns
    def _busy(self) -> bool:
        return self._speaking or bool(self._awaiting) or (self._reply is not None and not self._reply.done())

    def _content(self, *, audio: bytes = b"", text: str = "") -> list[dict]:
        parts: list[dict] = []
        notes, self._notes = self._notes, []
        for note in notes:
            parts.append({"type": "text", "text": note})
        if text:
            parts.append({"type": "text", "text": text})
        if audio:
            data = base64.b64encode(wav16(audio)).decode()
            parts.append({"type": "input_audio", "input_audio": {"data": data, "format": "wav"}})
        frame, self._pending = self._pending, None
        # The screen rides on the newest message only (see _messages), so the
        # history never changes and the server's prompt cache stays valid.
        self._screen = {"type": "image_url", "image_url": {"url": frame.data_url()}} if frame is not None else None
        return parts

    async def _user_turn(self, audio: bytes) -> None:
        # Calls still running when the user spoke again get a placeholder, so
        # every tool call keeps its answer and the history stays valid.
        for call_id in sorted(self._awaiting):
            self._add(
                {"role": "tool", "tool_call_id": call_id, "content": json.dumps({"note": "the user spoke again"})}
            )
        self._awaiting.clear()
        self._add({"role": "user", "content": self._content(audio=audio)})
        self._start_reply()

    def _add(self, msg: dict) -> None:
        if msg["role"] == "user":
            self._screen_msg = msg if self._screen is not None else None
        self._history.append(msg)
        if len(self._history) > MAX_MESSAGES:
            del self._history[: len(self._history) - KEEP_MESSAGES]
            # Never start with tool results whose call was dropped.
            while self._history and self._history[0]["role"] != "user":
                self._history.pop(0)

    def _messages(self) -> list[dict]:
        """System prompt, history, and the screen on the newest user message."""
        out: list[dict] = [{"role": "system", "content": self._system}]
        for m in self._history:
            if m is self._screen_msg and self._screen is not None:
                m = {**m, "content": [*_parts(m), self._screen]}
            out.append(m)
        return out

    def _start_reply(self) -> None:
        if self._closed:
            return
        self._reply = asyncio.ensure_future(self._run_reply())

    async def _cancel_reply(self) -> None:
        task, self._reply = self._reply, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _run_reply(self) -> None:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": self._messages(),
            "stream": True,
            "max_tokens": self.max_tokens,
            "temperature": 0.3,
            "stream_options": {"include_usage": True},
        }
        if self._tools:
            payload["tools"] = self._tools
            payload["tool_choice"] = "auto"
        text = ""
        shown = 0
        calls: dict[int, dict] = {}
        usage: Usage | None = None
        self._last_send = started = time.monotonic()
        try:
            async for chunk in sse_json(
                self.base_url + "/chat/completions", headers=self.headers(), payload=payload, base_url=self.base_url
            ):
                if chunk.get("usage"):
                    u = chunk["usage"]
                    usage = Usage(
                        in_text=int(u.get("prompt_tokens") or 0), out_text=int(u.get("completion_tokens") or 0)
                    )
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        text += delta["content"]
                        cut = text.find(TOOL_TAG)
                        end = cut if cut >= 0 else len(text) - _held_back(text)
                        if end > shown:
                            await self._q.put(LiveEvent("transcript_out", text=text[shown:end]))
                            shown = end
                    for tc in delta.get("tool_calls") or []:
                        c = calls.setdefault(int(tc.get("index") or 0), {"id": "", "name": "", "arguments": ""})
                        c["id"] = tc.get("id") or c["id"]
                        fn = tc.get("function") or {}
                        c["name"] += fn.get("name") or ""
                        c["arguments"] += fn.get("arguments") or ""
        except asyncio.CancelledError:
            if text.strip():
                self._history.append({"role": "assistant", "content": text[:shown] + " [interrupted]"})
            raise
        except Exception as exc:
            msg = str(exc) if isinstance(exc, ProviderError) else f"{type(exc).__name__} from {self.base_url}"
            await self._q.put(LiveEvent("error", text=msg))
            await self._q.put(LiveEvent("turn_complete"))
            return
        found = [calls[i] for i in sorted(calls)]
        spoken = text
        if not found and TOOL_TAG in text:  # a server without a tool parser
            for m in _TOOL_RE.finditer(text):
                try:
                    obj = json.loads(m.group(1))
                except ValueError:
                    continue
                args = obj.get("arguments", {})
                found.append(
                    {
                        "id": "",
                        "name": str(obj.get("name", "")),
                        "arguments": args if isinstance(args, str) else json.dumps(args),
                    }
                )
            spoken = text[: text.find(TOOL_TAG)]
        if shown < len(spoken):
            await self._q.put(LiveEvent("transcript_out", text=spoken[shown:]))
        msg: dict[str, Any] = {"role": "assistant", "content": spoken.strip() or None}
        if found:
            for c in found:
                c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}"
            msg["tool_calls"] = [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"], "arguments": c["arguments"] or "{}"},
                }
                for c in found
            ]
            self._awaiting = {c["id"] for c in found}
        self._history.append(msg)
        for c in found:
            try:
                args = json.loads(c["arguments"] or "{}")
            except ValueError:
                args = {"_raw": c["arguments"]}
            await self._q.put(LiveEvent("tool_call", call_id=c["id"], name=c["name"], args=args))
        _log(
            f"reply in {time.monotonic() - started:.1f} s, {usage.in_text if usage else '?'} tokens in, "
            + (f"calls {', '.join(c['name'] for c in found)}" if found else f"text only ({len(spoken.strip())} chars)")
        )
        if usage is not None:
            await self._q.put(LiveEvent("usage", usage=usage))
        await self._q.put(LiveEvent("turn_complete"))


def _outcome(result: dict) -> str:
    """ok / not found / failed, without the error text (it can quote typed text)."""
    if not isinstance(result, dict) or result.get("ok") is False:
        return "failed"
    return "not found" if result.get("found") is False else "ok"


def _log(line: str) -> None:
    print(f"live {VENDOR}: {line}", file=sys.stderr, flush=True)


def _parts(msg: dict) -> list[dict]:
    content = msg.get("content")
    return content if isinstance(content, list) else []


def create(model: str, config, **kw) -> LocalOmniBackend:
    if not model:
        raise ValueError("local-omni needs a model name: local-omni:<model id on your server>")
    return LocalOmniBackend(
        model,
        api_key=config.api_key(VENDOR),
        base_url=config.base_url(VENDOR) or DEFAULT_BASE_URL,
        **kw,
    )
