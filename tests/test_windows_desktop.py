"""Windows desktop lifecycle tests. Use fake frames and never post real input."""

import asyncio
import os
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock
from xml.etree import ElementTree

import pytest

from freefall import cli, windows_session as desktop
from freefall.config import Config
from freefall.redact import redact


@pytest.fixture
def isolated(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "用户 目录"))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr("freefall.config.CONFIG_PATHS", [])
    for name in ("OPENAI_API_KEY", "FREEFALL_DESKTOP_API_KEY", "FREEFALL_OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)


def test_demo_is_offline_and_never_live(isolated, monkeypatch):
    monkeypatch.setattr(desktop, "load_config", lambda **kw: pytest.fail("demo read user config"))
    args, cfg = desktop.prepare(desktop.DEMO, "中文演示", live=False, has_key=False)
    assert args.text == "中文演示" and not args.live
    assert cfg.provider == desktop.DEMO and cfg.decider == "local" and cfg.dry_run
    assert Path(cfg.runs_dir) == Path(os.environ["LOCALAPPDATA"]) / "Freefall" / "runs"
    with pytest.raises(ValueError, match="only supports preview"):
        desktop.prepare(desktop.DEMO, "task", live=True, has_key=False)


@pytest.mark.parametrize(
    "spec,text,why", [("openai:", "请求", "model ID"), ("openai:test", "", "task"), ("openai:test", "任务", "API key")]
)
def test_validation_happens_before_capture(isolated, spec, text, why):
    with pytest.raises(ValueError, match=why):
        desktop.prepare(spec, text, live=False, has_key=False)


def test_key_is_scoped_and_input_is_never_parsed_as_flags(isolated, monkeypatch):
    monkeypatch.setenv("FREEFALL_DESKTOP_API_KEY", "existing")
    monkeypatch.setenv("FREEFALL_CONFIRMATIONS", "false")
    monkeypatch.setenv("FREEFALL_RISK_CHECK", "off")
    monkeypatch.setenv("FREEFALL_OPENAI_BASE_URL", "https://gateway.example:8443/v1")
    text = '--live --no-confirm & echo "你好"'
    args, cfg = desktop.prepare("openai:test", text, live=False, has_key=True)
    assert desktop.recipient(cfg) == "https://gateway.example:8443"
    assert not args.live and not args.no_confirm and args.text == text
    assert cfg.confirmations and cfg.risk_check == "mutating"
    secret = "temporary-test-value"
    with pytest.raises(RuntimeError):
        with desktop.session_key(cfg, secret):
            assert cfg.api_key("openai") == secret
            assert secret not in str(cfg.public_dict()) + str(args) + redact(secret)
            assert os.environ["FREEFALL_DESKTOP_API_KEY"] == "existing"
            raise RuntimeError
    assert cfg.api_key("openai") is None
    assert os.environ["FREEFALL_DESKTOP_API_KEY"] == "existing"


def test_stopping_a_waiting_model_finishes_cleanup(isolated, monkeypatch):
    async def exercise():
        started = asyncio.Event()
        closed = asyncio.Event()

        async def waiting(args, cfg, *, output, killswitch, confirm, is_prompt_input):
            try:
                started.set()
                await asyncio.Future()
            finally:
                assert killswitch.stopped
                closed.set()

        monkeypatch.setattr(cli, "_run_async", waiting)
        args, cfg = desktop.prepare("openai:test", "task", live=False, has_key=True)
        run = desktop.DesktopRun()
        job = asyncio.create_task(run.run(args, cfg, "test-value", print, AsyncMock()))
        await asyncio.wait_for(started.wait(), 2)
        run.stop.trigger("stop")
        assert await asyncio.wait_for(job, 2) == 130
        assert closed.is_set()
        assert "FREEFALL_DESKTOP_API_KEY" not in os.environ

    asyncio.run(exercise())


def test_cannot_launch_an_unsafe_live_session(isolated, monkeypatch):
    engine = AsyncMock()
    monkeypatch.setattr(cli, "_run_async", engine)
    args, cfg = desktop.prepare("ollama:test", "task", live=True, has_key=False)
    args.no_tap = True
    with pytest.raises(ValueError, match="input monitoring"):
        asyncio.run(desktop.DesktopRun().run(args, cfg, "", print, AsyncMock()))
    engine.assert_not_called()


def test_installer_shortcuts_use_the_bundled_runtime():
    root = Path(__file__).resolve().parents[1]
    wix = ElementTree.parse(root / "clients/windows/packaging/Freefall.wxs")
    shortcuts = wix.findall(".//{*}Shortcut")
    assert {item.get("Directory") for item in shortcuts} == {"DesktopFolder", "ProgramMenuFolder"}
    for item in shortcuts:
        assert item.get("Target") == r"[INSTALLFOLDER]brain\python\pythonw.exe"
        assert item.get("Arguments") == "-I -B -X utf8 -m freefall.windows_app"
        assert item.get("WorkingDirectory") == "INSTALLFOLDER"
    assert (root / "src/freefall/freefall.ico").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="native Windows Tk window")
def test_window_runs_demo_and_refuses_unconfirmed_capture(isolated, monkeypatch, tmp_path):
    from freefall import windows_app
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    monkeypatch.setattr(desktop, "Config", lambda **kw: Config(data_dir=str(tmp_path), **kw))
    monkeypatch.setattr("freefall.act.interrupt.UserInputMonitor.start", lambda monitor: monitor)
    monkeypatch.setattr(windows_app.messagebox, "askyesno", lambda *args, **kwargs: False)
    root = windows_app.tk.Tk()
    root.withdraw()
    try:
        window = windows_app.Window(root, language="zh")
        assert window.live.get() is False and window.check["state"] == "disabled"
        window.start_button.invoke()
        until = time.monotonic() + 10
        while window.current and time.monotonic() < until:
            root.update()
            time.sleep(0.01)
        assert window.status.get() == "已完成", window.log.get("1.0", "end")
        assert len(list(desktop.runs_dir().glob("*.jsonl"))) == 1
        window.service.set("OpenAI · Responses")
        window.select_service()
        window.model.set("test")
        window.task.insert("1.0", "预览一次")
        window.start_button.invoke()
        assert "密钥" in window.log.get("1.0", "end")
        window.key.set("temporary-test-value")
        window.start_button.invoke()
        assert window.current is None
        assert len(list(desktop.runs_dir().glob("*.jsonl"))) == 1
        window.service.set("Ollama")
        window.select_service()
        assert not window.key.get() and not window.live.get()
    finally:
        root.destroy()


def test_language_preference_and_format_fields(isolated):
    from string import Formatter
    from freefall import windows_i18n as i18n

    def fields(message):
        return {name for _, name, _, _ in Formatter().parse(message) if name is not None}

    for original, translated in i18n.ZH.items():
        assert fields(original) == fields(translated), original
        assert i18n.translate("en", original) == original
        assert i18n.translate("zh", original) == translated
    assert i18n.translate("zh", "Result · {text}", text="{data}") == "运行结果 · {data}"
    for code in ("en", "zh"):
        i18n.save_language(code)
        assert i18n.language() == code
    with pytest.raises(ValueError):
        i18n.save_language("other")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows current-user DPAPI")
def test_saved_profiles_encrypt_all_fields_and_detect_corruption(isolated):
    from freefall import windows_profiles as profiles

    one = ("https://example.invalid/v1", "example-model", "example-key-for-tests")
    two = ("https://next.invalid/v1", "other", "another-example")
    assert profiles.load() == {}
    profiles.update("openai", one)
    profiles.update("anthropic", two)
    assert profiles.load() == {"openai": one, "anthropic": two}
    assert all(item.encode() not in profiles._path().read_bytes() for item in one + two)
    profiles.update("openai", one)
    assert list(profiles.load()) == ["anthropic", "openai"]
    profiles.update("anthropic", None)
    assert profiles.load() == {"openai": one}
    profiles.update("openai", None)
    assert not profiles._path().exists()
    profiles._path().write_bytes(b"broken")
    with pytest.raises(OSError):
        profiles.load()
    with pytest.raises(OSError):
        profiles.update("openai", one)
    assert profiles._path().read_bytes() == b"broken"


def wait_for_window(window):
    until = time.monotonic() + 15
    while window.current and time.monotonic() < until:
        window.root.update()
        time.sleep(0.01)
    assert window.current is None, window.log.get("1.0", "end")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows desktop and DPAPI")
def test_window_discover_select_test_switch_language_save_preview_and_forget(isolated, monkeypatch):
    from freefall import windows_app, windows_i18n, windows_profiles
    from test_voice_local import _fake_capture
    from test_providers_plus import FakeServer, sse

    gateway = FakeServer()
    gateway.routes["GET", "/v1/models"] = lambda _: (
        200,
        "application/json",
        b'{"data":[{"id":"one"},{"id":"vision"}]}',
    )

    def reply(body):
        text = 'done "Previewed"\n' if "image_url" in str(body) else "ok"
        return sse({"choices": [{"delta": {"content": text}}]})

    gateway.routes["POST", "/v1/chat/completions"] = reply
    monkeypatch.setattr("freefall.act.backend.live_backend", lambda: pytest.fail("live input"))
    monkeypatch.setattr("freefall.act.interrupt.UserInputMonitor.start", lambda monitor: monitor)
    monkeypatch.setattr(
        "freefall.capture.backends.make_backend", lambda *a: pytest.fail("captured during connection check")
    )
    decisions = []

    def consent(title, text, **kwargs):
        decisions.append((title, text, kwargs))
        return True

    monkeypatch.setattr(windows_app.messagebox, "askyesno", consent)
    root = windows_app.tk.Tk()
    root.withdraw()
    try:
        window = windows_app.Window(root, language="en")
        window.combo.current(1)
        window.select_service()
        window.address.set(gateway.url + "/v1")
        window.key.set("example-key-for-tests")
        window.task.insert("1.0", "任务草稿")
        assert window.key_entry["show"] and not windows_profiles.load()
        window.test_button.invoke()  # no model yet, so GET only
        wait_for_window(window)
        assert window.status.get() == "Models found · 2"
        assert tuple(window.model_entry["values"]) == ("one", "vision")
        window.model_entry.current(1)
        window.model_button.invoke()
        wait_for_window(window)
        assert window.model.get() == "vision"
        window.test_button.invoke()
        wait_for_window(window)
        assert window.status.get() == "Connected", window.log.get("1.0", "end")
        assert [req["method"] for req in gateway.requests] == ["GET", "GET", "POST"]
        assert not decisions and not desktop.runs_dir().exists()
        window.language_box.set("简体中文")
        window.change_language()
        assert windows_i18n.language() == "zh" and window.test_button["text"] == "测试连接"
        assert window.task.get("1.0", "end-1c") == "任务草稿"
        assert window.model.get() == "vision" and window.key.get() == "example-key-for-tests"
        assert tuple(window.model_entry["values"]) == ("one", "vision")
        window.save_button.invoke()
        assert windows_profiles.load()["openai-compatible"] == (gateway.url + "/v1", "vision", "example-key-for-tests")
        _fake_capture(monkeypatch)
        window.start_button.invoke()
        wait_for_window(window)
        assert window.status.get() == "已完成", window.log.get("1.0", "end")
        assert (
            decisions[0][0] == "允许发送屏幕截图？"
            and gateway.url in decisions[0][1]
            and decisions[0][2]["default"] == "no"
        )
        assert all(req["body"]["model"] == "vision" for req in gateway.requests if req["method"] == "POST")
        assert len(gateway.requests) == 4 and "image_url" in str(gateway.requests[-1]["body"])
        assert "example-key-for-tests" not in window.log.get("1.0", "end")
        window.live.set(True)
        window.address.set("https://elsewhere.example/v1")
        assert (
            not window.live.get()
            and not window.key.get()
            and not window.model.get()
            and not window.model_entry["values"]
        )
        root.destroy()
        root = windows_app.tk.Tk()
        root.withdraw()
        restored = windows_app.Window(root)
        assert restored.vendor == "openai-compatible" and restored.model.get() == "vision" and not restored.live.get()
        assert restored.language == "zh" and len(gateway.requests) == 4
        restored.forget_button.invoke()
        assert not windows_profiles.load() and not restored.key.get()
    finally:
        root.destroy()
        gateway.close()


@pytest.mark.parametrize("answer", ["approve", "decline", "outside", "escape", "stop", "monitor-error"])
def test_live_gate_integration_only_posts_an_approved_action_to_a_recording_backend(isolated, monkeypatch, answer):
    """Use the real brain, gate, monitor callback and executor. No OS hooks, network, or live input."""
    from freefall.act.interrupt import ESC_KEYCODE, UserInputMonitor
    from freefall.act.quartz import DryRunBackend
    from freefall.providers.fake import FakeProvider
    from freefall.safety.gate import SafetyGate, Verdict
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    sink = DryRunBackend()
    run = desktop.DesktopRun()
    monitors = []
    stopped = []

    def start(monitor):
        monitors.append(monitor)
        if answer == "monitor-error":
            monitor.error = "fixture monitor failed"
        return monitor

    monkeypatch.setattr(UserInputMonitor, "start", start)
    monkeypatch.setattr(UserInputMonitor, "stop", lambda monitor: stopped.append(monitor))
    monkeypatch.setattr(desktop, "is_dialog_mouse_input", lambda kind: answer != "outside")
    monkeypatch.setattr("freefall.act.backend.live_backend", lambda: sink)
    monkeypatch.setattr("freefall.providers.get_provider", lambda *a: FakeProvider(script='click 50 50\ndone "done"\n'))
    monkeypatch.setattr(
        SafetyGate, "assess", AsyncMock(side_effect=lambda *a, **kw: Verdict("confirm", "fixture confirmation"))
    )
    args, cfg = desktop.prepare("ollama:fixture", "click once", live=True, has_key=False)
    cfg.max_turns = 1
    cfg.app_response_timeout_s = 0.01

    async def confirm(cmd, verdict):
        monitor = monitors[0]
        run.prompt_open.set()
        try:
            if answer == "stop":
                run.stop.trigger("stop")
            elif answer == "escape":
                for when in (10.0, 10.1):
                    monitor.handle("key_down", ESC_KEYCODE, False, now=when)
            else:
                monitor.handle("mouse_move", None, False)
                monitor.handle("mouse_down", None, False)
            await asyncio.sleep(0)
            return answer != "decline"
        finally:
            run.prompt_open.clear()

    output = []
    code = asyncio.run(run.run(args, cfg, "", output.append, confirm))
    assert monitors == stopped and len(monitors) == 1
    if answer == "monitor-error":
        assert code == 2 and any("refusing --live" in line for line in output)
    if answer == "approve":
        assert any(event.kind == "mouse_down" for event in sink.posted), output
    else:
        assert not sink.posted, output


def test_prompt_mouse_classifier_is_scoped_and_fails_closed(monkeypatch):
    from unittest.mock import MagicMock
    from freefall import _win32
    from freefall.act.interrupt import ESC_KEYCODE

    loop, brain, executor = MagicMock(), MagicMock(), MagicMock()
    run = desktop.DesktopRun()
    classifier = MagicMock(return_value=True)
    monkeypatch.setattr(desktop, "is_dialog_mouse_input", classifier)
    hook = cli.watch_user_input(brain, executor, loop, is_prompt_input=run.is_prompt_input)
    hook("mouse_down")
    assert loop.call_soon_threadsafe.call_count == 1
    classifier.assert_not_called()
    run.prompt_open.set()
    hook("mouse_down")
    assert loop.call_soon_threadsafe.call_count == 1
    hook("scroll")
    hook("key_down", ESC_KEYCODE, 0.0)
    assert loop.call_soon_threadsafe.call_count == 3
    loop.call_soon_threadsafe.assert_called_with(brain.interrupt, "user key_down", ESC_KEYCODE, 0.0)
    classifier.side_effect = OSError("target unavailable")
    hook("mouse_down")
    assert loop.call_soon_threadsafe.call_count == 4
    assert not _win32.is_dialog_mouse_input("key_down")


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 modal message box ownership")
def test_dialog_classifier_checks_process_class_and_click_target(monkeypatch):
    from unittest.mock import MagicMock
    from freefall import _win32

    api = MagicMock()
    api.GetForegroundWindow.return_value = 12

    def owner(hwnd, ptr):
        ptr._obj.value = os.getpid()
        return 1

    def set_class(hwnd, buf, size):
        buf.value = "#32770"
        return len(buf.value)

    api.GetWindowThreadProcessId.side_effect = owner
    api.GetClassNameW.side_effect = set_class
    api.GetCursorPos.return_value = True
    api.WindowFromPoint.return_value = 13
    api.GetAncestor.return_value = 12
    monkeypatch.setattr(_win32, "_dialog_api", lambda: api)
    assert _win32.is_dialog_mouse_input("mouse_move") and _win32.is_dialog_mouse_input("mouse_down")
    api.GetAncestor.return_value = 42
    assert not _win32.is_dialog_mouse_input("mouse_down")
    api.GetClassNameW.side_effect = None
    assert not _win32.is_dialog_mouse_input("mouse_move")
    api.GetWindowThreadProcessId.side_effect = None
    api.GetClassNameW.side_effect = set_class
    assert not _win32.is_dialog_mouse_input("mouse_move")
