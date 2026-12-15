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


def test_settings_apply_restores_saved_choices():
    cfg = WinAppConfig()
    ws.apply_to(cfg, {"mode": "guide", "speak_replies": False})
    assert cfg.mode == "guide" and cfg.speak_replies is False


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
        app._remember_turn("Open Notepad", "Opened it")
        assert "Open Notepad" in app.memory.snapshot()["summary"]
    finally:
        app.quit()


# ---- theme: light/dark, a pickable accent, recolouring a live window
def test_theme_builds_light_dark_and_custom_accent():
    from freefall.winapp import theme as th

    d, l = th.build("dark", "teal"), th.build("light", "teal")
    assert d["DARK"] and not l["DARK"] and d["BG"] != l["BG"]
    assert th.build("system", system_dark=False)["DARK"] is False
    assert th.valid_accent("#abcdef") == "#ABCDEF" and th.valid_accent("nope") == "teal"
    custom = th.build("dark", "#FF0000")
    assert custom["ACCENT"].startswith("#") and custom["ACCENT"] != d["ACCENT"]
    # white text on the light-theme accent must stay readable
    assert th.build("light", "#FFFF00")["ON_ACCENT"] in ("#FDFDFD", "#06201C")


def test_theme_values_are_distinct_so_recolouring_is_unambiguous():
    from freefall.winapp import theme as th

    for mode in ("dark", "light"):
        for accent in ("teal", "indigo", "orange", "rose", "#FFFF00", "#101010"):
            t = th.build(mode, accent)
            vals = [v.lower() for k, v in t.items() if isinstance(v, str) and v.startswith("#") and k not in ("ALLOW", "ALLOW_HOVER", "ACCENT_NAME")]
            assert len(vals) == len(set(vals)), f"two {mode}/{accent} tokens share a colour"


def test_settings_keep_a_valid_theme_and_accent():
    assert ws.sanitize({"theme": "light", "accent": "#00ff00"}) == {"theme": "light", "accent": "#00FF00"}
    assert "theme" not in ws.sanitize({"theme": "neon"})
    assert ws.sanitize({"accent": "bogus"}) == {"accent": "teal"}


def test_switching_theme_recolours_a_live_window(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    tk = pytest.importorskip("tkinter")
    try:
        from freefall.winapp import ui

        app = ui.FreefallDesktopApp(WinAppConfig(auto_serve=False, theme="dark"), minimized=True)
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    try:
        dark_bg = str(app.root.cget("bg")).lower()
        app.set_theme(mode="light", accent="indigo")
        assert str(app.root.cget("bg")).lower() == ui.SURFACE.lower() != dark_bg
        assert app.cfg.theme == "light" and app.cfg.accent == "indigo"
        assert ws.load()["theme"] == "light"
    finally:
        app.quit()


def test_humanize_step_reads_like_a_sentence():
    from freefall.winapp.ui import humanize_step

    assert humanize_step("click 120 340") == "Click at 120, 340"
    assert humanize_step('type "Jev"') == 'Type "Jev"'
    assert humanize_step("key ctrl+s") == "Press ctrl+s"
    assert humanize_step("") == "Working"


def test_step_list_follows_a_task(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    tk = pytest.importorskip("tkinter")
    try:
        from freefall.winapp import ui

        app = ui.FreefallDesktopApp(WinAppConfig(auto_serve=False), minimized=True)
    except tk.TclError as exc:
        pytest.skip(f"no display: {exc}")
    try:
        app._on_task({"state": "running", "title": "Search for Jev"})
        app._on_step("click 10 20", "now", 0.0)
        app._on_step("click 10 20", "done", 1.1)
        app._on_step('type "Jev"', "now", 0.0)
        assert [s["state"] for s in app._steps] == ["done", "now"]
        assert len(app._steps_box.winfo_children()) == 2
        app._on_task({"state": "running", "title": "Another task"})  # a new task starts a fresh list
        assert app._steps == []
    finally:
        app.quit()
