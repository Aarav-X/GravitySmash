"""Run from the checkout with python -m unittest clients.windows.test_desktop."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from clients.windows import desktop
from freefall.audio.sources import write_wav
from freefall.cli import build_parser


class DesktopTests(unittest.TestCase):
    def test_text_cannot_change_mode(self):
        args = desktop.command("openai:gpt-4.1", "--live --yes-live", "1")
        self.assertIn("--dry-run", args)
        self.assertIn("--text=--live --yes-live", args)
        self.assertNotIn("--live", args)

    def test_invalid_inputs(self):
        for provider, task in (("bad", "hello"), ("openai:", "hello"), ("fake:demo", " ")):
            with self.assertRaises(ValueError):
                desktop.command(provider, task, "1")

    def test_microphone_does_not_include_typed_task(self):
        args = desktop.command("fake:demo", "private text", "1", desktop.MIC, "whisper-local", "es")
        parsed = build_parser().parse_args(args[6:])
        self.assertTrue(parsed.voice)
        self.assertFalse(parsed.live)
        self.assertIsNone(parsed.text)
        self.assertEqual((parsed.stt, parsed.stt_language), ("whisper-local", "es"))

    def test_wav_validation_and_routing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test audio.wav"
            path.write_bytes(b"bad")
            with self.assertRaises(ValueError):
                desktop.command("fake:demo", str(path), "1", desktop.WAV)
            write_wav(path, bytes(3200), 16000)
            args = desktop.command("fake:demo", str(path), "1", desktop.WAV, desktop.SPEECH[1])
            parsed = build_parser().parse_args(args[6:])
            self.assertEqual(parsed.voice_file, str(path))
            self.assertFalse(parsed.voice)
            self.assertEqual(parsed.stt, desktop.SPEECH[1])
            self.assertFalse(parsed.live)

    def make_ui(self):
        try:
            root = desktop.tk.Tk()
        except desktop.tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        return desktop.Desktop(root)

    def test_save_unicode_log(self):
        ui = self.make_ui()
        ui.log.configure(state="normal")
        ui.log.insert("end", "¡Hola!")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "log.txt"
            with patch.object(desktop.filedialog, "asksaveasfilename", return_value=str(path)):
                ui.save_log()
            self.assertEqual(path.read_text(encoding="utf-8"), "¡Hola!")

    def test_declining_screen_sharing_does_not_launch(self):
        ui = self.make_ui()
        ui.mode.current(1)
        ui.refresh()
        with (
            patch.object(desktop, "list_displays", return_value=[object()]),
            patch.object(desktop.messagebox, "askokcancel", return_value=False) as prompt,
            patch.object(desktop.subprocess, "Popen") as launch,
        ):
            ui.run()
            prompt.assert_called_once()
            ui.mode.set(desktop.MIC)
            ui.refresh()
            ui.run()
            self.assertIn("Microphone audio goes to your local Whisper server", prompt.call_args.args[1])
            ui.stt.current(1)
            ui.run()
            self.assertIn("Microphone audio goes to OpenAI", prompt.call_args.args[1])
            launch.assert_not_called()

    def test_control_requires_consent_and_demo_resets_it(self):
        ui = self.make_ui()
        self.assertTrue(ui.control.instate(["disabled"]))
        ui.mode.set(desktop.CUSTOM)
        ui.refresh()
        ui.control.invoke()
        with (
            patch.object(desktop, "list_displays", return_value=[object()]),
            patch.object(desktop.messagebox, "askokcancel", return_value=False) as prompt,
            patch.object(desktop.LiveSession, "run") as worker,
        ):
            ui.run()
            self.assertIn("mouse and keyboard", prompt.call_args.args[1])
            self.assertEqual(prompt.call_args.kwargs["default"], "cancel")
            worker.assert_not_called()
        ui.mode.set(desktop.DEMO)
        ui.refresh()
        self.assertFalse(ui.live.get())

    def test_stop_releases_held_key_after_mouse_and_keyboard_input(self):
        import asyncio
        import queue
        from types import SimpleNamespace
        from unittest.mock import Mock

        from PIL import Image
        from freefall.act.quartz import DryRunBackend
        from freefall.config import Config
        from freefall.providers.fake import FakeProvider
        from freefall.types import DisplayGeometry

        recorder = DryRunBackend()
        session = desktop.LiveSession(queue.Queue())
        provider = FakeProvider()

        async def stream(*args, **kwargs):
            yield 'click 10 10\ntype "hello"\nhold shift\n'
            async with asyncio.timeout(2):
                while not any(e.kind == "key_down" for e in recorder.posted):
                    await asyncio.sleep(0.01)
            session.stop()
            await asyncio.sleep(0.25)
            yield "click 20 20\n"

        provider.stream = stream
        monitor = Mock(error=None, user_events=0, idle_for=lambda: 60)
        capture = SimpleNamespace(name="test", grab=lambda *_: Image.new("RGB", (64, 48)))
        args = desktop.command("openai:gpt-4.1", "test", "1")
        with tempfile.TemporaryDirectory() as folder:
            cfg = Config(
                provider="openai:gpt-4.1", decider="local", data_dir=folder, runs_dir=folder, confirmations=False
            )
            with (
                patch.object(desktop, "sys", SimpleNamespace(platform="win32")),
                patch("freefall.cli.load_config", return_value=cfg),
                patch("freefall.providers.get_provider", return_value=provider),
                patch("freefall.act.backend.make_input_backend", return_value=recorder) as backend,
                patch("freefall.act.interrupt.UserInputMonitor.start", return_value=monitor),
                patch("freefall.capture.displays.pick_display", return_value=DisplayGeometry(1, 0, 0, 64, 48)),
                patch("freefall.capture.displays.cursor_position", return_value=(0, 0)),
                patch("freefall.capture.backends.make_backend", return_value=capture),
            ):
                session.run(args)
            backend.assert_called_once_with(True)
            self.assertTrue(cfg.confirmations)
            kinds = [event.kind for event in recorder.posted]
            self.assertEqual(kinds.count("mouse_down"), 1, list(session.events.queue))
            self.assertIn("mouse_up", kinds)
            self.assertEqual("".join(e.text for e in recorder.posted if e.kind == "unicode"), "hello")
            self.assertEqual(kinds[-2:], ["key_down", "key_up"])
            self.assertEqual(recorder.posted[-1].key, "shift")
            monitor.stop.assert_called_once()
