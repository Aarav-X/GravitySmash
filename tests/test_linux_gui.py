import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

GUI = Path(__file__).resolve().parents[1] / "clients" / "linux" / "gui" / "freefall_gui.py"
GUI_PYTHON = shutil.which("python3") or "/usr/bin/python3"


def gui_ready() -> bool:
    if not Path(GUI_PYTHON).exists():
        return False
    code = (
        "import gi\n"
        "gi.require_version('Gtk', '4.0')\n"
        "gi.require_version('Adw', '1')\n"
        "from gi.repository import Gtk, Adw\n"
    )
    proc = subprocess.run([GUI_PYTHON, "-c", code], capture_output=True, timeout=30)
    return proc.returncode == 0


if not gui_ready():
    pytest.skip("GTK4 Python bindings unavailable", allow_module_level=True)


PRELUDE = textwrap.dedent(
    f"""
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("freefall_linux_gui_test", Path({str(GUI)!r}))
    gui = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gui)

    class DummyWindow:
        _cancel_continuous_timer = gui.MainWindow._cancel_continuous_timer
        _disable_continuous = gui.MainWindow._disable_continuous
        _sync_continuous_ui = gui.MainWindow._sync_continuous_ui
        _schedule_continuous_listen = gui.MainWindow._schedule_continuous_listen
        _continuous_listen = gui.MainWindow._continuous_listen
        _on_session_done = gui.MainWindow._on_session_done
        _on_session_line = gui.MainWindow._on_session_line
        _on_record_done = gui.MainWindow._on_record_done

        def __init__(self, phase="running"):
            self.phase = phase
            self.current_proc = object()
            self.cancel_requested = False
            self.session_stopped = False
            self.active_mode = "drive"
            self.continuous = True
            self.continuous_timer = 0
            self.record_note = ""
            self.tmp_wav = None
            self.events = []
            self.started = 0

        def _finish_activity(self, *args):
            self.events.append(("finish", args))

        def _update_busy_ui(self):
            self.events.append(("ui",))

        def _cleanup_wav(self):
            self.tmp_wav = None

        def _append_log(self, text):
            self.events.append(("log", text))

        def _redact(self, text):
            return text

        def start_voice(self):
            self.started += 1

    scheduled = []
    removed = []
    gui.GLib.timeout_add = lambda ms, callback: (scheduled.append((ms, callback)) or 42 + len(scheduled))
    gui.GLib.source_remove = lambda timer: removed.append(timer)
    """
)


def run_gui(body: str) -> None:
    proc = subprocess.run(
        [GUI_PYTHON, "-c", PRELUDE + textwrap.dedent(body)], capture_output=True, text=True, timeout=30
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_continuous_session_listens_again_after_finishing():
    run_gui(
        """
        window = DummyWindow()
        assert window._on_session_done(0) is False
        assert window.phase == "idle"
        assert window.continuous is True
        assert scheduled and scheduled[-1][0] == 500
        assert scheduled[-1][1]() is False
        assert window.started == 1
        """
    )


def test_failed_session_keeps_continuous_voice_listening():
    run_gui(
        """
        window = DummyWindow()
        assert window._on_session_done(1) is False
        assert window.phase == "idle"
        assert window.continuous is True
        assert scheduled and scheduled[-1][0] == 500
        assert scheduled[-1][1]() is False
        assert window.started == 1
        """
    )


def test_global_stop_ends_continuous_voice():
    run_gui(
        """
        window = DummyWindow()
        window._on_session_line("stopped: Esc pressed twice")
        window._on_session_done(0)
        assert window.session_stopped is False
        assert window.continuous is False
        assert scheduled == []
        """
    )


def test_silence_keeps_continuous_voice_listening():
    run_gui(
        """
        window = DummyWindow(phase="recording")
        window.record_note = "No speech heard"
        assert window._on_record_done(1, "drive", "") is False
        assert window.phase == "idle"
        assert window.continuous is True
        assert scheduled and scheduled[-1][0] == 300
        assert scheduled[-1][1]() is False
        assert window.started == 1
        """
    )


def test_cancelled_timer_is_removed():
    run_gui(
        """
        window = DummyWindow(phase="idle")
        window.continuous_timer = 77
        window._cancel_continuous_timer()
        assert window.continuous_timer == 0
        assert removed == [77]
        assert scheduled == []
        """
    )
