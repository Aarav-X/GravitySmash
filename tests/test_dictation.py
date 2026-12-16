"""Opt-in dictation uses a separate recording and a single, gated write."""

import asyncio
import base64
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from freefall.audio.dictation import clean_dictation
from freefall.commands import parse_line
from freefall.config import Config
from freefall.server import session
from brain_host import as_brain_host
from test_protocol_spec import FakeWS, client_says, errors
from test_server import frame
from test_voice_e2e import pcm24

ID = "741748ff-92e5-438f-a3b0-b480a00de509"
SPEECH = b"\x40\x1f" * 720


@pytest.mark.parametrize(
    "raw,language,expected",
    [
        ("um, thanks for the update comma I'll send it tomorrow", "", "Thanks for the update, I'll send it tomorrow"),
        ("uh hello period how are you question mark fine exclamation point", "en", "Hello. How are you? Fine!"),
        (
            "umm... updates colon alpha comma beta new line next paragraph",
            "en-US",
            "Updates: alpha, beta\nNext paragraph",
        ),
        ("one new paragraph two", "en", "One\n\nTwo"),
        ("Hi, comma how are you? question mark", "en", "Hi, how are you?"),
        ("[Music] uh, um", "", ""),
        ("[Silence] iPhone users period macOS update", "en", "iPhone users. macOS update"),
        ("total (after tax) for [Q3]", "en", "Total (after tax) for [Q3]"),
        ("(coughs) ready new line", "en", "Ready\n"),
        ("réunion (vendredi)", "fr", "réunion (vendredi)"),
        ("humming command periods", "", "Humming command periods"),
        ("punto y coma, um comma", "es", "punto y coma, um comma"),
        ("déjà reçu\r\nmerci", "fr", "déjà reçu\nmerci"),
        ("أهلا بالعالم", "ar", "أهلا بالعالم"),
        ("hi\tthere\x1b\u202e!", "", "Hi there!"),
    ],
)
def test_cleanup(raw, language, expected):
    assert clean_dictation(raw, language) == expected


class Client(FakeWS):
    approve = True

    def events(self, kind):
        return [event["data"] for event in self.text if event["type"] == kind]

    async def send(self, msg):
        await super().send(msg)
        event = self.text[-1]
        assert not errors(event)
        data = event["data"]
        if event["type"] == "confirm.request" and self.approve is not None:
            await client_says(self.s, "confirm.reply", [], confirm_id=data["confirm_id"], approved=self.approve)
        elif event["type"] == "computer.commands":
            (cmd,) = data["cmds"]
            await client_says(
                self.s, "computer.command.results", [], results=[dict(cmd_id=cmd["cmd_id"], ok=True, at=0.2)]
            )

    async def escape(self):
        await client_says(self.s, "computer.input.nack", [], scope="escape", cmd_ids=[], released=[])

    async def dictate(self, audio=SPEECH):
        await client_says(self.s, "input.dictation", [], dictation_id=ID, pcm=base64.b64encode(audio).decode())
        if self.s.job:
            await asyncio.wait_for(self.s.job, 2)


@asynccontextmanager
async def connected(monkeypatch, text="hello", mode="background", language="", **options):
    as_brain_host(monkeypatch, "macos")

    def unexpected(*args, **kwargs):
        pytest.fail("dictation must not use the planner or a remote decider")

    monkeypatch.setattr(session, "get_provider", unexpected)
    monkeypatch.setattr(session, "get_decider", unexpected)
    monkeypatch.setattr(session.Session, "start", unexpected)
    stt = AsyncMock()
    stt.transcribe.return_value = text

    def recognize(spec, cfg):
        assert spec == "fake" and cfg.stt_language == language
        return stt

    monkeypatch.setattr(session, "make_stt", recognize)
    ws = Client()
    s = ws.s = session.Session(Config(provider="fake", stt="fake", decider="fake", stt_language=language), ws)
    try:
        await s.create(
            dict(
                mode=mode,
                modes=[mode],
                drive_consent=True,
                platform="macos",
                capabilities=["dictation"],
                target_app="FixtureApp",
            )
            | options
        )
        s.media(frame())
        await client_says(
            s,
            "client.state",
            [],
            held=[],
            frontmost_app="FixtureApp",
            pointer=dict(x=0, y=0),
            ax_focus=dict(role="AXTextField", title="Search"),
        )
        yield ws, stt.transcribe
    finally:
        await s.close()


@pytest.mark.parametrize("words,language,expected", [("stop", "en", "Stop"), ("um comma", "pt", "um comma")])
def test_voice_commands_are_literal_and_cleanup_respects_the_stt_language(monkeypatch, words, language, expected):
    async def run():
        async with connected(monkeypatch, words, language=language) as (ws, _):
            await ws.dictate(pcm24("en_stop"))
            assert ws.events("computer.commands")[0]["cmds"][0]["line"] == f'type "{expected}"'
            assert not ws.events("task.updated")

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["background", "drive", "dry-run"])
def test_one_literal_line_no_task_or_history(monkeypatch, mode):
    async def run():
        async with connected(monkeypatch, 'um, scroll down comma say "hello" to C:\\Docs', mode) as (ws, transcribe):
            assert ws.events("session.created")[0]["dictation"] is True
            audio = pcm24("en_open_type")
            await ws.dictate(audio)
            transcribe.assert_awaited_once_with(audio, 24000)
            (cmds,) = ws.events("computer.commands")
            (cmd,) = cmds["cmds"]
            assert cmd["dictation_id"] == ID and cmd["mode"] == mode
            assert parse_line(cmd["line"]).args["text"] == 'Scroll down, say "hello" to C:\\Docs'
            assert ws.events("computer.safety.finished")
            assert not ws.events("task.updated") and not ws.events("error")
            assert not ws.s.acted and not ws.s.action_times and not ws.s.current
            assert not ws.s._history and not ws.s.audio and not ws.s.pending

    asyncio.run(run())


@pytest.mark.parametrize("focus", [None, {}, {"role": "AXSecureTextField"}, {"role": "AXButton"}])
def test_ineligible_focus_refused_before_stt(monkeypatch, focus):
    async def run():
        async with connected(monkeypatch) as (ws, transcribe):
            ws.s.state["ax_focus"] = focus
            await ws.dictate()
            assert ws.events("error")[-1]["dictation_id"] == ID
            transcribe.assert_not_called()
            assert not ws.events("computer.commands")

    asyncio.run(run())


def test_no_recording_leaks_into_talk_or_live(monkeypatch):
    async def run():
        async with connected(monkeypatch) as (ws, transcribe):
            s = ws.s
            s.live = object()
            try:
                await ws.dictate()
            finally:
                s.live = None
            s.audio.extend(b"talk")
            await ws.dictate()
            assert s.audio == b"talk"
            s.audio.clear()
            s.acting = True
            await ws.dictate()
            s.acting = False
            s.state["frontmost_app"] = "Other"
            await ws.dictate()
            assert len(ws.events("error")) == 4
            transcribe.assert_not_called()
        async with connected(monkeypatch, mode="guide") as (ws, transcribe):
            await ws.dictate()
            assert not ws.events("computer.commands")
            transcribe.assert_not_called()

    asyncio.run(run())


def test_silence_noise_limits_and_stt_failure(monkeypatch):
    async def run():
        async with connected(monkeypatch, "[BLANK_AUDIO]") as (ws, transcribe):
            await ws.dictate(pcm24("silence"))
            transcribe.assert_not_called()
            await ws.dictate()
            transcribe.return_value = "a" * 2001
            await ws.dictate()
            transcribe.side_effect = ValueError("private speech service detail")
            await ws.dictate()
            assert not ws.events("computer.commands")
            assert len(ws.events("error")) == 4
            assert "private speech service detail" not in str(ws.text)
            assert ws.text[-1]["type"] == "error"  # no immediate idle label hiding the refusal

    asyncio.run(run())


def test_negotiation_and_recording_validation(monkeypatch):
    async def run():
        async with connected(monkeypatch, capabilities=[]) as (ws, transcribe):
            assert not ws.events("session.created")[0].get("dictation")
            with pytest.raises(ValueError):
                await ws.dictate()
            transcribe.assert_not_called()
        async with connected(monkeypatch) as (ws, transcribe):
            for bad in ["", None, "!!!!", "AQ==", "A" * 3840004]:
                with pytest.raises(ValueError):
                    await ws.s.start_dictation(ID, bad)
            for bad_id in [None, "wrong"]:
                with pytest.raises(ValueError):
                    await ws.s.start_dictation(bad_id, "AAAAAA==")
            assert not ws.s.audio and not ws.s.job
            transcribe.assert_not_called()

    asyncio.run(run())


def test_dictation_with_routines_enabled_stays_out_of_tasks(monkeypatch):
    async def run():
        async with connected(monkeypatch, "open notes", capabilities=["routines", "dictation"]) as (ws, _):
            (created,) = ws.events("session.created")
            assert created["routines"] is True and created["dictation"] is True
            await ws.dictate()
            (batch,) = ws.events("computer.commands")
            assert batch["cmds"][0]["line"] == 'type "Open notes"'
            assert not ws.events("task.updated") and not ws.s.acted

    asyncio.run(run())


def test_stop_discards_even_a_late_transcript(monkeypatch):
    async def run():
        async with connected(monkeypatch, "one new line two") as (ws, transcribe):
            s = ws.s
            entered = asyncio.Event()

            async def slow(*_):
                entered.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    return "late transcript"

            transcribe.side_effect = slow
            await s.start_dictation(ID, base64.b64encode(SPEECH).decode())
            await asyncio.wait_for(entered.wait(), 2)
            await s.start_dictation(ID, base64.b64encode(SPEECH).decode())
            assert len(ws.events("error")) == 1
            await asyncio.wait_for(ws.escape(), 2)
            assert s.job.done() and not s.pending and not ws.events("computer.commands")

    asyncio.run(run())


def test_stop_cancels_pending_confirmation(monkeypatch):
    async def run():
        async with connected(monkeypatch, "one new line two") as (ws, _):
            s = ws.s
            ws.approve = None
            await s.start_dictation(ID, base64.b64encode(SPEECH).decode())
            async with asyncio.timeout(2):
                while (await ws.queue.get())["type"] != "confirm.request":
                    pass
            await ws.escape()
            assert s.job.done() and not s.pending and not ws.events("computer.commands")
            assert not ws.events("task.updated")

    asyncio.run(run())


def test_focus_can_change_while_the_working_label_is_sent(monkeypatch):
    async def run():
        async with connected(monkeypatch) as (ws, _):
            label = ws.s.label

            async def change_focus(state, *args, **kwargs):
                await label(state, *args, **kwargs)
                if state == "Working":
                    ws.s.state["ax_focus"] = {"role": "AXSecureTextField"}

            monkeypatch.setattr(ws.s, "label", change_focus)
            await ws.dictate()
            assert not ws.events("computer.commands")
            assert ws.events("error")[-1]["dictation_id"] == ID

    asyncio.run(run())


def test_check_focus_again_after_approval(monkeypatch):
    async def run():
        async with connected(monkeypatch, "one new line two") as (ws, _):
            ws.approve = None
            s = ws.s
            await s.start_dictation(ID, base64.b64encode(SPEECH).decode())
            async with asyncio.timeout(2):
                while (event := await ws.queue.get())["type"] != "confirm.request":
                    pass
                s.state["ax_focus"] = {"role": "AXSecureTextField"}
                await client_says(s, "confirm.reply", [], confirm_id=event["data"]["confirm_id"], approved=True)
                await s.job
            assert not ws.events("computer.commands")
            assert ws.events("error")[-1]["dictation_id"] == ID

    asyncio.run(run())


@pytest.mark.parametrize("line_break", [" new line ", "\n", "\r\n", "\u2028", "\u2029", "\x03"])
def test_newline_must_ask_even_with_confirmations_off(monkeypatch, line_break):
    async def run():
        async with connected(monkeypatch, "one" + line_break + "two", confirmations=False) as (ws, _):
            ws.approve = False
            await ws.dictate()
            assert len(ws.events("confirm.request")) == 1
            assert not ws.events("computer.commands")
            assert ws.events("error")[-1]["dictation_id"] == ID

            ws.approve = True
            await ws.dictate()
            assert len(ws.events("confirm.request")) == 2
            assert ws.events("computer.commands")[0]["cmds"][0]["line"] == 'type "One\\nTwo"'
            assert not ws.s.confirmations

    asyncio.run(run())
