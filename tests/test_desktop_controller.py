"""Exercise the desktop controller without an interactive display, model, or desktop input."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from freefall import cli, windows_session as desktop
from freefall.commands import parse_line


class Value:
    """The small Tk variable contract used by the controller, including edit notifications."""

    def __init__(self, value=""):
        self.value = value
        self.callback = None

    def set(self, value):
        self.value = value
        if self.callback:
            self.callback()

    def get(self, *_):
        return self.value

    def trace_add(self, kind, callback):
        assert kind == "write"
        self.callback = callback


def text_box(*_, **kwargs):
    field = MagicMock()
    content = Value()
    field.get = content.get
    field.insert = lambda index, text, *args: content.set(content.get() + text)
    field.delete = lambda *_: content.set("")
    return field


@pytest.fixture
def window(tmp_path, monkeypatch):
    # Load a separate copy with a tiny fake Tk surface, leaving native Tk and the
    # Windows-only integration tests untouched. No Tcl runtime or display required.
    tk = MagicMock()
    tk.StringVar = tk.BooleanVar = Value
    tk.Text = text_box
    tk.ttk.Combobox.side_effect = lambda *a, **kw: MagicMock()
    for widget in (tk.Label, tk.Button, tk.Frame, tk.Entry, tk.Checkbutton):
        widget.side_effect = lambda *a, **kw: MagicMock()
    spec = importlib.util.find_spec("freefall.windows_app")
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setitem(sys.modules, "PIL.ImageTk", MagicMock())
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ImageTk", MagicMock())
    monkeypatch.setattr("freefall.config.CONFIG_PATHS", [])
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("FREEFALL_OPENAI_BASE_URL", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    root = MagicMock()
    root.winfo_screenheight.return_value = 768
    root.winfo_screenwidth.return_value = 1366
    root.winfo_fpixels.return_value = 96
    view = module.Window(root, language="en")
    view.service.set("OpenAI · Responses")
    view.select_service()
    view.key.set("example-only-value")
    view.task.insert("1.0", "Read the window")
    yield view, tk.messagebox
    if view.current:
        view.stop()
        drain(view)


def drain(view):
    until = time.monotonic() + 5
    while view.current and not view.closing and time.monotonic() < until:
        view.poll()
        time.sleep(0.005)
    assert view.current is None, view.log.get()


def test_discovery_filtering_and_language_switch_keep_the_selected_profile(window, monkeypatch):
    view, dialog = window
    names = ["vision-a", "vision-b", "language-only"]
    fetch = AsyncMock(return_value=names)
    ping = AsyncMock(return_value=(True, "ok"))
    monkeypatch.setattr(desktop, "fetch_models", fetch)
    monkeypatch.setattr(cli, "_ping", ping)
    view.check_connection(models=True)
    drain(view)
    assert view.model.get() == "vision-a"
    view.model.set("visiON")
    view.filter_models()
    view.model_entry.configure.assert_called_with(values=names[:2])
    view.model.set("vision-b")
    view.filter_models()
    view.model_entry.configure.assert_called_with(values=names)
    view.check_connection()
    drain(view)
    assert view.status.get() == "Connected" and ping.await_args.args[0] == "openai:vision-b"
    assert "example-only-value" not in view.log.get()
    view.language_box.get.return_value = "简体中文"
    view.change_language()
    assert view.language == "zh" and view.task.get() == "Read the window"
    assert view.spec() == "openai:vision-b" and view.key.get() == "example-only-value"
    view.live.set(True)
    view.address.set("https://example.invalid/api/v1")
    assert not view.key.get() and not view.model.get() and not view.live.get()
    view.check_connection()
    assert "密钥" in view.log.get()
    dialog.askyesno.assert_not_called()
    assert fetch.await_count == 1 and ping.await_count == 1


def test_connection_errors_and_manual_fallback_do_not_share_a_frame(window, monkeypatch):
    view, dialog = window
    monkeypatch.setattr(desktop, "fetch_models", AsyncMock(side_effect=desktop.ProviderError("HTTP 404")))
    view.check_connection()
    drain(view)
    assert view.status.get() == "Fetch failed" and "type a model id" in view.log.get().lower()
    view.model.set("manual")
    monkeypatch.setattr(cli, "_ping", AsyncMock(return_value=(False, "FAIL HTTP 401 example-only-value")))
    view.check_connection()
    drain(view)
    assert view.status.get() == "Test failed" and "401" in view.log.get()
    assert "example-only-value" not in view.log.get()
    dialog.askyesno.assert_not_called()


@pytest.mark.parametrize(
    "outcome,status",
    [
        ("done", "Completed"),
        ("asked", "Needs input"),
        ("max_turns", "Turn limit reached"),
        ("unverified", "Unverified"),
        ("error", "Run failed"),
    ],
)
def test_task_lifecycle_and_confirmation_default_to_no(window, monkeypatch, outcome, status):
    view, dialog = window
    view.model.set("fixture")
    view.live.set(True)
    view.update_mode()
    dialog.askyesno.side_effect = [True, False]

    async def fake_run(args, cfg, *, output, killswitch, confirm, is_prompt_input):
        assert args.live and cfg.stt_language == "en" and cfg.confirmations
        assert not await confirm(parse_line("click 1 1"), SimpleNamespace(reason="Confirm this click"))
        output("capture: fixture display 1 640x480 px")
        output("cmd 1.1  click 1 1")
        output('say: "test answer"')
        output("  DENIED click 1 1")
        output(f"result: {outcome} after 1 turn(s)")
        return int(outcome == "error")

    monkeypatch.setattr(cli, "_run_async", fake_run)
    view.start()
    drain(view)
    assert view.status.get() == status, view.log.get()
    assert not view.live.get() and "test answer" in view.log.get()
    assert dialog.askyesno.call_count == 2
    assert all(call.kwargs["default"] == "no" for call in dialog.askyesno.call_args_list)


def test_cancelling_a_probe_and_declining_screen_sharing(window, monkeypatch):
    view, dialog = window

    async def waiting(cfg):
        await asyncio.Future()

    monkeypatch.setattr(desktop, "fetch_models", waiting)
    view.check_connection(models=True)
    view.stop()
    drain(view)
    assert view.status.get() == "Stopped"
    view.model.set("vision")
    engine = AsyncMock()
    monkeypatch.setattr(cli, "_run_async", engine)
    dialog.askyesno.return_value = False
    view.start()
    engine.assert_not_called()
    view.close()
    view.root.destroy.assert_called_once()
