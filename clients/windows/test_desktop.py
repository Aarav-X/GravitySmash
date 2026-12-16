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
