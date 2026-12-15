"""Live mode: offline tests (fake backend, local session, no network)."""
import array
import asyncio
import json
import math
from io import BytesIO
from unittest.mock import AsyncMock, Mock

import pytest
from PIL import Image

from freefall.config import Config
from freefall.live import make_backend, match_ax
from freefall.live.agent import voiced
from freefall.live.base import Usage, resample_pcm16
from freefall.live.fake import FakeLiveBackend
from freefall.live.gemini import GeminiLiveBackend, usage_from
from freefall.live.handsfree import after_wake_word
from freefall.live.openai import OpenAIRealtimeBackend
from freefall.live.openai import usage_from as oa_usage
from freefall.server.session import Session
from freefall.types import Frame

FIXTURE = [
    dict(role="AXStaticText", value="Fixture", x=907, y=526, w=54, h=20),
    dict(role="AXTextField", placeholder="Search", id="search-field", x=907, y=558, w=259, h=20),
    dict(role="AXButton", label="Search", id="search-button", x=1172, y=558, w=57, h=20),
    dict(role="AXStaticText", id="result-label", value="Results for Jev", x=907, y=590, w=120, h=15),
    dict(role="AXButton", title="Jev result 1", id="result-1", x=907, y=612, w=90, h=16),
    dict(role="AXButton", title="Jev result 2", id="result-2", x=907, y=632, w=90, h=16),
    dict(role="AXButton", title="Jev result 3", id="result-3", x=907, y=652, w=90, h=16),
]


def tone(seconds, amp=0.3, rate=24000):
    a = array.array("h", (int(amp * 32767 * math.sin(2 * math.pi * 220 * i / rate)) for i in range(int(seconds * rate))))
    return a.tobytes()


def silence(seconds, rate=24000):
    return b"\0" * (int(seconds * rate) * 2)


def jpeg(w=1280, h=831):
    b = BytesIO()
    Image.new("RGB", (w, h), "black").save(b, "JPEG")
    return b.getvalue()


def test_match_ax_targets_and_ordinals():
    get = lambda t: (match_ax(t, FIXTURE) or ({},))[0].get("id")  # noqa: E731
    assert get("search field") == "search-field"
    assert get("the Search button") == "search-button"
    assert get("second result") == "result-2"
    assert get("the second result in the list") == "result-2"
    assert get("last result") == "result-3"
    assert get("send button") is None


def test_voiced_and_resample():
    assert voiced(tone(0.04)) and not voiced(silence(0.04))
    out = resample_pcm16(tone(0.1), 24000, 16000)
    assert abs(len(out) // 2 - 1600) <= 1


def test_usage_cost():
    u = usage_from({"promptTokensDetails": [{"modality": "AUDIO", "tokenCount": 1000}, {"modality": "IMAGE", "tokenCount": 2000},
                                            {"modality": "TEXT", "tokenCount": 500}], "responseTokenCount": 30, "thoughtsTokenCount": 20})
    assert (u.in_audio, u.in_image, u.in_text, u.out_text) == (1000, 2000, 500, 50)
    assert abs(u.cost("gemini-4-live") - (1000 * 3 + 2000 * 1 + 500 * 0.75 + 50 * 4.5) / 1e6) < 1e-12
    o = oa_usage({"input_token_details": {"audio_tokens": 10, "image_tokens": 5}, "output_token_details": {"text_tokens": 3}})
    assert (o.in_audio, o.in_image, o.out_text) == (10, 5, 3)
    assert Usage().cost("unknown-model") == 0.0


class StubGeminiSession:
    def __init__(self, msgs):
        self.msgs = list(msgs)

    async def recv_message(self):
        if not self.msgs:
            from freefall.providers.base import ProviderError

            raise ProviderError("closed")
        return self.msgs.pop(0)


def test_gemini_events_parsing():
    b = GeminiLiveBackend(api_key="k")
    b.session = StubGeminiSession([
        {"voiceActivity": {"type": "ACTIVITY_START"}},
        {"serverContent": {"inputTranscription": {"text": "search for Jev"}}},
        {"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"lines": ["press enter"]}}]}},
        {"serverContent": {"interrupted": True}},
        {"serverContent": {"outputTranscription": {"text": "Done."}, "turnComplete": True},
         "usageMetadata": {"promptTokenCount": 10, "responseTokenCount": 2}},
    ])

    async def run():
        return [e async for e in b.events()]

    kinds = [(e.kind, e.name or e.text) for e in asyncio.run(run())]
    assert ("activity", "") in kinds
    assert ("transcript_in", "search for Jev") in kinds
    assert ("tool_call", "act") in kinds
    assert ("interrupted", "") in kinds
    assert ("transcript_out", "Done.") in kinds and ("turn_complete", "") in kinds
    assert kinds[-1][0] == "closed"


def test_openai_session_update_has_tools_and_vad():
    b = OpenAIRealtimeBackend(api_key="k")
    from freefall.live import TOOLS

    s = b.session_update("sys", TOOLS)["session"]
    assert {t["name"] for t in s["tools"]} == {"act", "find", "check", "say", "task"}
    assert s["audio"]["input"]["turn_detection"]["interrupt_response"] is True
    assert b.prefers_crops and b.max_fps <= 1


@pytest.mark.parametrize(("limit", "expected"), [(1, "FFFFF"), (2, "FCFFC"), (3, "FCCFC")])
def test_openai_crops_keep_a_full_screen_in_context(limit, expected):
    from freefall.live.agent import LiveAgent

    # F = full screen, C = crop. Two small changes, a new screen, then a small change.
    screen = Image.new("RGB", (320, 160))
    frames = []
    boxes = [None, (16, 16, 48, 48), (256, 96, 288, 128), (0, 0, 320, 160), (80, 64, 112, 96)]
    for seq, box in enumerate(boxes, 1):
        if box:
            screen.paste("black" if seq == 5 else "white", box)
        buf = BytesIO()
        screen.save(buf, "JPEG")
        frames.append(Frame(buf.getvalue(), *screen.size, t=float(seq), seq=seq))

    async def run():
        session = Mock()
        session.ring.wait_for = AsyncMock(side_effect=frames)
        session.ring.newest.side_effect = frames
        backend = OpenAIRealtimeBackend(api_key="k")
        backend.keep_images = limit
        backend._ws = AsyncMock()
        agent = LiveAgent(session, backend, None, None)
        agent.frame_gap = lambda: 0
        with pytest.raises(StopAsyncIteration):
            await agent._frames()
        return [json.loads(call.args[0]) for call in backend._ws.send.await_args_list]

    # Replay the wire messages. Even between deletes a crop needs its full screen.
    retained = {}
    sent = ""
    for message in asyncio.run(run()):
        if message["type"] == "conversation.item.delete":
            del retained[message["item_id"]]
        else:
            assert len(retained) <= limit
            item = message["item"]
            content = item["content"]
            kind = "C" if content[0]["type"] == "input_text" else "F"
            if kind == "F":
                assert content[-1]["image_url"] == frames[len(sent)].data_url()
            retained[item["id"]] = kind
            sent += kind
        assert next(iter(retained.values())) == "F"
    assert sent == expected
    assert len(retained) <= limit


def test_openai_crops_cannot_outlive_their_screen(monkeypatch):
    cm = AsyncMock()
    first, second = AsyncMock(), AsyncMock()
    cm.__aenter__.side_effect = [first, second]
    monkeypatch.setattr("freefall.live.openai.connect", Mock(return_value=cm))

    async def run():
        backend = OpenAIRealtimeBackend(api_key="k")
        full = Frame(jpeg(320, 160), 320, 160, 0)
        crop = Frame(jpeg(16, 16), 16, 16, 1, meta={"crop": [8, 8, 16, 16]})
        await backend.connect("sys", [])
        assert await backend.send_frame(full)
        assert await backend.send_frame(crop, "update")
        assert not await backend.send_frame(crop, "update")
        await backend.close()
        await backend.connect("sys", [])
        assert not await backend.send_frame(crop, "update")
        assert await backend.send_frame(full)
        await backend.close()

    asyncio.run(run())
    # No deletes referencing image IDs from the old connection.
    assert [json.loads(c.args[0])["type"] for c in second.send.await_args_list] == [
        "session.update", "conversation.item.create"
    ]


def local_session():
    cfg = Config(provider="fake:scripted", decider="local", grounder="", live_provider="fake:fixture")
    s = Session(cfg)
    s.capabilities = {"ax.query"}
    s.ring.push(Frame(jpeg(), 1280, 831, s.clock.now()))
    seen = []

    async def ax_query():
        seen.append(1)
        return FIXTURE

    s.ax_query = ax_query
    return s, seen


def test_live_agent_end_to_end_with_fake_backend():
    async def run():
        s, seen = local_session()
        await s.live_start()
        assert isinstance(s.live.backend, FakeLiveBackend)
        # utterance 1, pause, utterance 2, pause: sent like a client mic
        for chunk in (tone(0.6), silence(0.5), tone(0.6), silence(0.5)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
            await asyncio.sleep(0.05)
        for _ in range(100):
            if len(s.live.backend.results) >= 3:
                break
            await asyncio.sleep(0.05)
        results = s.live.backend.results
        trace = s.live.trace
        await s.live_stop()
        return results, trace, seen

    results, trace, seen = asyncio.run(run())
    acts = [r for n, r in results if n == "act"]
    assert len(acts) == 2 and all(a["ok"] for a in acts), results
    assert acts[0]["done"][0].startswith("click 1036 568")  # search field center
    assert acts[1]["done"][0].startswith("click 952 640")  # second result center
    assert seen and any(t.get("vad") == "end" for t in trace)


def test_act_rejects_raw_coordinates_and_unknown_refs():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        raw = await a.tool_act(["click 100 100"])
        ref = await a.tool_act(["click @t9"])
        found = await a.tool_find("Search button")
        by_ref = await a.tool_act([f"click @{found['ref']}"])
        near = await a.tool_act(["click 1200 567"])  # within 16 px of a find result
        await s.live_stop()
        return raw, ref, found, by_ref, near

    raw, ref, found, by_ref, near = asyncio.run(run())
    assert not raw["ok"] and "raw coordinates" in raw["error"]
    assert not ref["ok"] and "unknown ref" in ref["error"]
    assert found["found"] and found["via"] == "ax"
    assert by_ref["ok"] and near["ok"]


def test_frame_pacing_fast_when_speaking_slow_when_idle():
    async def run():
        s, _ = local_session()
        await s.live_start()
        a = s.live
        idle = a.frame_gap()
        a.last_voice_t = s.clock.now()
        talking = a.frame_gap()
        await s.live_stop()
        return idle, talking

    idle, talking = asyncio.run(run())
    assert idle == 3.0 and talking == 1.0


def test_live_protocol_events_route_audio_and_stop():
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(m)

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        await s.receive(json.dumps({"type": "live.start", "data": {}}))
        s.media(bytes([2]) + b"\0" * 12 + tone(0.04))
        await asyncio.sleep(0.05)
        heard = s.live.metrics.audio_s
        await s.receive(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape", "cmd_ids": [], "released": []}}))
        types = [json.loads(m)["type"] for m in s.ws.sent if isinstance(m, str)]
        return heard, s.live, types, len(s.audio)

    heard, live, types, buffered = asyncio.run(run())
    assert heard > 0 and buffered == 0  # live audio is not buffered for push-to-talk
    assert live is None  # Esc twice ends the live session
    assert types.count("live.state") == 2


def test_scripted_models_need_dry_run_or_a_declared_target_app():
    async def run():
        s, _ = local_session()
        s.local = False
        s.modes = {"dry-run", "background", "drive"}
        s.mode = "background"
        out = {"dry": s.scripted_ok("dry-run"), "bg_no_target": s.scripted_ok("background")}
        await s.live_start()
        out["live_act_no_target"] = await s.live_act(["press enter"])
        s.target_app = "FixtureApp"
        out["bg_target"] = s.scripted_ok("background")
        s.consent = True
        out["drive_target"] = s.scripted_ok("drive")
        await s.live_stop()
        return out

    out = asyncio.run(run())
    assert out["dry"] and not out["bg_no_target"] and out["bg_target"] and not out["drive_target"]
    assert out["live_act_no_target"][0].startswith("denied")


def test_grounder_follows_the_provider_coordinate_space():
    from freefall.live.resolve import ProviderGrounder

    class Stub:
        def __init__(self, space, reply):
            self.coordinate_space, self.reply, self.prompt = space, reply, ""

        async def stream(self, msgs, images=None, max_tokens=0):
            self.prompt = msgs[-1].content
            yield self.reply

    def grounder(provider):
        g = ProviderGrounder.__new__(ProviderGrounder)
        g.provider, g.calls, g.input_tokens, g.output_tokens = provider, 0, 0, 0
        return g

    frame = Frame(jpeg(1000, 800), 1000, 800, 0.0)
    grid = Stub("norm1000", "click 500 500")
    assert asyncio.run(grounder(grid).locate("Search", frame)) == (500, 400)
    assert "0-1000 grid" in grid.prompt
    px = Stub("pixels", "click 500 500")
    assert asyncio.run(grounder(px).locate("Search", frame)) == (500, 500)
    assert "1000x800" in px.prompt


def test_make_backend_specs():
    cfg = Config()
    assert make_backend("fake:fixture", cfg).name == "fake:fixture"
    try:
        make_backend("nope:x", cfg)
    except ValueError as exc:
        assert "unknown live provider" in str(exc)
    else:
        raise AssertionError


def test_missing_voice_keys_are_reported_and_keep_the_session(monkeypatch):
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, m):
            self.sent.append(json.loads(m))

    async def run():
        s, _ = local_session()
        s.ws, s.local = WS(), False
        s.cfg.live_provider, s.cfg.stt = "gemini-live:gemini-4-live", "openai:gpt-4o-mini-transcribe"
        await s.receive(json.dumps({"type": "live.start", "data": {}}))  # must not raise
        await s.listen(tone(0.1))
        return s.live, {m["type"]: m["data"] for m in s.ws.sent}

    live, sent = asyncio.run(run())
    assert live is None
    assert sent["live.state"]["on"] is False and "GEMINI_API_KEY" in sent["live.state"]["error"]
    assert "OpenAI key" in sent["error"]["message"]


@pytest.mark.parametrize("heard, request_", [
    # As DeepSeek wrote French and English voices saying "Freefall, ..."
    ("Fréfale, ouvre mes mails.", "ouvre mes mails."),
    ("Freefall ouvre mes mails.", "ouvre mes mails."),
    ("Frival, stop.", "stop."),
    ("Effraie fal. Clique sur Enregistrer.", "Clique sur Enregistrer."),
    ("Dis frifal, écrit bonjour à Paul.", "écrit bonjour à Paul."),
    ("Difréfale écrit bonjour à Paul.", "écrit bonjour à Paul."),
    ("Hey, free fall! Open Safari", "Open Safari"),
    ("Fréssal.", ""),
    ("On a parlé de Fréfal hier avec Paul.", None),
    ("Frivole, cette robe.", None),
    ("Il fait frais, fallait prévenir.", None),
    ("Frais fallacieux", None),
    ("Ouvre mes mails.", None),
    ("", None),
])
def test_wake_word(heard, request_):
    assert after_wake_word(heard) == request_


@pytest.mark.parametrize("names, heard, request_", [
    (["Marcel"], "Marcel, ouvre Safari.", "ouvre Safari."),
    (["Marcel"], "Dis Marcelle, ouvre Safari.", "ouvre Safari."),
    (["Marcel"], "Marche un peu.", None),
    (["Marcel"], "J'ai vu Marcel hier.", None),
    (["Marcel"], "Freefall, ouvre Safari.", None),  # a chosen name replaces the default
    (["Jarvis"], "Jar vis. Ouvre Safari.", "Ouvre Safari."),
    (["Zoé"], "Zoé ouvre Safari", "ouvre Safari"),
    (["Zoé"], "Zone libre", None),  # short names must match exactly
    (["Friday", "Fraïdé"], "Fraidé, ouvre Safari.", "ouvre Safari."),  # a saved spelling
    (["Mon Assistant"], "Mon assistant, stop", "stop"),
])
def test_chosen_wake_word(names, heard, request_):
    assert after_wake_word(heard, names) == request_


class HandsFreeWS:
    def __init__(self):
        self.sent = []

    async def send(self, m):
        self.sent.append(json.loads(m))

    def of(self, kind):
        return [m["data"] for m in self.sent if m["type"] == kind]


def hands_free(monkeypatch, heard, *, start=None):
    """A session in hands-free Live; each item of `heard` is one transcript."""
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    s, _ = local_session()
    s.ws = HandsFreeWS()
    s.started = []

    async def started(text):
        s.started.append(text)
        if start:
            await start(s)

    async def transcribe(pcm, rate):
        r = heard.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    s.start = started
    return s, transcribe


async def speak(s, times):
    for _ in range(times):
        for chunk in (tone(0.6), silence(0.9)):
            for i in range(0, len(chunk), 1920):
                s.media(bytes([2]) + b"\0" * 12 + chunk[i : i + 1920])
        await asyncio.sleep(0.05)


def test_hands_free_only_acts_after_the_wake_word(monkeypatch):
    async def run():
        s, stt = hands_free(monkeypatch, ["Mon secret est Rosebud.", "Frifal, ouvre mes mails.", "Fréfale.", "Écris bonjour.", "Et voilà."])
        await s.live_start("deepseek:hands-free")
        s.live.stt.transcribe = stt
        await speak(s, 5)
        await s.live_stop()
        return s

    s = asyncio.run(run())
    assert s.started == ["ouvre mes mails.", "Écris bonjour."]
    assert s.live is None and [m["on"] for m in s.ws.of("live.state")] == [True, False]
    assert "Rosebud" not in json.dumps(s.ws.sent)  # never shown
    assert "voilà" not in json.dumps(s.ws.sent, ensure_ascii=False)  # armed for one utterance


def test_hands_free_stop_and_busy(monkeypatch):
    async def run():
        async def long_job(s):
            s.job = asyncio.create_task(asyncio.sleep(60))

        s, stt = hands_free(monkeypatch, ["Freefall, ouvre mes mails.", "Freefall, ouvre Safari.", "Arrête !"], start=long_job)
        await s.live_start("deepseek:hands-free")
        s.live.stt.transcribe = stt
        await speak(s, 2)
        busy = not s.job.done()
        await speak(s, 1)
        alive = s.live is not None
        await s.live_stop()
        return s, busy, alive

    s, busy, alive = asyncio.run(run())
    assert busy and s.started == ["ouvre mes mails."]
    assert s.job.cancelled() and alive  # the task ends, listening goes on


def test_hands_free_ends_after_repeated_stt_failures_and_without_a_key(monkeypatch):
    async def run():
        s, stt = hands_free(monkeypatch, [RuntimeError("STT HTTP 402")] * 3)
        await s.live_start("deepseek:hands-free")
        s.live.stt.transcribe = stt
        await speak(s, 3)
        ended = s.live is None
        monkeypatch.delenv("DEEPSEEK_API_KEY")
        await s.live_start("deepseek:hands-free")
        return s, ended

    s, ended = asyncio.run(run())
    states = s.ws.of("live.state")
    assert ended and s.live is None and [m["on"] for m in states] == [True, False, False]
    assert "cannot transcribe" in states[1]["error"] and "DEEPSEEK_API_KEY" in states[2]["error"]


def test_wake_word_test_reports_what_was_heard_and_starts_nothing(monkeypatch):
    async def run():
        s, stt = hands_free(monkeypatch, ["", "Marselle."])
        await s.receive(json.dumps({"type": "live.start", "data": {
            "provider": "deepseek:hands-free", "wake_words": ["Marcel"], "wake_test": True}}))
        s.live.stt.transcribe = stt
        await speak(s, 2)
        with pytest.raises(ValueError):
            await s.live_start("deepseek:hands-free", ["x"] * 13)
        return s

    s = asyncio.run(run())
    assert s.ws.of("live.transcript") == [{"role": "user", "text": "Marselle.", "final": True, "wake": False}]
    assert s.live is None and s.started == [] and s.ws.of("live.state")[-1]["on"] is False
