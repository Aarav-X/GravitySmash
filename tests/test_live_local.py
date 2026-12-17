"""Live mode with local parts (live/local.py): offline, with mocked planner
and voice servers and a scripted speech to text."""

import array
import asyncio
import json
import math
import re
from io import BytesIO

import httpx
import pytest

from PIL import Image

from freefall.commands import parse_line
from freefall.config import Config
from freefall.live import live_prompt
from freefall.live.agent import SCREEN_AFTER, SCREEN_UNCHANGED, SCREEN_UNKNOWN, LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.local import (
    NOTICE_REPEAT_S,
    NOTICES,
    SCREEN_NOW,
    EarlyCounts,
    LocalLiveBackend,
    LocalTTS,
    LoudnessGate,
    create,
    echo_of,
    sentences,
    turn_level,
)
from freefall.providers.base import ProviderError
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.server.session import Session
from freefall.types import Frame

RATE = 24000


def tone(seconds, amp=0.3):
    n = int(seconds * RATE)
    return array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\0" * (int(seconds * RATE) * 2)


def sse(*events):
    body = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())


def text_reply(text):
    words = text.split(" ")
    return [{"choices": [{"delta": {"content": w + (" " if i < len(words) - 1 else "")}}]} for i, w in enumerate(words)]


def tool_reply(call_id, name, args):
    return [
        {
            "choices": [
                {"delta": {"tool_calls": [{"index": 0, "id": call_id, "function": {"name": name, "arguments": ""}}]}}
            ]
        },
        {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": json.dumps(args)}}]}}]},
    ]


class ScriptedSTT:
    name = "scripted"

    def __init__(self, *texts):
        self.texts = list(texts)
        self.calls = 0

    async def transcribe(self, pcm, rate):
        self.calls += 1
        return self.texts.pop(0) if self.texts else ""


class Clock:
    """A clock the test moves: talking takes as long as its audio does."""

    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class Held(httpx.AsyncByteStream):
    """A planner answer that never comes; records when the request is closed."""

    def __init__(self):
        self.closed = False

    async def __aiter__(self):
        await asyncio.Event().wait()
        yield b""

    async def aclose(self):
        self.closed = True


class Rig:
    """A backend with mocked servers; `events` collects what it yields.

    A reply is a list of SSE events, or an httpx.Response. `planner_down`,
    `voice_down`: that server does not answer. `asked`: per planner request,
    whether the VAD still had the utterance open (asked in the pause)."""

    def __init__(self, replies, stt, seconds_per_sentence=1.0, *, clock=None, early=False):
        self.requests = []
        self.spoken = []
        self.asked = []
        self.replies = list(replies)
        self.clock = clock
        self.planner_down = self.voice_down = False

        def planner(request):
            if self.planner_down:
                raise httpx.ConnectError("All connection attempts failed")
            self.requests.append(json.loads(request.content))
            self.asked.append(self.backend._open)
            reply = self.replies.pop(0)
            return reply if isinstance(reply, httpx.Response) else sse(*reply)

        def tts(request):
            if self.voice_down:
                return httpx.Response(500)
            self.spoken.append(json.loads(request.content)["input"])
            return httpx.Response(200, content=tone(seconds_per_sentence, 0.1))

        provider = OpenAICompatibleProvider("qwen", "key", "http://127.0.0.1:8766/v1", reasoning_effort="off")
        self.tts = LocalTTS("http://127.0.0.1:8180/v1", transport=httpx.MockTransport(tts))
        self.backend = LocalLiveBackend(
            provider, stt, self.tts, planner_transport=httpx.MockTransport(planner), early=early
        )
        if clock is not None:
            self.backend.clock = clock
        self.events: list[LiveEvent] = []

    async def __aenter__(self):
        await self.backend.connect("You are Freefall.", [])
        self.pump = asyncio.create_task(self._pump())
        return self

    async def __aexit__(self, *exc):
        await self.backend.close()
        await self.pump

    async def _pump(self):
        async for ev in self.backend.events():
            self.events.append(ev)

    async def feed(self, chunk, paced=False):
        """Audio as the clients send it, 40 ms at a time. The clock moves
        with it; `paced` lets the backend's own work run between chunks."""
        for i in range(0, len(chunk), 1920):
            piece = chunk[i : i + 1920]
            if self.clock is not None:
                self.clock.t += len(piece) / 2 / RATE
            await self.backend.send_audio(piece, RATE)
            if paced:
                await asyncio.sleep(0.002)

    async def say(self, seconds=0.5, amp=0.3, paced=False):
        """An utterance: speech, then the silence that ends it."""
        await self.feed(tone(seconds, amp), paced)
        await self.feed(silence(0.7), paced)
        await self.settle()

    async def settle(self):
        for _ in range(200):
            await asyncio.sleep(0.005)
            if self.backend.turns.empty() and not self.backend.replying():
                await asyncio.sleep(0.02)
                if self.backend.turns.empty():
                    return

    def kinds(self, since=0):
        out = []
        for ev in self.events[since:]:
            if ev.kind == "activity":
                out.append(f"activity {'on' if ev.active else 'off'}")
            elif ev.kind not in ("transcript_out", "audio_out", "usage"):
                out.append(ev.kind)
        return out


async def wait_for(cond, seconds=2.0):
    for _ in range(int(seconds / 0.005)):
        if cond():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("timed out")


def test_a_real_turn_over_the_reply_interrupts_it_then_is_answered():
    async def run():
        replies = [text_reply("The screen is black. It is empty."), text_reply("Opening the settings.")]
        stt = ScriptedSTT("what is on the screen", "open the settings please")
        async with Rig(replies, stt) as rig:
            await rig.say()
            await wait_for(lambda: any(e.kind == "audio_out" for e in rig.events))
            assert rig.kinds() == ["activity on", "activity off", "transcript_in", "turn_complete"]
            assert rig.spoken == ["The screen is black.", "It is empty."]
            mark = len(rig.events)
            await rig.say()
            await wait_for(lambda: rig.kinds(mark).count("turn_complete") == 1)
            # Paused, dropped, resumed, then what was said and the new reply.
            assert rig.kinds(mark) == ["activity on", "interrupted", "activity off", "transcript_in", "turn_complete"]
            heard = [e.text for e in rig.events[mark:] if e.kind == "transcript_in"]
            assert heard == ["open the settings please"]
            assert rig.spoken[-1] == "Opening the settings."
            # The second request carries the history, the newest image only.
            assert [m["role"] for m in rig.requests[1]["messages"]][-2:] == ["assistant", "user"]
            assert rig.requests[1]["reasoning_effort"] == "off"
            assert rig.requests[1]["stream"] is True

    asyncio.run(run())


def test_nothing_an_echo_or_a_quieter_voice_only_resumes_the_reply():
    async def run():
        replies = [text_reply("The screen is black and the window is empty now. That is all I see."), text_reply("Ok.")]
        stt = ScriptedSTT("what is on the screen", "", "the screen is black and the window is empty", "scroll down")
        async with Rig(replies, stt, seconds_per_sentence=5.0) as rig:
            await rig.say()
            await wait_for(lambda: any(e.kind == "audio_out" for e in rig.events))
            mark = len(rig.events)
            await rig.say()  # nothing heard
            assert rig.kinds(mark) == ["activity on", "activity off"]
            mark = len(rig.events)
            await rig.say()  # its own voice come back
            assert rig.kinds(mark) == ["activity on", "activity off"]
            assert rig.backend._echoed
            mark = len(rig.events)
            calls = stt.calls
            await rig.say(amp=0.01)  # someone across the room: not transcribed
            assert stt.calls == calls and rig.kinds(mark) == []
            # Echoed once: talking over this reply no longer pauses it, but a
            # real turn still interrupts it when it ends.
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds(mark))
            assert rig.kinds(mark) == ["interrupted", "transcript_in", "turn_complete"]

    asyncio.run(run())


def test_a_short_sound_does_not_pause_the_voice():
    async def run():
        async with Rig([], ScriptedSTT()) as rig:
            await rig.say(seconds=0.1)
            assert "activity on" not in rig.kinds()

    asyncio.run(run())


def test_tool_calls_run_and_their_results_continue_the_reply():
    async def run():
        replies = [tool_reply("call_1", "say", {"text": "Hello there."}), text_reply("Done.")]
        async with Rig(replies, ScriptedSTT("say hello")) as rig:
            await rig.say()
            await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
            call = next(e for e in rig.events if e.kind == "tool_call")
            assert (call.call_id, call.name, call.args) == ("call_1", "say", {"text": "Hello there."})
            await rig.backend.send_tool_result("call_1", "say", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            second = rig.requests[1]["messages"]
            assert second[-2]["tool_calls"][0]["function"] == {"name": "say", "arguments": '{"text": "Hello there."}'}
            assert second[-1] == {"role": "tool", "tool_call_id": "call_1", "content": '{"ok": true}'}
            assert rig.requests[0]["tools"] == [] and rig.requests[0]["tool_choice"] == "auto"
            # What say shows is spoken too, then the reply's words.
            assert rig.spoken == ["Hello there.", "Done."]

    asyncio.run(run())


def test_an_interrupted_turn_cancels_its_tools_and_answers_them_in_the_history():
    async def run():
        replies = [tool_reply("call_1", "act", {"lines": ["wait 300"]}), text_reply("Sure.")]
        async with Rig(replies, ScriptedSTT("wait a moment", "make the window bigger instead")) as rig:
            await rig.say()
            await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            cancel = next(e for e in rig.events if e.kind == "tool_cancel")
            assert cancel.args == {"ids": ["call_1"]}
            roles = [m["role"] for m in rig.requests[1]["messages"]]
            assert roles[-3:] == ["assistant", "tool", "user"]
            await rig.backend.send_tool_result("call_1", "act", {"ok": True})  # late: ignored

    asyncio.run(run())


def test_text_only_when_the_client_plays_no_voice():
    async def run():
        async with Rig([text_reply("Hello there.")], ScriptedSTT("hi")) as rig:
            rig.backend.voice_out = False
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert rig.spoken == [] and not any(e.kind == "audio_out" for e in rig.events)
            assert "".join(e.text for e in rig.events if e.kind == "transcript_out") == "Hello there."

    asyncio.run(run())


def test_the_voice_stays_on_loopback():
    for url in ("http://10.0.0.5:8180/v1", "http://localhost:8180/v1", "http://user:pw@127.0.0.1:8180/v1"):
        with pytest.raises(ValueError):
            LocalTTS(url)
    assert LocalTTS("http://[::1]:8180/v1").base_url == "http://[::1]:8180/v1"

    async def run():
        moved = httpx.MockTransport(
            lambda r: httpx.Response(307, headers={"location": "http://10.0.0.5/v1/audio/speech"})
        )
        tts = LocalTTS("http://127.0.0.1:8180/v1", transport=moved)
        assert tts._client.follow_redirects is False and tts._client.trust_env is False
        with pytest.raises(ProviderError, match="redirected"):
            [chunk async for chunk in tts.speak("hi")]
        await tts.aclose()

    asyncio.run(run())


def test_turn_helpers():
    assert echo_of("the screen is black", "The screen is black. It is empty.")
    assert not echo_of("open the settings", "The screen is black.")
    assert not echo_of("black", "black")  # too short to tell
    gate = LoudnessGate()
    assert gate.admit(-20) and gate.admit(-25) and not gate.admit(-40)
    assert turn_level(tone(0.5, 0.3)) > turn_level(tone(0.5, 0.03)) + 15
    assert sentences("Hello there. How are", final=False) == (["Hello there."], " How are")
    assert sentences("**Done**", final=True) == (["Done"], "")
    assert sentences("Version 3.5 is out", final=False) == ([], "Version 3.5 is out")


def test_local_is_allowed_while_voice_stays_local_and_other_vendors_are_not():
    async def run(live_provider):
        cfg = Config(
            provider="openai-compatible:qwen",
            stt="whisper-local",
            decider="local",
            grounder="",
            live_provider=live_provider,
        )
        s = Session(cfg)
        s.platform = "windows"
        try:
            await s.live_start(speak=True)
            return s.live
        finally:
            await s.close()

    live = asyncio.run(run("local"))
    assert live is not None and live.backend.name == "local:openai-compatible:qwen"
    assert live.backend.voice_out is True
    assert "Windows PC" in live.backend.system and "ctrl+a" in live.backend.system
    with pytest.raises(ValueError, match="voice stays"):
        asyncio.run(run("gemini-live:gemini-4-live"))


def test_local_needs_local_speech_and_a_compatible_planner():
    with pytest.raises(ValueError, match="speech to text on this computer"):
        create("", Config(provider="openai-compatible:qwen", stt="openai:gpt-4o-mini-transcribe"))
    with pytest.raises(ValueError, match="OpenAI-compatible"):
        create("", Config(provider="fake:scripted", stt="whisper-local"))
    b = create("vllm:other", Config(provider="openai-compatible:qwen", stt="whisper-local"))
    assert b.name == "local:vllm:other"


def test_the_prompt_names_the_clients_os():
    assert "Windows PC" in live_prompt("windows") and "press ctrl+a" in live_prompt("windows")
    assert "Mac" in live_prompt("macos") and "press cmd+a" in live_prompt("macos")


# ------------------------------------------------------------ confirmations


def confirm_rig(*heard):
    """A reply waiting on an `act` call whose line the gate asks about."""
    replies = [tool_reply("call_1", "act", {"lines": ["press enter"]}), text_reply("Sent.")]
    return Rig(replies, ScriptedSTT("send the message", *heard))


async def waiting_on_the_gate(rig):
    await rig.say()
    await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
    answers = []
    question = rig.backend.ask_by_voice("c_1", 'press enter (button "Send")', answers.append)
    await wait_for(lambda: question in rig.spoken)
    return answers, question


@pytest.mark.parametrize(
    "said, approved",
    [("Go ahead.", True), ("yes please", True), ("Okay, do it.", True), ("No.", False), ("Don't.", False)],
)
def test_a_spoken_answer_settles_the_confirmation_and_is_not_a_turn(said, approved):
    async def run():
        async with confirm_rig(said) as rig:
            answers, _ = await waiting_on_the_gate(rig)
            mark = len(rig.events)
            await rig.say()
            assert answers == [approved]
            # Not a turn: no planner call, no interrupt, the tool still waits.
            assert len(rig.requests) == 1 and rig.backend.replying()
            assert rig.kinds(mark) == ["activity on", "activity off", "transcript_in"]
            assert rig.backend._confirm is None
            await rig.backend.send_tool_result("call_1", "act", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert "tool_cancel" not in rig.kinds() and len(rig.requests) == 2

    asyncio.run(run())


def test_an_unclear_answer_declines_and_says_so():
    async def run():
        async with confirm_rig("what time is it") as rig:
            answers, _ = await waiting_on_the_gate(rig)
            await rig.say()
            assert answers == [False]
            await wait_for(lambda: "All right, I won't." in rig.spoken)
            assert len(rig.requests) == 1

    asyncio.run(run())


def test_the_questions_own_sound_or_a_quieter_voice_is_no_answer():
    async def run():
        async with confirm_rig("Should I proceed?", "go ahead") as rig:
            answers, _ = await waiting_on_the_gate(rig)
            await rig.say()  # its own words, while it plays
            assert answers == [] and rig.backend._confirm is not None
            calls = rig.backend.stt.calls
            await rig.say(amp=0.01)  # someone across the room: not even transcribed
            assert answers == [] and rig.backend.stt.calls == calls
            await rig.say()
            assert answers == [True]

    asyncio.run(run())


@pytest.mark.parametrize(
    "summary",
    [
        "press enter",
        'press enter (button "Send")',
        'press #3 (button "OK" in dialog "Delete?")',
        'click 410 220 (button "Cancel")',
        'type "yes" (field "Reply")',
        "press cmd+delete (held: shift)",
        'press space (button "Go ahead and do it")',
    ],
)
def test_the_spoken_question_holds_no_answer(summary):
    from freefall.live.local import ANSWER_WORDS, confirm_answer, confirm_question

    q = confirm_question(summary)
    assert not set(re.findall(r"[a-z]+", q.lower())) & ANSWER_WORDS, q
    assert confirm_answer(q) is None
    assert not re.search(r"\d", q), "no coordinates or element numbers are read out"


def test_answers_are_whole_utterances():
    from freefall.live.local import confirm_answer

    assert confirm_answer("Yeah, go ahead.") is True
    assert confirm_answer("OK.") is True and confirm_answer("o.k.") is True
    assert confirm_answer("Nope.") is False and confirm_answer("never mind") is False
    for doubtful in ("yes no", "don't do it", "sure thing", "yes, send it to Bob", "", "uh"):
        assert confirm_answer(doubtful) is None, doubtful


def gate_session(monkeypatch):
    """A Live session on the local backend, with what it emits recorded."""
    from brain_host import as_brain_host

    as_brain_host(monkeypatch, "windows")
    from freefall.decide.fake import FakeDecider
    from freefall.server.dispatch import WireGate

    cfg = Config(
        provider="openai-compatible:qwen", stt="whisper-local", decider="local", grounder="", live_provider="local"
    )
    s = Session(cfg)
    s.platform = "windows"
    emitted = []

    async def emit(kind, **data):
        emitted.append((kind, data))

    async def start():
        await s.live_start(speak=True)
        spoken = []

        def tts(request):
            spoken.append(json.loads(request.content)["input"])
            return httpx.Response(200, content=tone(0.5, 0.1))

        s.live.backend.tts = LocalTTS("http://127.0.0.1:8180/v1", transport=httpx.MockTransport(tts))
        s.emit = emit
        s.mode, s.cmd_id = "background", "c_000000000007"
        return WireGate(s, FakeDecider({"risk": 0})), spoken

    return s, emitted, start


def safety_events(emitted):
    return [(k, d) for k, d in emitted if k in ("computer.safety.finished", "confirm.request")]


@pytest.mark.parametrize("how", ["voice yes", "voice no", "voice unclear", "app click"])
def test_every_confirmation_ends_with_a_finished_for_its_line(how, monkeypatch):
    from freefall.safety.gate import Verdict

    async def run():
        s, emitted, start = gate_session(monkeypatch)
        try:
            gate, spoken = await start()
            v = Verdict("confirm", "sends a message", 0.9)
            t = asyncio.create_task(gate.finalize(parse_line("press enter"), v))
            await wait_for(lambda: s.pending)
            key = next(iter(s.pending))
            backend = s.live.backend
            assert backend._confirm[0] == key
            question = next(d["text"] for k, d in emitted if k == "live.transcript")
            if how == "app click":
                await s.receive(json.dumps(dict(type="confirm.reply", data=dict(confirm_id=key, approved=True))))
            else:
                said = {"voice yes": "go ahead", "voice no": "no", "voice unclear": "maybe later"}[how]
                await backend._answer(said, False, 0.0)
            out = await asyncio.wait_for(t, 2)
            approved = how in ("voice yes", "app click")
            assert out.action == ("allow" if approved else "deny")
            assert backend._confirm is None
            events = safety_events(emitted)
            assert [k for k, _ in events] == ["computer.safety.finished", "confirm.request", "computer.safety.finished"]
            assert events[0][1]["outcome"] == "confirm"
            assert events[1][1]["cmd_id"] == "c_000000000007" and events[1][1]["confirm_id"] == key
            assert events[2][1] == {
                "cmd_id": "c_000000000007",
                "outcome": "allow" if approved else "block",
                "risk": 0.9,
                "reason": "sends a message " + ("(confirmed by user)" if approved else "(not confirmed)"),
            }
            assert question == "I need your permission to press enter. Should I proceed?"
            await wait_for(lambda: question in spoken)
            if how == "voice unclear":
                await wait_for(lambda: "All right, I won't." in spoken)
        finally:
            await s.close()

    asyncio.run(run())


def test_a_stop_while_asked_still_ends_the_line(monkeypatch):
    from freefall.safety.gate import Verdict

    async def run():
        s, emitted, start = gate_session(monkeypatch)
        try:
            gate, _ = await start()
            t = asyncio.create_task(gate.finalize(parse_line("press enter"), Verdict("confirm", "sends", 0.9)))
            await wait_for(lambda: s.pending)
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
            last = safety_events(emitted)[-1][1]
            assert (last["outcome"], last["reason"]) == ("block", "sends (stopped)")
            assert s.live.backend._confirm is None
        finally:
            await s.close()

    asyncio.run(run())


# ------------------------------------------------- talking over a paused reply


def test_talking_longer_than_the_rest_of_the_reply_still_interrupts_it():
    """The voice is paused while the user talks: 3 s of talking over the
    last 1.5 s of a reply is still talking over it."""

    async def run():
        clock = Clock()
        replies = [text_reply("The screen is black."), text_reply("Opening the other window.")]
        stt = ScriptedSTT("what is on the screen", "actually open the other window please")
        async with Rig(replies, stt, seconds_per_sentence=2.0, clock=clock) as rig:
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            clock.t = rig.backend._play_end - 1.5  # 1.5 s of the reply still to play
            mark = len(rig.events)
            await rig.say(seconds=3.0)
            await wait_for(lambda: "turn_complete" in rig.kinds(mark))
            assert rig.kinds(mark) == ["activity on", "interrupted", "activity off", "transcript_in", "turn_complete"]
            assert rig.spoken[-1] == "Opening the other window."

    asyncio.run(run())


@pytest.mark.parametrize(
    "heard, kinds",
    [
        ("stop", ["activity on", "interrupted", "activity off", "transcript_in"]),  # the voice stops, nothing asked
        ("the screen is black and the window is empty", ["activity on", "activity off"]),  # its own sound
    ],
)
def test_a_stop_or_the_replys_echo_over_a_long_pause_is_no_request(heard, kinds):
    async def run():
        clock = Clock()
        replies = [text_reply("The screen is black and the window is empty now.")]
        async with Rig(replies, ScriptedSTT("what is on the screen", heard), clock=clock) as rig:
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            clock.t = rig.backend._play_end - 1.5
            mark = len(rig.events)
            await rig.say(seconds=3.0)
            assert rig.kinds(mark) == kinds
            assert len(rig.requests) == 1

    asyncio.run(run())


def test_voice_that_arrives_in_the_pause_plays_after_what_was_left():
    async def run():
        clock = Clock()
        async with Rig(
            [text_reply("The screen is black.")], ScriptedSTT("what is on the screen", ""), clock=clock
        ) as rig:
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            clock.t = rig.backend._play_end - 1.0
            await rig.feed(tone(1.5))  # talking: the voice is paused
            b = rig.backend
            left = b._play_end - b._paused_at
            assert left > 0.5
            mark = len(rig.events)
            b._speak("One more sentence.")  # a second of voice, made while it is paused
            await wait_for(lambda: any(e.kind == "audio_out" for e in rig.events[mark:]))
            await rig.feed(tone(1.5))
            await rig.feed(silence(0.7))
            await rig.settle()  # nothing heard: it goes on
            assert rig.kinds()[-1] == "activity off" and b._paused_at is None
            assert b._play_end - clock() == pytest.approx(left + 1.0, abs=0.01)

    asyncio.run(run())


# ------------------------------------------------------- the screen after acts


def jpeg(color="black"):
    b = BytesIO()
    Image.new("RGB", (64, 40), color).save(b, "JPEG")
    return b.getvalue()


def acting_session():
    """A session whose acts run here, dry, with a first frame."""
    s = Session(Config(provider="fake:scripted", decider="local", grounder=""))
    s.ring.push(Frame(jpeg(), 64, 40, s.clock.now()))
    return s


def test_after_an_act_the_next_step_waits_for_a_frame_taken_after_it():
    async def run():
        s = acting_session()
        replies = [tool_reply("call_1", "act", {"lines": ["press escape"]}), text_reply("Done.")]
        rig = Rig(replies, ScriptedSTT("close the dialog"))
        agent = LiveAgent(s, rig.backend, None, None)
        await agent.start()
        try:
            await rig.feed(tone(0.5))
            await rig.feed(silence(0.7))
            await wait_for(lambda: s.live_posted is not None)
            await asyncio.sleep(0.2)
            assert len(rig.requests) == 1  # the next step waits for the screen
            after = s.ring.push(Frame(jpeg("white"), 64, 40, s.clock.now()))
            await wait_for(lambda: len(rig.requests) == 2)
            image, label = rig.requests[1]["messages"][-1]["content"]
            assert label == {"type": "text", "text": SCREEN_AFTER}
            assert image["image_url"]["url"] == after.data_url()
        finally:
            await agent.close()

    asyncio.run(run())


def test_without_a_new_frame_the_planner_is_told_so_and_shown_no_older_one():
    async def run():
        s = acting_session()
        s.cfg.app_response_timeout_s = 0.2
        replies = [tool_reply("call_1", "act", {"lines": ["press escape"]}), text_reply("Done.")]
        rig = Rig(replies, ScriptedSTT("close the dialog"))
        agent = LiveAgent(s, rig.backend, None, None)
        await agent.start()
        try:
            await rig.feed(tone(0.5))
            await rig.feed(silence(0.7))
            await wait_for(lambda: len(rig.requests) == 2)
            assert rig.requests[1]["messages"][-1] == {
                "role": "user",
                "content": [{"type": "text", "text": SCREEN_UNKNOWN.format(s=0.2)}],
            }
        finally:
            await agent.close()

    asyncio.run(run())


def test_tools_that_do_not_act_do_not_wait():
    async def run():
        s = acting_session()
        replies = [tool_reply("call_1", "say", {"text": "Hello there."}), text_reply("Done.")]
        rig = Rig(replies, ScriptedSTT("say hello"))
        agent = LiveAgent(s, rig.backend, None, None)
        await agent.start()
        try:
            await rig.feed(tone(0.5))
            await rig.feed(silence(0.7))
            await wait_for(lambda: any(e.get("tool") == "say" for e in agent.trace))
            await wait_for(lambda: len(rig.requests) == 2, seconds=0.5)  # app_response_timeout_s is 1.5
            assert rig.requests[1]["messages"][-1]["role"] == "tool"
        finally:
            await agent.close()

    asyncio.run(run())


def test_only_the_local_backend_is_asked_for_the_screen_after_its_tools():
    from freefall.live.fake import FakeLiveBackend

    s = acting_session()
    hosted = LiveAgent(s, FakeLiveBackend(), None, None)
    assert not hosted._observed and not hasattr(hosted.backend, "observe")
    rig = Rig([], ScriptedSTT())
    local = LiveAgent(s, rig.backend, None, None)
    assert rig.backend.observe == local.screen_after


def test_frames_are_judged_by_when_they_were_captured():
    async def run():
        s = acting_session()
        s.cfg.app_response_timeout_s = 0.2
        agent = LiveAgent(s, Rig([], ScriptedSTT()).backend, None, None)
        assert await agent.screen_after(["c0"]) == (None, "")  # no input posted: at once
        t = s.clock.now()
        meta = lambda captured: {"client_ts": captured + 0.01, "captured": captured}  # noqa: E731
        agent._posted["c1"] = (t, 100.0)  # posted at 100.0 on the client's clock
        # Changed, arrived after the input, but captured before it: not its result.
        s.ring.push(Frame(jpeg("white"), 64, 40, t + 0.05, meta=meta(99.9)))
        assert await agent.screen_after(["c1"]) == (None, SCREEN_UNKNOWN.format(s=0.2))
        agent._posted["c2"] = (t, 100.0)
        s.ring.push(Frame(jpeg("white"), 64, 40, t + 0.1, changed=False, meta=meta(100.2)))
        assert await agent.screen_after(["c2"]) == (None, SCREEN_UNCHANGED)
        agent._posted["c3"] = (t, 100.0)
        later = Frame(jpeg("gray"), 64, 40, t + 0.2, meta=meta(100.4))
        asyncio.get_running_loop().call_later(0.05, s.ring.push, later)
        assert await agent.screen_after(["c3"]) == (later, SCREEN_AFTER)

    asyncio.run(run())


def test_a_frame_that_came_during_tools_is_never_their_result():
    async def run():
        replies = [tool_reply("call_1", "act", {"lines": ["press escape"]}), text_reply("Done.")]
        async with Rig(replies, ScriptedSTT("close it")) as rig:
            b = rig.backend
            told = []

            async def observe(ids):
                told.append(ids)
                return None, SCREEN_UNCHANGED

            b.observe = observe
            await rig.say()
            await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
            await b.send_frame(Frame(jpeg("white"), 64, 40, 1.0))  # came while the act ran
            await b.send_tool_result("call_1", "act", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert told == [["call_1"]]
            last = rig.requests[1]["messages"][-1]
            assert last == {"role": "user", "content": [{"type": "text", "text": SCREEN_UNCHANGED}]}
            # Tools that did not act: a frame that came meanwhile is the screen now.
            b.observe = None
            seen = b.frame
            await b.send_frame(Frame(jpeg("gray"), 64, 40, 2.0))
            await b._screen_after(["x"], seen)
            assert b.history[-1]["content"][1] == {"type": "text", "text": SCREEN_NOW}

    asyncio.run(run())


# ---------------------------------------------------------- parts that fail


class CountingSTT:
    """A new request each time (the same words over a reply would be taken for its echo)."""

    name = "counting"

    def __init__(self):
        self.calls = 0
        self.down = False

    async def transcribe(self, pcm, rate):
        if self.down:
            raise httpx.ConnectError("All connection attempts failed")
        self.calls += 1
        return f"open window number {self.calls}"


@pytest.mark.parametrize("part", ["speech", "planner", "voice"])
def test_a_part_that_does_not_answer_is_said_once_again_later_and_after_it_came_back(part):
    async def run():
        clock = Clock()
        stt = CountingSTT()
        async with Rig([text_reply("Opening it.") for _ in range(8)], stt, clock=clock) as rig:

            def down(on):
                if part == "speech":
                    stt.down = on
                elif part == "planner":
                    rig.planner_down = on
                else:
                    rig.voice_down = on

            async def turn():
                await rig.say()
                await rig.settle()
                clock.t += 5  # the reply has played

            down(True)
            await turn()
            await turn()  # still down: not said again
            clock.t += NOTICE_REPEAT_S
            await turn()  # still talking to it a minute later
            down(False)
            await turn()
            down(True)
            await turn()  # down again after it had answered
            errors = [e for e in rig.events if e.kind == "error"]
            assert [e.args.get("notice") for e in errors] == [NOTICES[part], None, NOTICES[part], NOTICES[part]]
            assert {e.args.get("code") for e in errors} == {f"live_{part}", None}
            assert all(e.args["part"] == part for e in errors)

    asyncio.run(run())


def test_the_client_hears_which_part_does_not_answer_and_nothing_else():
    async def run():
        s = acting_session()
        emitted = []

        async def emit(kind, **data):
            emitted.append((kind, data))

        s.emit = emit
        body = "invalid api key sk-live-123 for 'my bank password is hunter2' at http://u:pw@10.0.0.5/v1"
        rig = Rig([httpx.Response(401, content=body.encode())], ScriptedSTT("my bank password is hunter2"))
        agent = LiveAgent(s, rig.backend, None, None)
        await agent.start()
        try:
            await rig.say()
            await wait_for(lambda: any(k == "error" for k, _ in emitted))
            errors = [d for k, d in emitted if k == "error"]
            assert errors == [{"code": "live_planner", "message": NOTICES["planner"]}]
            for secret in ("hunter2", "sk-live", "pw@", "10.0.0.5", "401"):
                assert secret not in errors[0]["message"]
            assert agent.metrics.errors and agent.metrics.errors[0].startswith("planner: ProviderError")
            # A hosted backend's error (no notice) only goes to the metrics, as before.
            await agent._on_event(LiveEvent("error", text="closed (1011)"))
            assert [d for k, d in emitted if k == "error"] == errors
        finally:
            await agent.close()

    asyncio.run(run())


def test_one_failed_voice_request_does_not_mute_the_next_reply():
    async def run():
        replies = [text_reply("First reply."), text_reply("Second reply.")]
        async with Rig(replies, ScriptedSTT("hello", "and again")) as rig:
            rig.voice_down = True
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert not any(e.kind == "audio_out" for e in rig.events)
            rig.voice_down = False
            mark = len(rig.events)
            await rig.say()
            await wait_for(lambda: "turn_complete" in rig.kinds(mark))
            assert any(e.kind == "audio_out" for e in rig.events[mark:])
            assert rig.spoken == ["Second reply."]

    asyncio.run(run())


# ------------------------------------------- the planner, asked in the pause


def visible(rig):
    """What the user or the history could have seen of a reply so far."""
    return [e.kind for e in rig.events if e.kind in ("transcript_in", "transcript_out", "audio_out", "tool_call")]


def test_the_planner_is_asked_in_the_pause_and_nothing_shows_before_the_turn_ends():
    async def run():
        stt = ScriptedSTT("open the settings please")
        async with Rig([text_reply("Opening the settings.")], stt, early=True) as rig:
            b = rig.backend
            await rig.feed(tone(0.6), paced=True)
            await rig.feed(silence(0.45), paced=True)  # the VAD waits 500 ms
            assert rig.asked == [True] and b._open
            await asyncio.sleep(0.05)  # its whole answer is in
            assert visible(rig) == [] and b.history == [] and rig.spoken == []
            await rig.feed(silence(0.25), paced=True)
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert rig.kinds() == ["activity on", "activity off", "transcript_in", "turn_complete"]
            assert visible(rig)[0] == "transcript_in" and rig.spoken == ["Opening the settings."]
            assert stt.calls == 1 and len(rig.requests) == 1
            assert b.early_counts == EarlyCounts(started=1, used=1, discarded=0)

    asyncio.run(run())


def test_a_turn_asked_early_ends_exactly_like_one_that_was_not():
    async def run(early):
        clock = Clock()
        replies = [
            tool_reply("call_1", "say", {"text": "Hello there."}),
            text_reply("Done."),
            text_reply("The screen is black."),
        ]
        stt = ScriptedSTT("say hello", "what is on the screen")
        async with Rig(replies, stt, clock=clock, early=early) as rig:
            await rig.backend.send_frame(Frame(jpeg(), 64, 40, 1.0))
            await rig.say(paced=True)
            await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
            await rig.backend.send_tool_result("call_1", "say", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            clock.t += 10  # the reply has played
            await rig.say(paced=True)
            await wait_for(lambda: rig.kinds().count("turn_complete") == 2)
            events = [(e.kind, e.text, e.final, e.call_id, e.name, e.args, e.active, e.audio) for e in rig.events]
            return events, rig.backend.history, rig.requests, rig.spoken, rig.asked, rig.backend.early_counts

    late, early = asyncio.run(run(False)), asyncio.run(run(True))
    assert early[:4] == late[:4]
    assert late[4] == [False, False, False] and early[4] == [True, False, True]
    assert early[5] == EarlyCounts(started=2, used=2, discarded=0)


def test_talking_on_after_the_pause_closes_the_early_request():
    async def run():
        first = Held()
        replies = [httpx.Response(200, stream=first), text_reply("Opening the settings.")]
        stt = ScriptedSTT("open the", "open the settings please")
        async with Rig(replies, stt, early=True) as rig:
            await rig.feed(tone(0.5), paced=True)
            await rig.feed(silence(0.35), paced=True)
            assert len(rig.requests) == 1 and not first.closed
            await rig.feed(tone(0.5), paced=True)  # they go on
            await wait_for(lambda: first.closed)
            await rig.feed(silence(0.7), paced=True)
            await wait_for(lambda: "turn_complete" in rig.kinds())
            asked = [r["messages"][-1]["content"] for r in rig.requests]
            assert asked == [
                [{"type": "text", "text": "open the"}],
                [{"type": "text", "text": "open the settings please"}],
            ]
            assert [e.text for e in rig.events if e.kind == "transcript_in"] == ["open the settings please"]
            assert rig.spoken == ["Opening the settings."]
            assert rig.backend.early_counts == EarlyCounts(started=2, used=1, discarded=1)

    asyncio.run(run())


@pytest.mark.parametrize("late", [False, True])
def test_a_newer_frame_keeps_the_early_request_with_the_frame_it_was_asked_with(late):
    async def run():
        clock = Clock()
        replies = [text_reply("Opening the settings."), text_reply("Opening the settings.")]
        async with Rig(replies, ScriptedSTT("open the settings please"), clock=clock, early=True) as rig:
            b = rig.backend
            asked = Frame(jpeg(), 64, 40, 1.0)
            await b.send_frame(asked)
            await rig.feed(tone(0.6), paced=True)
            await rig.feed(silence(0.35), paced=True)
            assert len(rig.requests) == 1
            if late:
                clock.t += 0.3  # asked longer ago than a frame is worth
            await b.send_frame(Frame(jpeg("white"), 64, 40, 2.0))  # a video, a page loading
            await rig.feed(silence(0.35), paced=True)
            await wait_for(lambda: "turn_complete" in rig.kinds())
            seen = [p["image_url"]["url"] for p in b.history[0]["content"] if p["type"] == "image_url"]
            sent = [
                p["image_url"]["url"] for p in rig.requests[-1]["messages"][-1]["content"] if p["type"] == "image_url"
            ]
            assert seen == sent  # the history holds the frame the planner saw
            if late:
                assert len(rig.requests) == 2 and b.early_counts == EarlyCounts(started=1, used=0, discarded=1)
                assert seen == [b.frame.data_url()]
            else:
                assert len(rig.requests) == 1 and b.early_counts == EarlyCounts(started=1, used=1, discarded=0)
                assert seen == [asked.data_url()]

    asyncio.run(run())


@pytest.mark.parametrize("then", ["a confirmation", "a stop over speech", "an echo"])
def test_an_early_request_is_closed_when_the_turn_is_not_a_request(then):
    async def run():
        held = Held()
        heard = {"a confirmation": "go ahead", "a stop over speech": "stop", "an echo": "the window is open now"}[then]
        async with Rig([httpx.Response(200, stream=held)], ScriptedSTT(heard), early=True) as rig:
            b = rig.backend
            answers = []
            await rig.feed(tone(0.6), paced=True)
            await rig.feed(silence(0.4), paced=True)
            assert len(rig.requests) == 1
            # In what is left of the pause, a question is asked or the voice speaks.
            if then == "a confirmation":
                b.ask_by_voice("c_1", "press enter", answers.append)
            else:
                b._speak("The window is open now.")
            await rig.feed(silence(0.3), paced=True)
            await rig.settle()
            await wait_for(lambda: held.closed)
            assert len(rig.requests) == 1 and b.history == [] and not b.replying()
            assert not any(e.kind in ("transcript_out", "tool_call") for e in rig.events)
            assert b.early_counts == EarlyCounts(started=1, used=0, discarded=1)
            assert answers == ([True] if then == "a confirmation" else [])

    asyncio.run(run())


def test_no_early_request_while_a_reply_is_out_or_a_confirmation_waits():
    async def run():
        replies = [text_reply("The screen is black and empty."), text_reply("Ok.")]
        stt = ScriptedSTT("what is on the screen", "open the settings please", "yes")
        async with Rig(replies, stt, seconds_per_sentence=5.0, early=True) as rig:
            b = rig.backend
            await rig.say(paced=True)
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert rig.asked == [True]
            await rig.say(paced=True)  # over the voice: asked only once it is a turn
            await wait_for(lambda: rig.kinds().count("turn_complete") == 2)
            assert rig.asked == [True, False]
            b._play_end = 0.0  # its voice is done
            answers = []
            b._confirm = ("c_1", answers.append)
            await rig.say(paced=True)
            assert answers == [True] and len(rig.requests) == 2
            assert b.early_counts == EarlyCounts(started=1, used=1, discarded=0)

    asyncio.run(run())


def test_what_the_loudness_gate_turns_away_is_not_transcribed_early():
    async def run():
        clock = Clock()
        stt = ScriptedSTT("what is on the screen")
        async with Rig([text_reply("It is black.")], stt, clock=clock, early=True) as rig:
            await rig.say(paced=True)
            await wait_for(lambda: "turn_complete" in rig.kinds())
            clock.t += 10
            calls = stt.calls
            await rig.say(amp=0.01, paced=True)  # someone across the room
            assert stt.calls == calls and len(rig.requests) == 1

    asyncio.run(run())


# ------------------------------------------------------------- review round 2


def test_a_yes_said_as_a_click_settled_the_confirmation_is_no_new_turn():
    async def run():
        clock = Clock()
        async with confirm_rig("yes", "open the settings please") as rig:
            rig.clock = rig.backend.clock = clock
            b = rig.backend
            await rig.say()
            await wait_for(lambda: any(e.kind == "tool_call" for e in rig.events))
            answers = []
            b.ask_by_voice("c_1", 'press enter (button "Send")', answers.append)
            await wait_for(lambda: len(rig.spoken) >= 1)
            b.confirm_settled("c_1")  # Approve clicked in the app; the user also says yes
            mark = len(rig.events)
            await rig.say()
            assert rig.kinds(mark) == ["activity on", "activity off"]
            assert answers == [] and len(rig.requests) == 1 and b.replying()
            await b.send_tool_result("call_1", "act", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert "tool_cancel" not in rig.kinds()
            clock.t += 5  # long after it: a turn again
            await rig.say()
            await wait_for(lambda: len(rig.requests) == 3)

    asyncio.run(run())


class Trickle(httpx.AsyncByteStream):
    """A voice server that streams its sound in small pieces as it makes it."""

    async def __aiter__(self):
        while True:
            await asyncio.sleep(0)
            yield b"\x10\x00" * 1440


@pytest.mark.parametrize("voice", ["the reply's", "a spoken aside"])
def test_no_sound_of_what_was_cut_comes_after_interrupted(voice):
    async def run():
        replies = [
            text_reply("Let me look at it. One moment.") + tool_reply("call_1", "act", {"lines": ["wait 300"]}),
            text_reply("Sure."),
        ]
        stt = ScriptedSTT("what is on the screen", "open the settings")
        async with Rig(replies, stt) as rig:
            b = rig.backend
            b.tts._client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda r: httpx.Response(200, stream=Trickle()))
            )
            if voice == "the reply's":
                await rig.say()
            else:
                stt.texts.pop(0)
                b._speak("Give me a moment while I look at the screen.")
            await wait_for(lambda: any(e.kind == "audio_out" for e in rig.events))
            mark = len(rig.events)
            await rig.say()  # a real turn while that voice is still being made
            await wait_for(lambda: "transcript_in" in [e.kind for e in rig.events[mark:]])
            kinds = [e.kind for e in rig.events[mark:]]
            after = kinds[kinds.index("interrupted") : kinds.index("transcript_in")]
            assert "audio_out" not in after
            assert not b._voices

    asyncio.run(run())


class SlowSTT(ScriptedSTT):
    async def transcribe(self, pcm, rate):
        await asyncio.sleep(0.2)
        return await super().transcribe(pcm, rate)


def test_a_note_that_starts_a_reply_during_the_transcription_makes_no_second_turn():
    async def run():
        replies = [httpx.Response(200, stream=Held()), text_reply("Opening the settings.")]
        async with Rig(replies, SlowSTT("open the settings please")) as rig:
            b = rig.backend
            await rig.feed(tone(0.5))
            await rig.feed(silence(0.7))  # the turn ends; its transcription takes 200 ms
            await asyncio.sleep(0.05)
            await b.send_text("[Freefall note] Delegated task #1 ended (done): ok")
            note = b._turn
            await wait_for(lambda: b._turn is not note)
            assert note.done()  # one turn at a time: the user's
            await wait_for(lambda: "turn_complete" in rig.kinds())
            assert [m["content"][-1]["text"] for m in b.history if m["role"] == "user"] == [
                "[Freefall note] Delegated task #1 ended (done): ok",
                "open the settings please",
            ]

    asyncio.run(run())


@pytest.mark.parametrize("then", ["open the settings", "stop"])
def test_a_note_that_waits_behind_the_reply_survives_talking_over_it(then):
    async def run():
        note = "[Freefall note] Delegated task #1 ended (done): saved the file"
        replies = [httpx.Response(200, stream=Held()), text_reply("Opening it."), text_reply("Saved.")]
        async with Rig(replies, ScriptedSTT("what is on the screen", then, "and now")) as rig:
            b = rig.backend
            await rig.say()
            await wait_for(lambda: len(rig.requests) == 1)  # the reply is still being written
            await b.send_text(note)
            assert b.notes == [note]
            await rig.say()  # the user talks over the reply
            if then == "stop":
                assert b.notes == [note] and len(rig.requests) == 1  # it stays queued
                await rig.say()
            await wait_for(lambda: rig.kinds().count("turn_complete") == 2)
            asked = [m["content"][-1]["text"] for m in rig.requests[-1]["messages"] if m["role"] == "user"]
            assert asked[-1] == note and not b.notes

    asyncio.run(run())


def test_a_typed_password_is_never_spoken(monkeypatch):
    async def run():
        s, emitted, start = gate_session(monkeypatch)
        try:
            gate, spoken = await start()
            cmd = parse_line('type "hunter2secret"')
            v = await gate.assess(cmd, targets=[{"role": "field", "title": "Password"}])
            assert v.action == "confirm"
            t = asyncio.create_task(gate.finalize(cmd, v))
            await wait_for(lambda: s.pending)
            question = next(d["text"] for k, d in emitted if k == "live.transcript")
            await wait_for(lambda: question in spoken)
            assert question == "I need your permission to type 13 characters into field Password. Should I proceed?"
            assert not any("hunter2" in said for said in spoken)
            card = next(d["summary"] for k, d in emitted if k == "confirm.request")
            assert card.startswith('type "hunter2secret"')  # the card shows the line as before
            t.cancel()
            with pytest.raises(asyncio.CancelledError):
                await t
        finally:
            await s.close()

    asyncio.run(run())


def test_quoted_text_is_never_read_out():
    from freefall.live.local import confirm_question
    from freefall.server.dispatch import spoken_summary

    for summary in ('type "hunter2secret"', 'type #4 "hunter2secret" (field "PIN")', 'open "hunter2secret"'):
        assert "hunter2" not in confirm_question(summary), summary
    assert spoken_summary(parse_line('type "abc"')) == "type 3 characters"
    assert spoken_summary(parse_line("press enter"), 'button "Send"') == "press enter (button Send)"


def test_the_configs_max_tokens_gives_live_room_to_think():
    from types import SimpleNamespace

    from freefall.live import local

    be = local.LocalLiveBackend.__new__(local.LocalLiveBackend)
    assert local.MAX_TOKENS == 400
    for asked, used in ((600, 600), (2048, 2048), (100, 400), (0, 400)):
        cfg = SimpleNamespace(max_tokens=asked)
        assert max(local.MAX_TOKENS, int(getattr(cfg, "max_tokens", 0) or 0)) == used
    be.max_tokens, be.planner, be.system, be.history, be.tools = 2048, None, "", [], []
    be.planner = SimpleNamespace(model="m", think_off=False, reasoning_effort="low")
    p = be._payload()
    assert p["max_tokens"] == 2048 and p["reasoning_effort"] == "low"


def test_out_of_steps_the_user_still_hears_what_was_done():
    from freefall.live.local import LAST_STEP, MAX_TOOL_ROUNDS

    async def run():
        replies = [tool_reply(f"call_{i}", "say", {"text": ""}) for i in range(MAX_TOOL_ROUNDS)]
        replies.append(text_reply("I opened LinkedIn but did not find Ada's message yet."))
        async with Rig(replies, ScriptedSTT("read ada's message")) as rig:
            await rig.say()
            for i in range(MAX_TOOL_ROUNDS):
                await wait_for(lambda i=i: sum(e.kind == "tool_call" for e in rig.events) > i)
                await rig.backend.send_tool_result(f"call_{i}", "say", {"ok": True})
            await wait_for(lambda: "turn_complete" in rig.kinds())
            last = rig.requests[-1]
            assert len(rig.requests) == MAX_TOOL_ROUNDS + 1
            assert last["tool_choice"] == "none"
            assert last["messages"][-1]["content"][0]["text"] == LAST_STEP
            assert rig.spoken[-1] == "I opened LinkedIn but did not find Ada's message yet."

    asyncio.run(run())


def test_the_screen_is_looked_at_before_a_choice_over_the_list():
    import asyncio as aio

    from freefall.decide.base import Answer
    from freefall.live.resolve import Resolver
    from freefall.types import Frame

    tabs = [{"role": "tab", "title": "Ada just messaged you - Mail", "x": 10, "y": 5, "w": 200, "h": 30}]

    class Chooser:
        async def decide(self, questions):
            return [Answer(name="target", kind="choice", choice=questions[0].options[0], confidence=0.9)]

    class Grounder:
        name = "fake"

        async def locate(self, target, frame):
            return (897, 520)

    async def ax():
        return tabs

    r = Resolver(ax, Grounder(), lambda: Frame(b"", 1882, 1040, 0.0), chooser=Chooser())
    f = aio.run(r.find("Ada Lovelace conversation in the messaging panel", wait_s=0))
    assert (f.x, f.y, f.via) == (897, 520, "grounder:fake")
    r.grounder = None
    assert aio.run(r.find("Ada Lovelace conversation in the messaging panel", wait_s=0)).via == "ax+choice"
