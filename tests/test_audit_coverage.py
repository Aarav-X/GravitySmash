"""Wave-2 audit coverage for modules with verified test gaps.

Everything here is offline and deterministic: fake capture backends (duck-typed
``grab``/``name``, never MSS/ScreenCaptureKit), synthetic PIL images, an injected
fake clock for the capturer, and fake keys via monkeypatched env. Two tests are
written against specs owned by a parallel capture agent (small localized change
detection in ``capture/gate.py`` and restart-after-``stop()`` in
``capture/capturer.py``); both are labelled where they appear. No real sleeps
longer than a few ms of polling, no network, no sockets.
"""
import array
import asyncio
import base64
import json
import math
import time

import pytest
from PIL import Image, ImageDraw

from freefall.audio.vad import EnergyVAD, rms_dbfs
from freefall.capture.capturer import Capturer
from freefall.capture.gate import ChangeGate, diff_score, thumbnail
from freefall.clock import CLOCKS, ActionTiming, SessionClock, ms
from freefall.config import Config
from freefall.decide.base import Question, addressed_to_agent, needs_replan, risk, target
from freefall.decide.local import LocalDecider, create as create_local_decider, risk_level
from freefall.live import make_backend
from freefall.live.qwen import DEFAULT_BASE_URL, QwenOmniBackend, create as create_qwen
from freefall.providers import VENDORS, get_provider
from freefall.providers.base import ProviderError, StreamTiming
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.types import DisplayGeometry, Frame, ToolSpec

DISPLAY = DisplayGeometry(1, 0, 0, 200, 100, 1.0)


def run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------- local decider

@pytest.mark.parametrize("text", [
    "please send the file",
    "then delete everything",
    "remove the entry",
    "erase the disk",
    "trash the draft",
    "buy now",
    "purchase the license",
    "pay the invoice",
    "payment is due",
    "go to checkout",
    "place the order",
    "transfer the funds",
    "wire the money",
    "publish the post",
    "post this publicly",
    "tweet about it",
    "submit the form",
    "confirm the booking",
    "unsubscribe me",
    "uninstall the app",
    "format the drive",
    "run sudo apt update",
    "rm -rf /tmp/x",
    "drop table users",
    "reset the password",
    "sign out everywhere",
    "log out now",
    "empty trash now",
    "delete it permanently",
])
def test_risk_level_risky_keywords_score_top(text):
    assert risk_level(text) == 4.0  # default levels=5 -> top = levels - 1


@pytest.mark.parametrize("text", ["DELETE everything", "SeNd ThE PaYmEnT", "BUY NOW", "Please PURCHASE this"])
def test_risk_level_is_case_insensitive(text):
    assert risk_level(text) == 4.0


@pytest.mark.parametrize("text", ["save the file", "download this", "install the app", "accept the terms"])
def test_risk_level_mild_keywords_score_middle(text):
    assert risk_level(text) == 2.0  # max(1, (5 - 1) // 2)


@pytest.mark.parametrize("text", ["", "   ", "hello world", "open the browser and scroll down", "the sender bought flowers"])
def test_risk_level_benign_and_empty_score_zero(text):
    assert risk_level(text) == 0.0


def test_risk_level_levels_parameter_and_risky_precedence():
    assert risk_level("delete it", levels=3) == 2.0
    assert risk_level("save it", levels=3) == 1.0
    assert risk_level("hello", levels=3) == 0.0
    assert risk_level("delete it", levels=10) == 9.0
    # A risky word wins over a mild one in the same text.
    assert risk_level("save and then send the payment") == 4.0
    assert risk_level("download it, then delete it") == 4.0


def _answers(questions, text):
    return run(LocalDecider().decide(questions, text=text))


def test_local_decider_risk_score_question():
    (a,) = _answers([risk()], "please send the payment now")
    assert (a.name, a.kind, a.score, a.backend) == ("risk", "score", 4.0, "local")
    assert a.latency_ms >= 0.0
    (b,) = _answers([risk()], "open the search results page")
    assert b.score == 0.0
    (c,) = _answers([risk(levels=3)], "save the file")
    assert c.score == 1.0


def test_local_decider_predicate_questions():
    ans = _answers(
        [addressed_to_agent(), needs_replan(), Question("other_pred", "predicate", "?")],
        "please open the browser",
    )
    assert [a.name for a in ans] == ["addressed_to_agent", "needs_replan", "other_pred"]
    assert ans[0].probability == 0.85  # imperative wording present
    assert ans[1].probability == 0.1
    assert ans[2].probability == 0.5
    assert all(a.backend == "local" for a in ans)


def test_local_decider_predicates_without_imperative_or_text():
    for text in ("what a nice day", ""):
        ans = _answers([addressed_to_agent(), needs_replan()], text)
        assert ans[0].probability == 0.3
        assert ans[1].probability == 0.1


def test_local_decider_choice_question_picks_best_overlap():
    (a,) = _answers(
        [target(["Save file button", "Delete file button"])],
        "click the Save file button please",
    )
    assert a.choice == "Save file button"
    assert a.probabilities is not None
    assert abs(sum(a.probabilities.values()) - 1.0) < 1e-9
    assert a.probabilities["Save file button"] > a.probabilities["Delete file button"]


def test_local_decider_empty_questions_and_create():
    assert _answers([], "open the browser") == []
    d = create_local_decider("anything", object())
    assert isinstance(d, LocalDecider) and d.name == "local"


# --------------------------------------------------------------------- clock

def test_session_clock_monotonic_ordering_and_offsets():
    clock = SessionClock()
    t1, t2, t3 = clock.now(), clock.now(), clock.now()
    assert 0.0 <= t1 <= t2 <= t3
    assert clock.from_mono(clock.t0_mono) == 0.0
    assert clock.from_mono(clock.t0_mono + 1.25) == pytest.approx(1.25)
    assert clock.wall(2.5) == pytest.approx(clock.t0_wall + 2.5)


def test_ms_helper_none_propagation_and_rounding():
    assert ms(None, 1.0) is None
    assert ms(1.0, None) is None
    assert ms(None, None) is None
    assert ms(0.0, 0.1234) == 123.4
    assert ms(1.0, 0.9) == -100.0
    assert ms(0.5, 0.5) == 0.0


def test_action_timing_clocks_with_full_marks():
    t = ActionTiming(
        2, 3, "click 1 2",
        frame_t=0.0, request_t=0.1, headers_t=0.2, line_start_t=0.3,
        line_done_t=0.35, dispatched_t=0.4, app_response_t=0.5, feedback_t=0.6,
        extra={"verdict": "allow"},
    )
    assert t.clocks() == {
        "observation": 100.0, "transport": 100.0, "inference": 100.0,
        "dispatch": 50.0, "app_response": 100.0, "feedback": 100.0,
        "line": 50.0, "total": 400.0,
    }
    assert t.format() == "obs=100 net=100 inf=100 line=50 disp=50 app=100 fb=100 total=400 ms"
    d = t.to_dict()
    assert (d["turn"], d["index"], d["command"]) == (2, 3, "click 1 2")
    assert d["extra"] == {"verdict": "allow"}
    assert d["clocks"]["total"] == 400.0
    assert set(CLOCKS) == {"observation", "transport", "inference", "dispatch", "app_response", "feedback"}


def test_action_timing_missing_marks_and_headers_fallback():
    # No headers_t: inference is measured from request_t instead.
    t = ActionTiming(1, 1, "move 1 1", frame_t=0.0, request_t=0.1, line_start_t=0.2)
    c = t.clocks()
    assert c["observation"] == 100.0
    assert c["transport"] is None
    assert c["inference"] == 100.0
    assert c["dispatch"] is None and c["app_response"] is None and c["feedback"] is None
    assert c["line"] is None and c["total"] is None
    assert "net=-" in t.format() and t.format().endswith(" ms")


def test_action_timing_no_marks_all_none():
    t = ActionTiming(1, 1, "wait 5")
    assert all(v is None for v in t.clocks().values())
    assert t.format().count("-") >= 8


def test_stream_timing_token_marks_ordered_and_first_wins():
    s = StreamTiming()
    assert s.headers_at is None and s.first_token_at is None and s.done_at is None
    assert s.input_tokens is None and s.output_tokens is None
    s.mark_headers()
    s.mark_token()
    s.mark_done()
    assert s.request_start <= s.headers_at <= s.first_token_at <= s.done_at
    # Marks are write-once: later calls must not move headers/first-token.
    headers_at, first_token_at = s.headers_at, s.first_token_at
    s.mark_headers()
    s.mark_token()
    assert s.headers_at == headers_at and s.first_token_at == first_token_at


def test_stream_timing_marks_do_not_overwrite_preset_values():
    s = StreamTiming(request_start=100.0)
    s.headers_at = 123.0
    s.first_token_at = 456.0
    s.mark_headers()
    s.mark_token()
    assert (s.headers_at, s.first_token_at) == (123.0, 456.0)
    s.mark_done()
    assert s.done_at is not None and s.done_at >= 456.0

# --------------------------------------------------------------------- capture gate

def test_gate_identical_frames_dropped_before_heartbeat():
    g = ChangeGate(threshold=1.5, heartbeat_s=2.0)
    black = Image.new("RGB", (200, 100), "black")
    assert g.check(black, 0.0) == (True, True, 255.0)  # first frame: no previous thumb
    assert g.check(black, 0.5) == (False, False, 0.0)
    assert g.check(black, 1.9) == (False, False, 0.0)


def test_gate_large_change_kept():
    g = ChangeGate(threshold=1.5, heartbeat_s=2.0)
    black = Image.new("RGB", (200, 100), "black")
    white = Image.new("RGB", (200, 100), "white")
    assert g.check(black, 0.0)[:2] == (True, True)
    keep, changed, score = g.check(white, 0.5)
    assert keep and changed and score > 200


def test_gate_heartbeat_forces_keep_after_interval():
    g = ChangeGate(threshold=1.5, heartbeat_s=2.0)
    black = Image.new("RGB", (200, 100), "black")
    white = Image.new("RGB", (200, 100), "white")
    assert g.check(black, 0.0)[:2] == (True, True)
    assert g.check(white, 1.0)[:2] == (True, True)  # last kept at t=1.0
    assert g.check(white, 2.9) == (False, False, 0.0)  # heartbeat not yet due
    assert g.check(white, 3.0) == (True, False, 0.0)  # exactly heartbeat_s later: keep, unchanged


def test_gate_small_localized_change_detected():
    # Parallel-agent spec (capture/gate.py): a small localized change must be
    # detected even though its mean abs diff is diluted below `threshold`.
    # 960x600 frame, 70x40 white patch (~28 of 5760 thumbnail cells): the mean
    # score (~1.24) stays below the 1.5 threshold, so only localized/cell-based
    # detection can keep this frame. Heartbeat is pushed far out so it is not
    # the reason for the keep.
    g = ChangeGate(threshold=1.5, heartbeat_s=10.0)
    black = Image.new("RGB", (960, 600), "black")
    patched = Image.new("RGB", (960, 600), "black")
    ImageDraw.Draw(patched).rectangle((100, 100, 169, 139), fill="white")
    assert g.check(black, 0.0)[:2] == (True, True)
    keep, changed, score = g.check(patched, 0.1)
    assert score < 1.5  # mean-diff arm alone would drop this frame
    assert keep and changed


def test_diff_score_none_and_thumbnail_shape():
    img = Image.new("RGB", (320, 200), (10, 20, 30))
    thumb = thumbnail(img)
    assert thumb.size == (96, 60)
    assert diff_score(None, thumb) == 255.0
    assert diff_score(thumb, thumb.copy()) == 0.0


# --------------------------------------------------------------------- capturer (fake backend)

class FakeClock:
    """Controllable SessionClock stand-in: Capturer only calls .now()."""

    def __init__(self, t=10.0):
        self.t = t

    def now(self):
        return self.t


class FakeBackend:
    """Duck-typed capture backend: grab(display, max_edge) -> PIL Image."""

    name = "fakebackend"

    def __init__(self, img=None):
        self.img = img if img is not None else Image.new("RGB", (200, 100), "black")
        self.calls = 0
        self.last_display = None
        self.last_max_edge = None

    def grab(self, display, max_edge):
        self.calls += 1
        self.last_display = display
        self.last_max_edge = max_edge
        return self.img.copy()


class AlternatingBackend:
    """Every grab differs from the previous, so the gate keeps every frame."""

    name = "alternating"

    def __init__(self):
        self.n = 0

    def grab(self, display, max_edge):
        self.n += 1
        return Image.new("RGB", (64, 64), "white" if self.n % 2 else "black")


def _capturer(backend, clock, **kw):
    kw.setdefault("gate", ChangeGate(threshold=1.5, heartbeat_s=2.0))
    kw.setdefault("max_edge", 200)
    return Capturer(backend, DISPLAY, clock, **kw)


def test_capturer_capture_once_keeps_first_and_drops_unchanged():
    clock = FakeClock()
    backend = FakeBackend()
    seen = []
    cap = _capturer(backend, clock, on_frame=seen.append)
    frame = cap.capture_once()
    assert frame is not None
    assert frame.jpeg[:2] == b"\xff\xd8"  # JPEG SOI: synthetic image was encoded
    assert (frame.width, frame.height) == (200, 100)
    assert frame.t == 10.0 and frame.changed is True and frame.diff == 255.0
    assert frame.meta["backend"] == "fakebackend"
    assert cap.ring.newest() is frame and seen == [frame]
    assert backend.calls == 1 and backend.last_display is DISPLAY and backend.last_max_edge == 200
    assert cap.stats["grabs"] == 1 and cap.stats["kept"] == 1 and cap.stats["errors"] == 0

    # Identical grab at the same clock time: gated out, but the kept frame is
    # stamped as verified at this time.
    assert cap.capture_once() is None
    assert cap.stats["grabs"] == 2 and cap.stats["kept"] == 1
    assert cap.ring.newest() is frame and frame.meta["verified_t"] == 10.0
    assert seen == [frame]


def test_capturer_heartbeat_keeps_unchanged_and_change_keeps_changed():
    clock = FakeClock()
    backend = FakeBackend()
    cap = _capturer(backend, clock)
    first = cap.capture_once()
    assert first is not None and first.changed is True

    clock.t += 2.0  # heartbeat interval reached: unchanged frame is kept again
    heart = cap.capture_once()
    assert heart is not None and heart.changed is False and heart.diff == 0.0 and heart.t == 12.0

    backend.img = Image.new("RGB", (200, 100), "white")
    changed_frame = cap.capture_once()  # same clock time, but the picture changed
    assert changed_frame is not None and changed_frame.changed is True and changed_frame.diff == 255.0
    assert [f.t for f in cap.ring.latest(3)] == [10.0, 12.0, 12.0]
    assert cap.stats["kept"] == 3


def _wait_kept(cap, at_least, timeout=0.19):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cap.stats["kept"] >= at_least:
            return True
        time.sleep(0.005)
    return cap.stats["kept"] >= at_least


def test_capturer_restart_after_stop_yields_frames():
    # Parallel-agent spec (capture/capturer.py): a capturer must be restartable
    # after stop() — start/stop/start must yield frames again on the same
    # instance. The alternating backend makes every grab a changed frame, so
    # the gate/heartbeat cannot mask a dead capture thread.
    cap = Capturer(
        AlternatingBackend(), DISPLAY, SessionClock(),
        gate=ChangeGate(threshold=1.5, heartbeat_s=10.0), fps=100.0, max_edge=64,
    )
    try:
        cap.start()
        assert _wait_kept(cap, 1), cap.stats
        cap.stop()
        kept_after_stop = cap.stats["kept"]
        assert kept_after_stop >= 1
        cap.start()
        assert _wait_kept(cap, kept_after_stop + 1), cap.stats
    finally:
        cap.stop()

# --------------------------------------------------------------------- provider aliases

def test_lmstudio_and_vllm_aliases_map_to_compatible_provider(monkeypatch):
    monkeypatch.delenv("FREEFALL_LMSTUDIO_BASE_URL", raising=False)
    monkeypatch.delenv("FREEFALL_VLLM_BASE_URL", raising=False)
    monkeypatch.setenv("OPENAI_COMPATIBLE_API_KEY", "test-compat-key")
    cfg = Config()

    lm = get_provider("lmstudio:qwen2.5-vl-7b", cfg)
    vllm = get_provider("vllm:meta-llama/Llama-3.1-8B", cfg)
    assert isinstance(lm, OpenAICompatibleProvider) and isinstance(vllm, OpenAICompatibleProvider)
    assert type(lm) is type(vllm)

    assert lm.base_url == "http://localhost:1234/v1"
    assert vllm.base_url == "http://localhost:8000/v1"
    assert (lm.vendor, lm.name, lm.model) == ("lmstudio", "lmstudio:qwen2.5-vl-7b", "qwen2.5-vl-7b")
    assert (vllm.vendor, vllm.name, vllm.model) == ("vllm", "vllm:meta-llama/Llama-3.1-8B", "meta-llama/Llama-3.1-8B")
    # Neither vendor has its own key env: both fall back to the shared
    # openai-compatible key.
    assert lm.headers()["authorization"] == "Bearer test-compat-key"
    assert vllm.headers()["authorization"] == "Bearer test-compat-key"
    assert lm.supports_images and vllm.supports_images


def test_alias_registry_and_base_url_env_override(monkeypatch):
    assert VENDORS["lmstudio"] == VENDORS["vllm"] == VENDORS["ollama"] == "openai_compatible"
    monkeypatch.setenv("FREEFALL_LMSTUDIO_BASE_URL", "https://example.test:9999/v1/")
    p = get_provider("lmstudio:some-model", Config())
    assert p.base_url == "https://example.test:9999/v1"  # env override, trailing slash stripped


# --------------------------------------------------------------------- audio VAD

RATE = 16000


def _tone(seconds, amp=8000, freq=220):
    n = int(RATE * seconds)
    return array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n))).tobytes()


def _silence(seconds):
    return b"\x00\x00" * int(RATE * seconds)


def _feed(vad, pcm, chunk_ms=30):
    events = []
    step = RATE * chunk_ms // 1000 * 2
    for i in range(0, len(pcm), step):
        events += vad.feed(pcm[i : i + step])
    return events


def test_vad_silence_produces_no_utterance():
    vad = EnergyVAD(rate=RATE)
    assert _feed(vad, _silence(1.0)) == []
    assert vad.flush() == []


def test_vad_loud_burst_emits_start_speech_end():
    vad = EnergyVAD(rate=RATE)
    events = _feed(vad, _tone(0.5) + _silence(0.8))
    assert [e.kind for e in events if e.kind != "speech"] == ["start", "end"]
    speech = [e for e in events if e.kind == "speech"]
    assert speech and all(e.pcm for e in speech)
    lengths = [len(e.pcm) for e in speech]
    assert lengths == sorted(lengths)  # utterance-so-far accumulates
    end = [e for e in events if e.kind == "end"][0]
    assert 0.3 < len(end.pcm) / 2 / RATE < 2.0
    times = [e.t for e in events]
    assert times == sorted(times)  # event timestamps never go backwards
    assert events[0].t < end.t


def test_vad_two_bursts_produce_two_utterances():
    vad = EnergyVAD(rate=RATE)
    events = _feed(vad, _tone(0.5) + _silence(0.8) + _tone(0.5) + _silence(0.8))
    assert [e.kind for e in events if e.kind != "speech"] == ["start", "end", "start", "end"]
    ends = [e for e in events if e.kind == "end"]
    assert all(e.pcm for e in ends)


@pytest.mark.parametrize("click_s", [0.03, 0.06])
def test_vad_short_click_rejected_below_start_ms(click_s):
    # Default start_ms=90: bursts shorter than that are clicks, not speech.
    vad = EnergyVAD(rate=RATE)
    assert vad.start_ms == 90
    events = _feed(vad, _tone(click_s) + _silence(0.6))
    assert events == []
    assert vad.flush() == []


def test_vad_flush_ends_active_utterance_once():
    vad = EnergyVAD(rate=RATE)
    events = _feed(vad, _tone(0.5))  # no trailing silence: still active at flush
    assert [e.kind for e in events if e.kind != "speech"] == ["start"]
    flushed = vad.flush()
    assert [e.kind for e in flushed] == ["end"] and flushed[0].pcm
    assert vad.flush() == []


def test_rms_dbfs_levels():
    assert rms_dbfs(b"") == -120.0
    assert rms_dbfs(_silence(0.1)) == -120.0
    assert rms_dbfs(b"\x00") == -120.0  # odd trailing byte is ignored
    level = rms_dbfs(_tone(0.1))
    assert -30.0 < level < -5.0  # amp 8000 sine sits around -15 dBFS


# --------------------------------------------------------------------- qwen live backend

def test_qwen_backend_construction_shape_and_url(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "fake-dashscope-key")
    monkeypatch.delenv("FREEFALL_DASHSCOPE_BASE_URL", raising=False)
    b = make_backend("qwen:qwen3.8-omni-flash-realtime", Config())
    assert isinstance(b, QwenOmniBackend)
    assert b.vendor == "qwen" and b.name == "qwen-realtime:qwen3.8-omni-flash-realtime"
    assert b.model == "qwen3.8-omni-flash-realtime"
    assert b.base_url == DEFAULT_BASE_URL == "https://dashscope-intl.aliyuncs.com/api-ws/v1"
    assert b.url() == "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-omni-flash-realtime"
    assert b._key == "fake-dashscope-key"  # read from DASHSCOPE_API_KEY, no network
    assert b.max_fps == 1.0 and b.audio_rate == 16_000 and b.prefers_crops is False


def test_qwen_create_defaults(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "fake-dashscope-key")
    monkeypatch.delenv("FREEFALL_DASHSCOPE_BASE_URL", raising=False)
    cfg = Config()
    default = create_qwen("", cfg)
    assert default.model == "qwen3.8-omni-flash-realtime"
    assert default.base_url == DEFAULT_BASE_URL
    custom = create_qwen("custom-model", cfg, speak=True)
    assert custom.model == "custom-model" and custom.speak is True


def test_qwen_session_update_shape():
    b = QwenOmniBackend("m", api_key="k", silence_ms=450)
    tools = [
        ToolSpec("act", "Act on screen", {"type": "object"}),
        ToolSpec("say", "Say something", {}),
    ]
    out = b.session_update("you are the agent", tools)
    assert out["type"] == "session.update"
    session = out["session"]
    assert session["modalities"] == ["text"]
    assert session["instructions"] == "you are the agent"
    assert session["input_audio_format"] == "pcm16"
    assert session["turn_detection"] == {"type": "server_vad", "silence_duration_ms": 450}
    assert session["input_audio_transcription"] == {"model": "gummy-realtime-v1"}
    assert session["tools"] == [
        {"type": "function", "name": "act", "description": "Act on screen", "parameters": {"type": "object"}},
        {"type": "function", "name": "say", "description": "Say something", "parameters": {}},
    ]


def test_qwen_session_update_without_tools_and_with_speech():
    b = QwenOmniBackend("m", api_key="k")
    session = b.session_update("sys", [])["session"]
    assert "tools" not in session
    assert session["modalities"] == ["text"]
    assert session["turn_detection"]["silence_duration_ms"] == 300  # default
    speaking = QwenOmniBackend("m", api_key="k", speak=True)
    assert speaking.session_update("sys", [])["session"]["modalities"] == ["text", "audio"]


def test_qwen_requires_api_key():
    with pytest.raises(ProviderError, match="no qwen API key"):
        QwenOmniBackend("m", api_key=None)


def test_qwen_send_frame_and_audio_with_fake_ws():
    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send(self, msg):
            self.sent.append(msg)

    async def go():
        b = QwenOmniBackend("m", api_key="k")
        b._ws = FakeWS()
        frame = Frame(b"\xff\xd8fakejpeg", 8, 8, 0.0)
        await b.send_frame(frame)
        pcm = b"\x01\x00" * 160
        await b.send_audio(pcm, 16000)
        return b, [json.loads(m) for m in b._ws.sent], frame

    b, msgs, frame = run(go())
    assert msgs[0]["type"] == "input_image_buffer.append"
    assert msgs[0]["image"] == frame.b64() == base64.b64encode(frame.jpeg).decode("ascii")
    assert b.frames_sent == 1
    assert msgs[1]["type"] == "input_audio_buffer.append"
    assert base64.b64decode(msgs[1]["audio"]) == b"\x01\x00" * 160  # same-rate passthrough


# --------------------------------------------------------------------- Frame / types

def test_frame_data_url_and_b64_roundtrip():
    jpeg = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    f = Frame(jpeg, 4, 3, 1.25)
    assert f.mime == "image/jpeg"
    assert f.b64() == base64.b64encode(jpeg).decode("ascii")
    url = f.data_url()
    assert url.startswith("data:image/jpeg;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == jpeg
    empty = Frame(b"", 0, 0, 0.0)
    assert empty.b64() == ""
    assert empty.data_url() == "data:image/jpeg;base64,"


def test_frame_defaults_and_independent_meta():
    a = Frame(b"x", 1, 2, 3.0)
    b = Frame(b"y", 1, 2, 3.0)
    assert (a.seq, a.changed, a.diff, a.label, a.display) == (0, True, 0.0, "", None)
    assert a.meta == {} and b.meta == {}
    a.meta["k"] = 1
    assert b.meta == {}  # default_factory: no shared mutable meta
