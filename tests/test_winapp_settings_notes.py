"""Windows app: saved settings, local probes, auto setup, hotkeys, Markdown, notes recorder, UI smoke."""

import sys

import pytest

from freefall.notes import NoteWriter
from freefall.winapp import settings as ws
from freefall.winapp.audio_win import parse_hotkey
from freefall.winapp.markdown import parse_markdown
from freefall.winapp.recorder import RATE, NoteRecorder
from freefall.winapp.session_client import WinAppConfig


def test_settings_round_trip_and_cleanup(tmp_path):
    p = tmp_path / "winapp.json"
    ws.save({"provider": "groq:x", "decider": "off", "stt": "local", "hotkey": "ctrl+alt+space", "evil": 1}, p)
    got = ws.load(p)
    assert got["provider"] == "groq:x" and got["decider"] == "" and got["stt"] == "" and "evil" not in got
    assert ws.load(tmp_path / "missing.json") == {}
    p.write_text("not json", encoding="utf-8")
    assert ws.load(p) == {}


def test_settings_apply_falls_back_when_mode_unsupported(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    cfg = WinAppConfig()
    ws.apply_to(cfg, {"mode": "background", "speak_replies": False})
    assert cfg.mode == "dry-run" and cfg.speak_replies is False


def test_probes_use_fake_fetch():
    def fetch(url, timeout):
        if url.endswith("/api/tags"):
            return {"models": [{"name": "llama3"}]}
        raise OSError("down")

    o, w = ws.probe_local(fetch=fetch)
    assert o.up and o.models == ["llama3"] and o.badge == "running"
    assert not w.up and w.badge == "not running"


def test_auto_setup_picks_from_single_keys(monkeypatch):
    got = ws.auto_setup("", "", {"GROQ_API_KEY": "k"})
    assert got[0].startswith("groq:") and got[1].startswith("groq:")
    assert ws.auto_setup("", "", {"GNANI_API_KEY": "k"})[1].startswith("gnani")
    assert ws.auto_setup("anthropic:x", "gemini", {"GROQ_API_KEY": "k"}) == ("anthropic:x", "gemini")  # explicit wins


def test_hotkey_parse():
    assert parse_hotkey("ctrl+alt+space") == (0x11, 0x12, 0x20)
    assert parse_hotkey("space") is None and parse_hotkey("ctrl+nope") is None and parse_hotkey("ctrl+f5")


def test_markdown_subset():
    out = parse_markdown("# Title\n- one **bold** and `code`\n```\nx = 1\n```")
    tags = [t for _, t in out]
    assert ("Title\n", "h") in out and ("bold", "bold") in out and ("code", "code") in out
    assert "bullet" in tags and ("x = 1\n", "code") in out


def test_note_recorder_pieces_and_summary(tmp_path):
    heard = iter(["we should follow up with Dana", "second part of the meeting"])
    rec = NoteRecorder(NoteWriter(tmp_path), lambda pcm: next(heard), context=lambda: "Teams", piece_seconds=1)
    rec.start("Standup")
    second = b"\x00\x01" * RATE
    rec.feed(second)
    rec.feed(second)  # two pieces of 1 s each, well past a push-to-talk free of caps
    path = rec.stop()
    text = path.read_text(encoding="utf-8")
    assert "Active window: Teams" in text and "follow up with Dana" in text and "second part" in text
    assert not rec.recording and rec.stop() is None


@pytest.mark.skipif(sys.platform != "win32", reason="Tk + Win32 desktop app")
def test_desktop_app_builds(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    tk = pytest.importorskip("tkinter")
    try:
        from freefall.winapp.ui import FreefallDesktopApp

        app = FreefallDesktopApp(WinAppConfig(auto_serve=False), minimized=True)
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    try:
        assert "background" not in [k for k, b in app._mode_btns.items() if str(b["state"]) == "normal"]
        app._remember_turn("Open Notepad", "Opened it")
        assert "Open Notepad" in app.memory.snapshot()["summary"]
    finally:
        app.quit()
