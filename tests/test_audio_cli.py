import array
import asyncio
import json
import math

import pytest

from freefall.audio import EnergyVAD, FakeSTT, VoicePipeline, read_wav, write_wav
from freefall.audio.sources import resample, wav_chunks
from freefall.cli import build_parser, main
from freefall.decide.fake import FakeDecider

RATE = 16000


def tone(seconds, amp=8000, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def test_vad_finds_one_utterance():
    vad = EnergyVAD(rate=RATE)
    pcm = silence(0.5) + tone(1.0) + silence(1.0)
    events = []
    step = RATE * 30 // 1000 * 2
    for i in range(0, len(pcm), step):
        events += vad.feed(pcm[i : i + step])
    kinds = [e.kind for e in events if e.kind != "speech"]
    assert kinds == ["start", "end"]
    end = [e for e in events if e.kind == "end"][0]
    assert 0.9 < len(end.pcm) / 2 / RATE < 2.0


def test_vad_wav_hangover_uses_actual_samples(tmp_path):
    rate = 22050
    chunk = rate * 30 // 1000  # 661 samples, slightly less than 30 ms
    path = tmp_path / "speech.wav"
    write_wav(path, b"\x00\x20" * (4 * chunk) + bytes(2 * 17 * chunk), rate)
    vad = EnergyVAD(rate=rate)

    async def boundaries():
        events = []
        async for pcm, _ in wav_chunks(path, realtime=False):
            events.extend((e.kind, e.t) for e in vad.feed(pcm) if e.kind != "speech")
        return events

    # Three chunks fall short of 90 ms, but 17 silent chunks exceed 500 ms.
    assert asyncio.run(boundaries()) == [("start", 4 * chunk / rate), ("end", 21 * chunk / rate)]


def test_vad_counts_partial_milliseconds_at_thresholds():
    rate = 44100
    vad = EnergyVAD(rate=rate)
    voiced = b"\x00\x20"
    assert not vad.feed(voiced * 3968)  # One sample short of 90 ms.
    start, = vad.feed(voiced)
    assert (start.kind, start.t) == ("start", 0.09)
    speech, = vad.feed(bytes(2 * 22049))  # One sample short of 500 ms.
    assert speech.kind == "speech"
    assert [(e.kind, e.t) for e in vad.feed(bytes(2))] == [("speech", 0.59), ("end", 0.59)]


def test_vad_flush_timestamp_includes_idle_samples():
    vad = EnergyVAD(rate=RATE)
    for _ in range(1000):
        vad.feed(bytes(2 * 17))
    vad.feed(tone(0.09))
    end, = vad.flush()
    assert end.t == (17000 + 1440) / RATE


def test_wav_roundtrip_and_resample(tmp_path):
    path = tmp_path / "a.wav"
    write_wav(path, tone(0.2), RATE)
    pcm, rate = read_wav(path)
    assert rate == RATE and len(pcm) == len(tone(0.2))
    assert abs(len(resample(pcm, RATE, 24000)) / 2 - 0.2 * 24000) <= 2


def test_voice_pipeline_acts_before_utterance_ends(tmp_path):
    path = tmp_path / "speech.wav"
    write_wav(path, silence(0.3) + tone(2.5) + silence(0.8), RATE)
    intents, finals = [], []
    pipe = VoicePipeline(
        FakeSTT("search for jev in the browser please"),
        FakeDecider({"addressed_to_agent": 0.95, "intent_complete": 0.9}),
        partial_every_s=0.3,
        on_intent=intents.append,
        on_final=finals.append,
    )
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=True, chunk_ms=30)))
    intent = [e for e in events if e.kind == "intent"]
    final = [e for e in events if e.kind == "final"]
    assert intent and final
    assert intent[0].t < final[0].t  # started acting before the final transcript
    assert intents[0] != finals[0]  # the intent came from a partial
    assert finals == ["search for jev in the browser please"]


def test_voice_pipeline_ignores_background_talk(tmp_path):
    path = tmp_path / "talk.wav"
    write_wav(path, tone(0.8) + silence(0.8), RATE)
    intents = []
    pipe = VoicePipeline(FakeSTT("yeah see you tomorrow"), FakeDecider({"addressed_to_agent": 0.1}), on_intent=intents.append)
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert intents == [] and [e.kind for e in events][-1] == "ignored"


def test_voice_pipeline_ignores_speech_when_the_decider_fails(tmp_path):
    path = tmp_path / "talk.wav"
    write_wav(path, tone(0.8) + silence(0.8), RATE)

    class Broken(FakeDecider):
        async def decide(self, questions, **kw):
            raise RuntimeError("offline")

    intents, finals = [], []
    pipe = VoicePipeline(FakeSTT("delete the folder"), Broken(), on_intent=intents.append, on_final=finals.append)
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert intents == [] and finals == [] and [e.kind for e in events][-1] == "ignored"
    # No decider configured still means every utterance is for the agent.
    finals = []
    pipe = VoicePipeline(FakeSTT("open mail"), None, on_final=finals.append)
    asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert finals == ["open mail"]


def test_cli_parser_and_replay(tmp_path, capsys):
    args = build_parser().parse_args(["run", "--text", "x", "--provider", "fake:s"])
    assert args.live is False and args.text == "x"
    run = tmp_path / "r.jsonl"
    lines = [
        {"t": 0, "type": "session", "provider": "fake:s", "decider": "local", "live": False},
        {"t": 0.1, "type": "turn", "turn": 1, "frame_seq": 1},
        {"t": 0.5, "type": "turn_done", "turn": 1, "text": "click 1 1\n"},
        {"t": 0.6, "type": "timing", "turn": 1, "index": 1, "command": "click 1 1", "frame_t": 0.0,
         "request_t": 0.1, "headers_t": 0.2, "line_start_t": 0.3, "line_done_t": 0.35, "dispatched_t": 0.4,
         "app_response_t": None, "feedback_t": None, "extra": {}},
        {"t": 0.7, "type": "run_done", "status": "done", "summary": "ok"},
    ]
    run.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    assert main(["replay", str(run)]) == 0
    out = capsys.readouterr().out
    assert "click 1 1" in out and "done: ok" in out and "400" in out


def test_voice_source_failure_is_reported_not_hung(monkeypatch):
    """A mic source that fails (e.g. sounddevice missing) must end the wait
    with its error instead of hanging the run silently. No real microphone:
    the source is a stub that raises."""
    import types

    import pytest

    from freefall import audio, cli
    from freefall.config import Config

    async def broken_mic(*_a, **_k):
        raise RuntimeError("live mic needs the voice extra")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(audio, "mic_chunks", broken_mic)
    cfg = Config()
    cfg.stt = "fake:hi"
    args = types.SimpleNamespace(voice_file=None)
    brain = types.SimpleNamespace()

    async def go():
        return await asyncio.wait_for(cli._voice_start(args, cfg, FakeDecider(), brain, lambda _line: None), 2)

    with pytest.raises(RuntimeError, match="live mic needs the voice extra"):
        asyncio.run(go())


def test_gemini_stt_mocked(monkeypatch):
    from unittest.mock import patch

    import httpx

    from freefall.audio import stt as stt_mod
    from freefall.config import Config

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["key"] = req.headers.get("x-goog-api-key")
        body = json.loads(req.content)
        seen["mime"] = body["contents"][0]["parts"][0]["inline_data"]["mime_type"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "open settings"}]}}]})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            rec = stt_mod.make_stt("gemini:gemini-3.5-flash-lite", Config())
            text = asyncio.run(rec.transcribe(tone(0.1), RATE))
    finally:
        asyncio.run(mock_client.aclose())

    assert text == "open settings"
    assert seen["url"].endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert seen["key"] == "test-key"
    assert seen["mime"] == "audio/wav"


def _stt_capture(monkeypatch, spec, env=None):
    """Transcribe through a mocked endpoint and return (text, headers seen)."""
    from unittest.mock import patch

    import httpx

    from freefall.audio import stt as stt_mod
    from freefall.config import Config

    for name in ("OPENAI_API_KEY", "OPENAI_COMPATIBLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers.get("authorization")
        return httpx.Response(200, json={"text": "open notes"})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            rec = stt_mod.make_stt(spec, Config())
            text = asyncio.run(rec.transcribe(tone(0.1), RATE))
    finally:
        asyncio.run(mock_client.aclose())
    return text, seen


def test_openai_compatible_stt_works_without_a_key(monkeypatch):
    text, seen = _stt_capture(monkeypatch, "openai-compatible:local-stt")
    assert text == "open notes"
    assert seen["url"] == "http://localhost:8000/v1/audio/transcriptions"
    assert seen["auth"] is None  # no "Bearer None" sent to a keyless server


def test_openai_compatible_stt_sends_a_key_when_set(monkeypatch):
    _, seen = _stt_capture(monkeypatch, "openai-compatible:local-stt", {"OPENAI_COMPATIBLE_API_KEY": "test-key"})
    assert seen["auth"] == "Bearer test-key"


def test_hosted_openai_stt_still_needs_a_key(monkeypatch):
    with pytest.raises(RuntimeError, match="no API key for STT openai:gpt-4o-mini-transcribe"):
        _stt_capture(monkeypatch, "openai:gpt-4o-mini-transcribe")


def test_openai_stt_http_error_does_not_leak_key(monkeypatch):
    from unittest.mock import patch

    import httpx

    from freefall.audio import stt as stt_mod
    from freefall.config import Config

    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "sk-test-secret-key-123456")

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text='{"error":{"message":"bad key sk-test-secret-key-123456"}}')

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            rec = stt_mod.make_stt("openai-compatible:local-stt", Config())
            with pytest.raises(RuntimeError, match="STT HTTP 503") as excinfo:
                asyncio.run(rec.transcribe(tone(0.1), RATE))
    finally:
        asyncio.run(mock_client.aclose())
    assert "sk-test-secret-key" not in str(excinfo.value)


def test_voice_pipeline_tracks_final_stt_outcomes(tmp_path):
    path = tmp_path / "speech.wav"
    write_wav(path, tone(0.15), RATE)

    class FailSTT:
        name = "fail"

        async def transcribe(self, pcm, rate):
            raise RuntimeError("raw provider response body sk-secret-123456")

    pipe = VoicePipeline(FailSTT(), None)
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert pipe.final_attempts == 1 and pipe.final_failures == 1
    assert pipe.all_final_transcriptions_failed
    assert [e.kind for e in events] == ["ignored"]
    assert events[0].text == "stt failed"

    class EmptySTT:
        name = "empty"

        async def transcribe(self, pcm, rate):
            return ""

    pipe = VoicePipeline(EmptySTT(), None)
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert pipe.final_attempts == 1 and pipe.final_failures == 0
    assert not pipe.all_final_transcriptions_failed
    assert events == []


def _run_voice_cli(monkeypatch, tmp_path, pcm, handler, answers=None):
    from types import SimpleNamespace
    from unittest.mock import patch

    import httpx

    from freefall import cli
    from freefall.audio import stt as stt_mod
    from freefall.capture.capturer import Capturer
    from freefall.config import Config
    from freefall.types import DisplayGeometry, Frame

    path = tmp_path / "voice.wav"
    write_wav(path, pcm, RATE)
    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    cfg = Config(
        provider="fake:demo",
        decider="fake",
        stt="openai-compatible:local-stt",
        partial_every_s=1000.0,
        data_dir=str(tmp_path / "data"),
        runs_dir=str(tmp_path / "runs"),
    )
    monkeypatch.setattr(cli, "load_config", lambda *_a, **_k: cfg)
    display = DisplayGeometry(1, 0, 0, 64, 48, 1)
    monkeypatch.setattr("freefall.capture.displays.pick_display", lambda *_: display)
    monkeypatch.setattr("freefall.capture.displays.cursor_position", lambda: (0.0, 0.0))
    monkeypatch.setattr("freefall.capture.backends.make_backend", lambda *_: SimpleNamespace(name="fake"))

    def fake_start(capturer):
        capturer.ring.push(Frame(b"\xff\xd8jpeg", 64, 48, capturer.clock.now(), display=display))
        return capturer

    monkeypatch.setattr(Capturer, "start", fake_start)
    monkeypatch.delenv("OPENAI_COMPATIBLE_API_KEY", raising=False)
    if answers is None:
        monkeypatch.delenv("FREEFALL_FAKE_ANSWERS", raising=False)
    else:
        monkeypatch.setenv("FREEFALL_FAKE_ANSWERS", json.dumps(answers))
    try:
        with patch.object(stt_mod, "client", return_value=mock_client):
            return cli.main(["run", "--dry-run", "--voice-file", str(path), "--no-tap", "--quiet"])
    finally:
        asyncio.run(mock_client.aclose())


def test_cli_voice_file_stt_http_503_reports_speech_recognition_failure(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(503, text="upstream overloaded raw-provider-body sk-secret-leak-123456")

    rc = _run_voice_cli(monkeypatch, tmp_path, tone(0.15), handler)
    out = capsys.readouterr().out
    assert rc != 0
    assert "speech recognition failed" in out
    assert "no utterance addressed to the agent" not in out
    assert "upstream overloaded" not in out and "raw-provider-body" not in out
    assert "sk-secret-leak" not in out
    assert len(calls) == 1


@pytest.mark.parametrize("timeout_type", ["read", "connect"])
def test_cli_voice_file_stt_timeout_reports_speech_recognition_failure(
    monkeypatch, tmp_path, capsys, timeout_type
):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        exc = httpx.ReadTimeout if timeout_type == "read" else httpx.ConnectTimeout
        raise exc("provider timed out at https://secret.example?key=sk-secret-123456", request=req)

    rc = _run_voice_cli(monkeypatch, tmp_path, tone(0.15), handler)
    out = capsys.readouterr().out
    assert rc != 0
    assert "speech recognition failed" in out
    assert "no utterance addressed to the agent" not in out
    assert "provider timed out" not in out and "secret.example" not in out
    assert "sk-secret" not in out
    assert len(calls) == 1


def test_cli_voice_file_reports_failure_when_every_utterance_fails(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(503, text="both attempts failed raw body")

    pcm = tone(0.15) + silence(0.6) + tone(0.15)
    rc = _run_voice_cli(monkeypatch, tmp_path, pcm, handler)
    out = capsys.readouterr().out
    assert rc != 0
    assert "speech recognition failed" in out
    assert "no utterance addressed to the agent" not in out
    assert "both attempts failed" not in out
    assert len(calls) == 2


def test_cli_voice_file_silence_keeps_no_utterance_message(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={"text": "should not be called"})

    rc = _run_voice_cli(monkeypatch, tmp_path, silence(0.2), handler)
    out = capsys.readouterr().out
    assert rc == 1
    assert "no utterance addressed to the agent; nothing to do" in out
    assert "speech recognition failed" not in out
    assert calls == []


def test_cli_voice_file_empty_transcript_keeps_no_utterance_message(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={"text": ""})

    rc = _run_voice_cli(monkeypatch, tmp_path, tone(0.15), handler)
    out = capsys.readouterr().out
    assert rc == 1
    assert "no utterance addressed to the agent; nothing to do" in out
    assert "speech recognition failed" not in out
    assert len(calls) == 1


def test_cli_voice_file_unaddressed_speech_keeps_no_utterance_message(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        return httpx.Response(200, json={"text": "yeah see you tomorrow"})

    rc = _run_voice_cli(
        monkeypatch, tmp_path, tone(0.15), handler, answers={"addressed_to_agent": 0.1}
    )
    out = capsys.readouterr().out
    assert rc == 1
    assert "no utterance addressed to the agent; nothing to do" in out
    assert "speech recognition failed" not in out
    assert len(calls) == 1


def test_cli_voice_file_recovers_when_a_later_utterance_succeeds(monkeypatch, tmp_path, capsys):
    import httpx

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req)
        if len(calls) == 1:
            return httpx.Response(503, text="first utterance failed raw body")
        return httpx.Response(200, json={"text": "open settings"})

    pcm = tone(0.15) + silence(0.6) + tone(0.15)
    rc = _run_voice_cli(monkeypatch, tmp_path, pcm, handler)
    out = capsys.readouterr().out
    assert rc == 0
    assert "task: open settings" in out
    assert "speech recognition failed" not in out
    assert "no utterance addressed to the agent" not in out
    assert len(calls) == 2
