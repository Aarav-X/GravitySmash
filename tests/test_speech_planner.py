import asyncio
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.decide import Answer
from freefall.server.session import HEADER, LiveStartError, Session


def configured(monkeypatch):
    monkeypatch.setenv("FREEFALL_LIVE_WAKE_WORD", "A+B")
    monkeypatch.setenv("REMOTE_STT_API_KEY", "speech-test")
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "vision-test")
    monkeypatch.setenv("FREEFALL_REMOTE_STT_BASE_URL", "https://example.org/stt/v1")
    monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "https://example.org/v1")
    return Session(Config(provider="openai-compatible:vision", stt="remote-stt:whisper", decider="local"))


def test_speech_requires_wake_word_and_uses_normal_session(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        assert live.stt._key == "speech-test"
        assert live.stt.base_url == "https://example.org/stt/v1"
        live.stt.transcribe = AsyncMock(side_effect=["AAAB, música de fundo", "A+B, abra o arquivo", "A+B, pare"])
        silence = bytes(48000)
        live.feed_audio(silence)
        assert live.pending is None
        for i in range(3):
            live.feed_audio(b"\x00\x40" * 12000 + silence)
            await live.pending
            assert s.start.await_count == min(i, 1)
        s.start.assert_awaited_once_with("abra o arquivo", user=True)
        assert s.status == "Paused"
        await s.close()

    asyncio.run(run())


def test_stop_discards_inflight_request(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        live.stt.transcribe = AsyncMock(side_effect=lambda *_: "A+B, clique")
        live.feed_audio(b"\x00\x40" * 12000 + bytes(48000))
        await s.live_stop()
        assert live.pending.cancelled()
        s.start.assert_not_awaited()
        await s.close()

    asyncio.run(run())


def test_live_refuses_local_voice_or_missing_endpoint(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        monkeypatch.delenv("FREEFALL_REMOTE_STT_BASE_URL")
        with pytest.raises(LiveStartError):
            await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        s.cfg.stt = "whisper:turbo"
        with pytest.raises(ValueError, match="voice stays"):
            await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        assert s.live is None
        await s.close()

    asyncio.run(run())


def test_wake_alone_never_authorizes_a_later_utterance(monkeypatch, caplog):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        s.emit = AsyncMock()
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        speech = [
            "a+b!",
            "stop",
            "open the private file",
            "A+B, private conversation",
            "A+B, open",
            "A+B, open the file…",
        ]
        live.stt.transcribe = AsyncMock(side_effect=speech)
        s.emit.reset_mock()
        for _ in speech:
            await live._turn(b"")
        s.start.assert_not_awaited()
        s.emit.assert_not_awaited()
        assert not live.voice.events
        assert all(line not in caplog.text for line in speech)
        await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("addressed, complete", [(0.1, 1), (1, 0.1), (1, None), (None, 1), (1, float("nan"))])
def test_both_existing_voice_checks_must_pass(monkeypatch, addressed, complete):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        s.emit = AsyncMock()
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        live.stt.transcribe = AsyncMock(return_value="A+B, open the file")
        answers = [
            Answer(name, "predicate", probability=score)
            for name, score in (("addressed_to_agent", addressed), ("intent_complete", complete))
            if score is not None
        ]
        check = live.voice.decider.decide = AsyncMock(side_effect=[answers, TimeoutError()])
        s.emit.reset_mock()
        await live._turn(b"")
        await live._turn(b"")
        assert [q.name for q in check.await_args.args[0]] == ["addressed_to_agent", "intent_complete"]
        assert check.await_args.kwargs["text"] == "open the file"
        s.start.assert_not_awaited()
        s.emit.assert_not_awaited()
        await s.close()

    asyncio.run(run())


def test_consent_is_bound_to_the_actual_speech_server(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        for url in [None, "https://other.example/v1", "https://example.org/different"]:
            with pytest.raises(LiveStartError):
                await s.live_start("speech-planner", speech_url=url)
            assert s.live is None
        await s.close()

    asyncio.run(run())


def test_escape_discards_live_audio_including_late_packets(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        await s.receive(
            '{"type":"live.start","data":{"provider":"speech-planner","speech_url":"https://example.org/stt/v1"}}'
        )
        live = s.live
        packet = HEADER.pack(4, 0, 1) + b"\x00\x40" * 4800
        await s.receive(packet)
        assert live.vad._buf and not s.audio
        await s.receive('{"type":"computer.input.nack","data":{"scope":"escape"}}')
        assert s.live is None and not live.vad._buf and not live.vad._pre
        await s.receive(packet)
        assert not s.audio
        await s.close()

    asyncio.run(run())


def test_live_supports_different_keyless_local_servers(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY")
        monkeypatch.delenv("REMOTE_STT_API_KEY")
        monkeypatch.setenv("FREEFALL_OPENAI_COMPATIBLE_BASE_URL", "http://127.0.0.1:8000/v1")
        monkeypatch.setenv("FREEFALL_REMOTE_STT_BASE_URL", "http://localhost:9400/voice")
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        assert s.live.stt.base_url == "http://localhost:9400/voice"
        assert s.live.stt._key is None
        assert s.live.stt.model == "whisper"
        await s.close()

    asyncio.run(run())


def test_inactivity_only_resets_for_addressed_requests(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        s.emit = AsyncMock()
        now = 0
        s.clock.now = lambda: now
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        live.stt.transcribe = AsyncMock(side_effect=["A+B, open the report", "background speech"])
        now = 300
        await live._turn(b"")
        assert live.deadline == 900
        now = 899
        await live._turn(b"")
        assert live.deadline == 900
        now = 900
        await asyncio.wait_for(live.timer, timeout=1)
        assert s.live is None
        s.emit.assert_awaited_with(
            "live.state", on=False, provider="speech-planner", error="Live stopped after 10 minutes without a request."
        )
        assert "background speech" not in str(s.emit.await_args_list)
        s.start.assert_awaited_once_with("open the report", user=True)
        await s.close()

    asyncio.run(run())


def test_stop_cancels_slow_transcription_even_if_it_returns_text(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        s.start = AsyncMock()
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        started = asyncio.Event()

        async def slow(*args):
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return "A+B, open the report"

        live.stt.transcribe = slow
        live.feed_audio(b"\x00\x40" * 12000 + bytes(48000))
        await asyncio.wait_for(started.wait(), timeout=1)
        await s.stop()
        await live.pending
        s.start.assert_not_awaited()
        await s.close()
        assert live.timer.cancelled()

    asyncio.run(run())


def test_speech_requires_explicit_opt_in_and_respects_frame_guard(monkeypatch):
    async def run():
        s = configured(monkeypatch)
        s.cfg.live_provider = "speech-planner"
        with pytest.raises(LiveStartError):
            await s.live_start()
        assert s.live is None
        await s.live_start("speech-planner", speech_url=s.cfg.base_url("remote-stt"))
        live = s.live
        live.stt.transcribe = AsyncMock()
        s.guard_tripped = lambda: True
        live.feed_audio(b"\x00\x40" * 12000 + bytes(48000))
        assert live.pending is None
        live.stt.transcribe.assert_not_awaited()
        await s.close()

    asyncio.run(run())
