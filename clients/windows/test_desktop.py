"""Run from the checkout with python -m unittest clients.windows.test_desktop."""

import unittest
from unittest.mock import patch

from clients.windows import desktop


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

    def test_declining_screen_sharing_does_not_launch(self):
        try:
            root = desktop.tk.Tk()
        except desktop.tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.withdraw()
        ui = desktop.Desktop(root)
        ui.mode.current(1)
        ui.refresh()
        with (
            patch.object(desktop, "list_displays", return_value=[object()]),
            patch.object(desktop.messagebox, "askokcancel", return_value=False) as prompt,
            patch.object(desktop.subprocess, "Popen") as launch,
        ):
            ui.run()
            prompt.assert_called_once()
            launch.assert_not_called()
