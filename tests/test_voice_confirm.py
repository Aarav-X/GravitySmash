"""#148: answer an active confirmation pill by voice, safely."""

import asyncio
import json
from io import BytesIO

import pytest
from brain_host import as_brain_host
from PIL import Image

from freefall.config import Config
from freefall.safety.gate import match_voice_confirmation
from freefall.server.session import HEADER, Session


PCM = b"\x00\x10\x00\xf0" * 24000  # 2 s of voiced audio at 24 kHz; well past heard_speech
# A Mac delete shortcut the gate always asks about; the session tests run as a
# Mac brain (brain_host.as_brain_host), on every runner.
DELETE = "press cmd+delete"


@pytest.fixture(autouse=True)
def _mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")


@pytest.mark.parametrize(
    "text",
    [
        "yes",
        "Yes!",
        "  yeah  ",
        "YEP.",
        "send it",
        "Send   it!",
        "do it",
        "approve",
        "confirm",
        "go ahead",
        "Go-ahead.",
        "proceed",
    ],
)
def test_voice_matcher_approvals(text):
    assert match_voice_confirmation(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "no",
        "No.",
        "nope",
        "cancel",
        "Cancel!",
        "stop",
        "don't",
        "don\u2019t",
        "dont",
        "abort",
        "never mind",
        "Never   Mind!",
        "nevermind",
    ],
)
def test_voice_matcher_rejections(text):
    assert match_voice_confirmation(text) is False


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "...",
        "uh",
        "uh maybe later",
        "yes please",
        "no thanks",
        "send",
        "yes no",
        "yes, no",
        "yes and send it",
        "please go ahead and send the email",
        "background noise",
        "[Music]",
        "maybe",
        "sure",
        "okay",
    ],
)
def test_voice_matcher_ignores_everything_else(text):
    assert match_voice_confirmation(text) is None


def test_voice_matcher_is_strict_about_mixed_and_long_phrases():
    for text in (
        "yes no",
        "no, yes",
        "yes and no",
        "yes send it now",
        "do not cancel",
        "never mind, yes",
        "don't no",
    ):
        assert match_voice_confirmation(text) is None, text
    assert match_voice_confirmation("yes!") is True
    assert match_voice_confirmation("  SEND   IT. ") is True


def test_voice_confirmations_config_and_env(monkeypatch, tmp_path):
    import freefall.config as config

    assert Config().voice_confirmations is True
    path = tmp_path / "config.toml"
    path.write_text("voice_confirmations = false\n", encoding="utf-8")
    assert config.load_config(path).voice_confirmations is False
    monkeypatch.setenv("FREEFALL_VOICE_CONFIRMATIONS", "true")
    assert config.load_config(path).voice_confirmations is True
    monkeypatch.setenv("FREEFALL_VOICE_CONFIRMATIONS", "false")
    assert config.load_config(path).voice_confirmations is False


def test_working_directory_config_cannot_disable_voice_confirmations(monkeypatch, tmp_path, capsys):
    import freefall.config as config

    assert "voice_confirmations" in config.CWD_CONFIG_UNTRUSTED
    monkeypatch.setattr(config, "CONFIG_PATHS", [config.CWD_CONFIG])
    monkeypatch.chdir(tmp_path)
    (tmp_path / "freefall.toml").write_text("voice_confirmations = false\n", encoding="utf-8")
    assert config.load_config().voice_confirmations is True
    assert "voice_confirmations" in capsys.readouterr().err


def test_only_the_owner_can_enable_voice_confirmations():
    async def run():
        s = Session(Config(voice_confirmations=False))
        try:
            await s.create({"modes": ["dry-run"], "voice_confirmations": True})
            assert s.voice_confirmations is False
        finally:
            await s.close()
        s = Session(Config(voice_confirmations=False))
        try:
            s.owner = True
            await s.create({"modes": ["dry-run"], "voice_confirmations": True})
            assert s.voice_confirmations is True
        finally:
            await s.close()
        s = Session(Config(voice_confirmations=True))
        try:
            await s.create({"modes": ["dry-run"], "voice_confirmations": False})
            assert s.voice_confirmations is False
        finally:
            await s.close()

    asyncio.run(run())


def frame(seq=17, color="white"):
    buf = BytesIO()
    Image.new("RGB", (128, 96), color).save(buf, "JPEG")
    return HEADER.pack(1, 0.5, seq) + buf.getvalue()


class Wire:
    """Minimal brain-side websocket double: records events and queues them."""

    def __init__(self):
        self.events = []
        self.queue = asyncio.Queue()

    async def send(self, msg):
        if isinstance(msg, str):
            event = json.loads(msg)
            self.events.append(event)
            await self.queue.put(event)


async def wait_for(ws, kind, timeout=3):
    async with asyncio.timeout(timeout):
        while True:
            event = await ws.queue.get()
            if event["type"] == kind:
                return event["data"]


async def open_session(phrase, *, voice_confirmations=True, mode="background"):
    ws = Wire()
    cfg = Config(provider="fake:demo", decider="fake", stt=f"fake:{phrase}", voice_confirmations=voice_confirmations)
    s = Session(cfg, ws)
    await s.create(
        {"mode": mode, "modes": ["dry-run", "background", "drive"], "drive_consent": True, "platform": "macos"}
    )
    s.media(frame())
    return ws, s


async def start_audio(s, pcm=PCM):
    await s.receive(HEADER.pack(2, 0.0, 1) + pcm)


async def end_audio(s):
    await s.receive(json.dumps({"type": "input.audio.end", "data": {}}))


async def speak(s, pcm=PCM):
    await start_audio(s, pcm)
    await end_audio(s)
    if s.transcription is not None:
        await asyncio.wait_for(s.transcription, 3)


async def reply_confirm(s, confirm_id, approved):
    await s.receive(
        json.dumps(
            {
                "type": "confirm.reply",
                "data": {"confirm_id": confirm_id, "approved": approved},
            }
        )
    )


async def ack_command(s, ws):
    command = (await wait_for(ws, "computer.commands"))["cmds"][0]
    await s.receive(
        json.dumps(
            {
                "type": "computer.command.results",
                "data": {"results": [dict(cmd_id=command["cmd_id"], at=1, ok=True, error="")]},
            }
        )
    )
    return command


class GatedSTT:
    """Fake STT held open until the test releases `gate`."""

    name = "fake:gated"

    def __init__(self, phrase, gate, started):
        self.phrase = phrase
        self.gate = gate
        self.started = started

    async def transcribe(self, pcm, rate):
        self.started.set()
        await self.gate.wait()
        return self.phrase


class CountingSTT:
    name = "fake:counting"

    def __init__(self, phrase):
        self.phrase = phrase
        self.calls = []

    async def transcribe(self, pcm, rate):
        self.calls.append(len(pcm))
        return self.phrase


def voiced(ms, rate=24000):
    return b"\x00\x10\x00\xf0" * (rate * ms // 1000 // 2)


def quiet(ms, rate=24000):
    return b"\x00\x00" * (rate * ms // 1000)


def monkeypatch_gated_stt(monkeypatch, phrase):
    gate = asyncio.Event()
    started = asyncio.Event()
    monkeypatch.setattr(
        "freefall.server.session.make_stt",
        lambda *a, **kw: GatedSTT(phrase, gate, started),
    )
    return gate, started


@pytest.mark.parametrize("phrase", ["yes", "send it"])
def test_spoken_approval_confirms_the_visible_action(phrase):
    async def run():
        ws, s = await open_session(phrase)
        try:
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            assert s.pending_confirm == c1 == s.active_confirmation()
            await start_audio(s)
            assert s.audio_confirm_id == c1
            await end_audio(s)
            assert s.audio_confirm_id is None
            command = await ack_command(s, ws)
            assert command["line"] == DELETE
            result = await asyncio.wait_for(work, 3)
            assert "(ok)" in result[-1] and "denied" not in result[-1]
            assert s.pending_confirm is None
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("phrase", ["no", "cancel"])
def test_spoken_rejection_cancels_the_visible_action(phrase):
    async def run():
        ws, s = await open_session(phrase)
        try:
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            assert s.pending_confirm == c1
            await start_audio(s)
            assert s.audio_confirm_id == c1
            await end_audio(s)
            assert s.audio_confirm_id is None
            result = await asyncio.wait_for(work, 3)
            assert "denied" in result[-1]
            assert s.pending_confirm is None
            assert not any(e["type"] == "computer.commands" for e in ws.events)
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("phrase", ["uh maybe later", "maybe", "yes please"])
def test_unclear_speech_does_nothing_and_lets_countdown_default_to_no(phrase):
    async def run():
        ws, s = await open_session(phrase)
        try:
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            await speak(s)
            await asyncio.sleep(0.02)
            assert not work.done()
            assert s.pending_confirm == c1 and s.active_confirmation() == c1
            assert not any(e["type"] == "computer.commands" for e in ws.events)
            # What the client sends when the countdown reaches zero.
            await reply_confirm(s, c1, False)
            result = await asyncio.wait_for(work, 3)
            assert "denied" in result[-1]
            assert not any(e["type"] == "computer.commands" for e in ws.events)
        finally:
            await s.close()

    asyncio.run(run())


def test_audio_end_routes_spoken_yes_through_the_confirmation():
    async def run():
        ws, s = await open_session("yes")
        try:
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            await start_audio(s)
            assert s.audio_confirm_id == c1
            await end_audio(s)
            command = await ack_command(s, ws)
            assert command["line"] == DELETE
            result = await asyncio.wait_for(work, 3)
            assert "(ok)" in result[-1] and "denied" not in result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_spoken_yes_without_a_visible_confirmation_does_not_preapprove():
    async def run():
        ws, s = await open_session("yes", mode="dry-run")
        try:
            await speak(s)
            assert s.current is not None  # normal task flow
            assert s.pending_confirm is None
            await s.stop()
            ws.events.clear()

            s.mode, s.fresh_after = "background", None
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            await asyncio.sleep(0.02)
            assert s.pending_confirm == c1 and not work.done()
            assert not any(e["type"] == "computer.commands" for e in ws.events)
            await reply_confirm(s, c1, False)
            result = await asyncio.wait_for(work, 3)
            assert "denied" in result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_voice_confirmations_off_ignores_spoken_yes():
    async def run():
        ws, s = await open_session("yes", voice_confirmations=False)
        try:
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            await speak(s)
            await asyncio.sleep(0.02)
            assert not work.done()
            assert s.pending_confirm == c1
            assert not any(e["type"] == "computer.commands" for e in ws.events)
            await reply_confirm(s, c1, False)
            result = await asyncio.wait_for(work, 3)
            assert "denied" in result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_spoken_yes_cannot_approve_a_confirmation_that_replaced_the_one_on_screen(monkeypatch):
    """A yes said for confirmation A must never approve a later confirmation B."""
    gate, started = monkeypatch_gated_stt(monkeypatch, "yes")

    async def run():
        ws, s = await open_session("yes")
        try:
            first = asyncio.create_task(s.call("act", lines=[DELETE]))
            q1 = await wait_for(ws, "confirm.request")
            c1 = q1["confirm_id"]
            assert s.pending_confirm == c1 == s.active_confirmation()

            # The user starts saying "yes" while c1 is on screen.
            await start_audio(s)
            assert s.audio_confirm_id == c1
            await end_audio(s)
            await asyncio.wait_for(started.wait(), 3)
            assert s.audio_confirm_id is None  # handed to the in-flight transcription

            # c1 resolves and a second cmd+delete raises a different confirmation
            # c2 before speech-to-text returns.
            await reply_confirm(s, c1, False)
            first_result = await asyncio.wait_for(first, 3)
            assert "denied" in first_result[-1]
            assert s.pending_confirm is None

            second = asyncio.create_task(s.call("act", lines=[DELETE]))
            q2 = await wait_for(ws, "confirm.request")
            c2 = q2["confirm_id"]
            assert c2 != c1 and s.pending_confirm == c2 == s.active_confirmation()
            mark = len(ws.events)

            gate.set()
            await asyncio.wait_for(s.transcription, 3)
            await asyncio.sleep(0.02)

            # The stale "yes" is dropped whole: c2 stays pending, nothing runs
            # and no new task is started from the answer.
            assert s.pending_confirm == c2 and s.active_confirmation() == c2
            assert not s.pending[c2].done() and not second.done()
            assert not any(e["type"] == "computer.commands" for e in ws.events[mark:])
            assert s.tasks.list() == [] and s.current is None

            await reply_confirm(s, c2, False)
            second_result = await asyncio.wait_for(second, 3)
            assert "denied" in second_result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_spoken_yes_is_dropped_when_its_confirmation_resolved_before_stt_returns(monkeypatch):
    """A yes said for a confirmation that timed out or was cancelled is dropped."""
    gate, started = monkeypatch_gated_stt(monkeypatch, "yes")

    async def run():
        ws, s = await open_session("yes")
        try:
            first = asyncio.create_task(s.call("act", lines=[DELETE]))
            q1 = await wait_for(ws, "confirm.request")
            c1 = q1["confirm_id"]

            await start_audio(s)
            assert s.audio_confirm_id == c1
            await end_audio(s)
            await asyncio.wait_for(started.wait(), 3)

            # The confirmation times out/cancels while the utterance is still
            # being transcribed.
            await reply_confirm(s, c1, False)
            first_result = await asyncio.wait_for(first, 3)
            assert "denied" in first_result[-1]
            assert s.pending_confirm is None and s.active_confirmation() is None

            gate.set()
            await asyncio.wait_for(s.transcription, 3)
            await asyncio.sleep(0.02)

            # Dropped: no task is created from "yes" and nothing runs.
            assert s.pending_confirm is None
            assert s.tasks.list() == [] and s.current is None
            assert not any(e["type"] == "computer.commands" for e in ws.events)
            assert not any(e["type"] == "error" for e in ws.events)
        finally:
            await s.close()

    asyncio.run(run())


def test_early_transcription_never_approves_a_confirmation_that_changed(monkeypatch):
    """Early STT runs before release, but the answer still belongs to the confirmation at speech start."""
    stt = CountingSTT("yes")
    monkeypatch.setattr("freefall.server.session.make_stt", lambda *a, **kw: stt)

    async def run():
        ws, s = await open_session("yes")
        try:
            s.cfg.stt_early = "on"
            first = asyncio.create_task(s.call("act", lines=[DELETE]))
            q1 = await wait_for(ws, "confirm.request")
            c1 = q1["confirm_id"]

            seq = 1
            for chunk in (voiced(600), quiet(400)):
                for i in range(0, len(chunk), 960):
                    await s.receive(HEADER.pack(2, 0.0, seq) + chunk[i : i + 960])
                    seq += 1
            for _ in range(100):
                if s.early is not None and s.early._task is not None and s.early._task.done():
                    break
                await asyncio.sleep(0.01)
            assert len(stt.calls) == 1  # transcribed early, before release
            assert s.audio_confirm_id == c1

            # The confirmation on screen changes before the keys are released.
            await reply_confirm(s, c1, False)
            first_result = await asyncio.wait_for(first, 3)
            assert "denied" in first_result[-1]
            second = asyncio.create_task(s.call("act", lines=[DELETE]))
            q2 = await wait_for(ws, "confirm.request")
            c2 = q2["confirm_id"]
            assert c2 != c1 and s.pending_confirm == c2
            mark = len(ws.events)

            await end_audio(s)
            await asyncio.wait_for(s.transcription, 3)
            await asyncio.sleep(0.02)

            # The early transcript is dropped instead of approving c2 or starting a task.
            assert s.pending_confirm == c2 and s.active_confirmation() == c2
            assert not s.pending[c2].done() and not second.done()
            assert not any(e["type"] == "computer.commands" for e in ws.events[mark:])
            assert s.tasks.list() == [] and s.current is None
            assert len(stt.calls) == 1  # early transcript used, not re-transcribed

            await reply_confirm(s, c2, False)
            second_result = await asyncio.wait_for(second, 3)
            assert "denied" in second_result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_spoken_yes_cannot_approve_a_confirmation_that_appeared_after_speech_started(monkeypatch):
    """No confirmation was visible when speech started; a later one must not be approved."""
    gate, started = monkeypatch_gated_stt(monkeypatch, "yes")

    async def run():
        ws, s = await open_session("yes")
        try:
            # The user starts saying "yes" with no confirmation on screen.
            await start_audio(s)
            assert s.audio_confirm_id is None
            await end_audio(s)
            await asyncio.wait_for(started.wait(), 3)

            # A confirmation appears while speech-to-text is still in flight.
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            assert s.pending_confirm == c1 == s.active_confirmation()
            mark = len(ws.events)

            gate.set()
            await asyncio.wait_for(s.transcription, 3)
            await asyncio.sleep(0.02)

            # The earlier "yes" cannot approve (or disturb) the new confirmation.
            assert s.pending_confirm == c1 and s.active_confirmation() == c1
            assert not s.pending[c1].done() and not work.done()
            assert not any(e["type"] == "computer.commands" for e in ws.events[mark:])
            assert s.tasks.list() == [] and s.current is None

            await reply_confirm(s, c1, False)
            result = await asyncio.wait_for(work, 3)
            assert "denied" in result[-1]
        finally:
            await s.close()

    asyncio.run(run())


def test_question_mark_utterances_do_not_approve():
    assert match_voice_confirmation("yes?") is None
    assert match_voice_confirmation("Send it?") is None
    assert match_voice_confirmation("go ahead?") is None


def test_spoken_stop_still_stops_during_confirmation():
    async def run():
        ws, s = await open_session("stop it", voice_confirmations=False)
        try:
            stopped = []
            orig_stop = s.stop

            async def record_stop(notify=True):
                stopped.append(notify)
                await orig_stop(notify)

            s.stop = record_stop
            work = asyncio.create_task(s.call("act", lines=[DELETE]))
            q = await wait_for(ws, "confirm.request")
            c1 = q["confirm_id"]
            assert s.active_confirmation() == c1

            await start_audio(s)
            await end_audio(s)
            await asyncio.wait_for(s.transcription, 3)
            assert stopped == [True]
            with pytest.raises(ValueError, match="interrupted"):
                await asyncio.wait_for(work, 3)
        finally:
            await s.close()

    asyncio.run(run())


def test_explicit_target_listen_preserves_next_recording_snapshot():
    async def run():
        ws, s = await open_session("yes")
        try:
            s.audio_confirm_id = "next-confirm"
            await s.listen(PCM, target_confirm_id="old-confirm")
            assert s.audio_confirm_id == "next-confirm"
        finally:
            await s.close()

    asyncio.run(run())
