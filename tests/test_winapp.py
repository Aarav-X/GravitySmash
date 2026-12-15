"""Offline tests for the Windows Desktop App (`freefall.winapp`)."""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import asynccontextmanager

import pytest
from websockets.asyncio.server import serve

from freefall.cli import build_parser
from freefall.config import Config
from freefall.decide.fake import FakeDecider
from freefall.live.fake import FakeLiveBackend
from freefall.providers.fake import FakeProvider
from freefall.server import Hub
from freefall.winapp.overlay import MAX_ACTIVE_DRAWINGS, MAX_KEPT_DRAWINGS, OverlayModel
from freefall.winapp.secrets import DPAPI_MAGIC, KeyStore, dpapi_protect, dpapi_unprotect
from freefall.winapp.session_client import AppCallbacks, BrainSessionClient, WinAppConfig


def test_cli_app_subcommand_parses():
    args = build_parser().parse_args(["app", "--no-serve", "--minimized", "--brain", "ws://127.0.0.1:9999/v1/session"])
    assert args.cmd == "app" and args.no_serve and args.minimized and "9999" in args.brain


def test_keystore_encrypts_and_never_writes_plaintext(tmp_path):
    path = tmp_path / "keys.dpapi"
    ks = KeyStore(path, protect=lambda b: b[::-1], unprotect=lambda b: b[::-1])
    ks.save({"OPENAI_API_KEY": "sk-secret-123", "EMPTY": "   "})
    raw = path.read_bytes()
    assert raw.startswith(DPAPI_MAGIC)
    assert b"sk-secret-123" not in raw
    assert ks.load() == {"OPENAI_API_KEY": "sk-secret-123"}
    ks.set_key("GEMINI_API_KEY", "AIza-test")
    assert ks.key_names() == ["GEMINI_API_KEY", "OPENAI_API_KEY"]
    ks.set_key("OPENAI_API_KEY", "")
    assert ks.load() == {"GEMINI_API_KEY": "AIza-test"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI only")
def test_windows_dpapi_roundtrip(tmp_path):
    ks = KeyStore(tmp_path / "real.dpapi", protect=dpapi_protect, unprotect=dpapi_unprotect)
    ks.save({"OPENAI_API_KEY": "sk-win-dpapi-test"})
    assert b"sk-win-dpapi-test" not in (tmp_path / "real.dpapi").read_bytes()
    assert ks.load() == {"OPENAI_API_KEY": "sk-win-dpapi-test"}


def test_overlay_model_draw_limits_ttl_and_secure_fields():
    clock = [100.0]
    m = OverlayModel(now=lambda: clock[0])

    # Password field protection
    m.set_secure_rects([(50, 50, 120, 30)])
    assert m.apply_line("box 60 55 40 20", 800, 600) == "draw_secure_field"
    assert m.apply_line('box 10 10 20 20 "Safe" @s', 800, 600) is None
    assert len(m.items) == 1

    # TTL expiry for non-kept items
    clock[0] = 107.0
    assert m.prune_expired() and m.items == []

    # Kept items survive TTL and respect MAX_KEPT_DRAWINGS
    for i in range(MAX_KEPT_DRAWINGS):
        assert m.apply_line(f"box 1 1 10 10 @k{i} keep", 800, 600) is None
    assert m.apply_line("box 1 1 10 10 @overflow keep", 800, 600) == "draw_limit"

    # Evicts oldest non-kept beyond MAX_ACTIVE_DRAWINGS
    for i in range(MAX_ACTIVE_DRAWINGS):
        assert m.apply_line(f"circle 10 10 5 @c{i}", 800, 600) is None
    assert len(m.items) == MAX_ACTIVE_DRAWINGS

    # Pause, ink.draw, answer, erase, clear
    m.paused = True
    assert m.apply_ink({"shape": "rect", "params": {"x": 1, "y": 1, "w": 5, "h": 5}}) == "draw_paused"
    m.paused = False
    assert m.apply_line('answer "## Guide\\nStep 1"', 800, 600) is None
    assert m.answer.visible and "Step 1" in m.answer.text
    ids = m.clear()
    assert ids and m.items == [] and not m.answer.visible


@asynccontextmanager
async def _hub_ws(cfg: Config):
    hub = Hub(cfg)
    async with serve(hub.websocket, "127.0.0.1", 0, origins=[None], max_size=8 << 20) as srv:
        port = srv.sockets[0].getsockname()[1]
        yield hub, f"ws://127.0.0.1:{port}/v1/session"


def test_winapp_client_confirmations_draw_voice_and_live(monkeypatch):
    del_cmd = "press shift+delete" if sys.platform == "win32" else "press cmd+delete"
    planner = FakeProvider(
        script=[
            'say "Heard you"\ndone "voice ok"\n',
            f"{del_cmd}\n",
            'done "deleted"\n',
            'answer "## Help\\nClick here"\nbox 10 10 40 20 "Here"\nclick 20 20\nsay "Look at the box"\n',
        ]
    )
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)
    monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: FakeDecider({"step_done": 1, "risk": 0}))
    monkeypatch.setattr("freefall.live.make_backend", lambda *_a, **_k: FakeLiveBackend())

    async def run():
        loop = asyncio.get_running_loop()
        cfg = Config(provider="openrouter:test", decider="fake", stt="fake:hello world", live_provider="fake:live")
        async with _hub_ws(cfg) as (hub, url):
            seen = {"said": [], "answers": [], "confirms": [], "live": [], "tasks": []}
            voice_done = asyncio.Event()
            confirm_done = asyncio.Event()
            draw_done = asyncio.Event()
            live_on = asyncio.Event()
            live_off = asyncio.Event()

            def fire(ev: asyncio.Event) -> None:
                loop.call_soon_threadsafe(ev.set)

            def on_confirm(_cid, summary, _cd, reply):
                seen["confirms"].append(summary)
                reply(True)

            def on_answer(text):
                seen["answers"].append(text)

            def on_say(text):
                seen["said"].append(text)
                if "Look" in text:
                    fire(draw_done)

            def on_task(d):
                seen["tasks"].append(d)
                if d.get("state") == "done" and d.get("title") == "hello world":
                    fire(voice_done)
                if d.get("state") == "done" and d.get("title") == "delete it":
                    fire(confirm_done)

            def on_live_state(d):
                seen["live"].append(d)
                if d.get("on"):
                    fire(live_on)
                elif len(seen["live"]) >= 2:
                    fire(live_off)

            app_cfg = WinAppConfig(
                brain_url=url,
                auto_serve=False,
                mode="dry-run",
                drive_consent=True,
                fps=5.0,
            )
            client = BrainSessionClient(
                app_cfg,
                AppCallbacks(
                    on_confirm=on_confirm,
                    on_answer=on_answer,
                    on_say=on_say,
                    on_task=on_task,
                    on_live_state=on_live_state,
                ),
            )
            # Bypass real MSS capture and OS input monitor for deterministic offline test.
            monkeypatch.setattr(client, "_start_monitor", lambda: None)

            async def fake_cap():
                client._last_frame = type("F", (), {"width": 640, "height": 480, "display": None})()
                from io import BytesIO
                from PIL import Image

                buf = BytesIO()
                Image.new("RGB", (640, 480), "white").save(buf, "JPEG")
                await client._send_media(1, buf.getvalue())
                await client._send_json("media.frame.meta", seq=1, width=640, height=480, display=1, scale=1.0)

            monkeypatch.setattr(client, "_capture_loop", fake_cap)
            client.start()
            try:
                for _ in range(100):
                    if client.connected and hub.sessions:
                        break
                    await asyncio.sleep(0.02)
                assert client.connected
                sess = next(iter(hub.sessions))
                assert sess.platform == "windows"
                assert {"draw", "draw.visible"} <= sess.capabilities

                # 1. Push-to-talk audio (loud PCM16 tone so VAD hears speech) + `say`
                import array
                import math

                samples = (int(8000 * math.sin(2 * math.pi * 220 * i / 24000)) for i in range(24000))
                tone = array.array("h", samples).tobytes()
                client.send_audio_chunk(tone)
                client.end_audio()
                await asyncio.wait_for(voice_done.wait(), 5)
                assert "Heard you" in seen["said"]

                # 2. Confirmations (Send/Delete/Pay)
                sess.mode = "drive"
                client.cfg.mode = "drive"
                client.send_text("delete it")
                await asyncio.wait_for(confirm_done.wait(), 5)
                assert seen["confirms"], "confirm.request must reach Confirmation UI"

                # 3. Guide + Draw + Answer Card + Spoken reply (`say`)
                sess.mode = "guide"
                client.cfg.mode = "guide"
                client.send_text("where is it")
                await asyncio.wait_for(draw_done.wait(), 5)
                assert any("Step" in a or "Click here" in a for a in seen["answers"])
                assert client.overlay.items, "draw command must populate OverlayModel"
                assert any("Look at the box" in s for s in seen["said"])

                # 4. Live mode toggle
                client.set_live(True)
                await asyncio.wait_for(live_on.wait(), 5)
                client.set_live(False)
                await asyncio.wait_for(live_off.wait(), 5)
                assert any(ev.get("on") is True for ev in seen["live"])
            finally:
                client.stop()

    asyncio.run(run())


def test_winmm_64bit_argtypes_and_empty_audio_guard(monkeypatch):
    from ctypes import wintypes

    from freefall.winapp.audio_win import _configure_winmm

    class _Fn:
        argtypes = None
        restype = None

    class _FakeWinMM:
        def __init__(self):
            for name in (
                "waveInOpen",
                "waveInPrepareHeader",
                "waveInAddBuffer",
                "waveInUnprepareHeader",
                "waveInStart",
                "waveInReset",
                "waveInClose",
            ):
                setattr(self, name, _Fn())

    fake = _FakeWinMM()
    _configure_winmm(fake)
    assert fake.waveInAddBuffer.argtypes[0] is wintypes.HANDLE
    assert fake.waveInAddBuffer.restype is wintypes.UINT
    assert fake.waveInOpen.restype is wintypes.UINT

    sent_calls: list[object] = []
    client = BrainSessionClient(WinAppConfig(auto_serve=False))
    monkeypatch.setattr(client, "_post_coro", lambda coro: (sent_calls.append(coro), coro.close()))
    assert client.end_audio() is False
    assert sent_calls == []

    # Real UserInputMonitor signature check on Windows (no unexpected keyword 'on_user')
    logs: list[str] = []
    mon_client = BrainSessionClient(WinAppConfig(auto_serve=False), AppCallbacks(on_log=logs.append))
    if sys.platform == "win32":
        import freefall.act.interrupt as intr

        captured: dict[str, object] = {}

        class _StubMonitor:
            def __init__(self, ks, on_user_input=None, on_kill=None):
                captured["on_user_input"] = on_user_input
                captured["on_kill"] = on_kill

            def start(self):
                captured["started"] = True

            def stop(self):
                pass

        monkeypatch.setattr(intr, "UserInputMonitor", _StubMonitor)
        mon_client._start_monitor()
        assert captured.get("started") is True
        assert callable(captured.get("on_user_input"))
        assert not any("unexpected keyword" in m for m in logs)



# ---- review findings on the first revision (pointer in Drive, push to talk, Esc twice, failed batch)
def _drive_client(monkeypatch, errors):
    from freefall.act.mapping import Mapping
    from freefall.types import DisplayGeometry

    client = BrainSessionClient(WinAppConfig(auto_serve=False, mode="drive"))
    client._last_frame = type(
        "F", (), {"width": 100, "height": 50, "t": 0.0, "display": DisplayGeometry(1, 0.0, 0.0, 200.0, 100.0, 1.0)}
    )()
    seen, sent = [], []

    class Exec:
        async def execute(self, cmd, frame):
            seen.append((cmd.verb, None if frame is None else Mapping.for_frame(frame).to_global(10, 10)))
            return type("R", (), {"error": errors.pop(0) if errors else None})()

    async def send(kind, **data):
        sent.append((kind, data))

    client._executor = Exec()
    monkeypatch.setattr(client, "_send_json", send)
    return client, seen, sent


def test_drive_pointer_commands_get_the_frame_mapping(monkeypatch):
    client, seen, sent = _drive_client(monkeypatch, [])
    asyncio.run(client._run_commands([{"cmd_id": "1", "line": "click 10 10", "mode": "drive"}]))
    assert seen == [("click", (21.0, 21.0))]  # the frame's geometry reached the executor
    assert sent[-1][1]["results"][0]["ok"] is True


def test_a_failed_command_stops_the_rest_of_the_batch(monkeypatch):
    client, seen, sent = _drive_client(monkeypatch, ["pointer command without a frame mapping"])
    cmds = [{"cmd_id": "1", "line": "click 10 10", "mode": "drive"}, {"cmd_id": "2", "line": 'type "x"', "mode": "drive"}]
    asyncio.run(client._run_commands(cmds))
    assert [v for v, _ in seen] == ["click"]  # the typing never ran
    results = sent[-1][1]["results"]
    assert results[0]["ok"] is False and results[1]["ok"] is False and "skipped" in results[1]["error"]


def test_push_to_talk_sends_the_release_point_with_the_end_event(monkeypatch):
    import freefall.winapp.session_client as sc

    client = BrainSessionClient(WinAppConfig(auto_serve=False))
    sent = []

    async def send(kind, **data):
        sent.append((kind, data))

    monkeypatch.setattr(client, "_send_json", send)
    monkeypatch.setattr(client, "_post_coro", lambda coro: asyncio.run(coro))
    monkeypatch.setattr(sc, "_cursor_point", lambda: {"x": -300, "y": 40})  # a monitor left of the main one
    client._talk_bytes = 100
    assert client.end_audio() is True
    end = [d for k, d in sent if k == "input.audio.end"][0]
    assert end == {"pointer": {"x": -300, "y": 40}}


def test_double_escape_uses_a_kill_switch_method_that_exists():
    from freefall.safety.killswitch import KillSwitch

    ks = KillSwitch()
    assert not hasattr(ks, "stop") and callable(ks.trigger)  # the app calls trigger(), never stop()
    ks.trigger("Esc twice")
    assert ks.stopped


def test_bad_command_in_drive_stops_later_typing_in_batch(monkeypatch):
    client, seen, sent = _drive_client(monkeypatch, [])
    cmds = [
        {"cmd_id": "1", "line": "click 150 10", "mode": "drive"},
        {"cmd_id": "2", "line": 'type "x"', "mode": "drive"},
    ]
    asyncio.run(client._run_commands(cmds))
    assert seen == []
    results = sent[-1][1]["results"]
    assert results[0]["ok"] is False and results[0]["error"] == "bad_command"
    assert results[1]["ok"] is False and "skipped" in results[1]["error"]


def test_rejected_guide_command_stops_later_commands_in_batch(monkeypatch):
    client, seen, sent = _drive_client(monkeypatch, [])
    client.cfg.mode = "guide"
    cmds = [
        {"cmd_id": "1", "line": 'type "x"', "mode": "guide"},
        {"cmd_id": "2", "line": "box 10 10 20 20", "mode": "guide"},
    ]
    asyncio.run(client._run_commands(cmds))
    assert seen == []
    assert client.overlay.items == []
    results = sent[-1][1]["results"]
    assert results[0]["ok"] is False and results[0]["error"] == "bad_command"
    assert results[1]["ok"] is False and "skipped" in results[1]["error"]
