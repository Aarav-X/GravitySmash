"""Windows doctor probes the input format used by --voice without opening the mic."""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import cli
from freefall.cli import _perm_checks_windows
from freefall.config import Config


def microphone():
    return next(row for row in _perm_checks_windows() if row[0] == "Microphone")


@pytest.mark.parametrize("error", [None, RuntimeError("no default device"), ValueError("unsupported sample rate")])
def test_windows_doctor_checks_the_voice_format_without_recording(monkeypatch, error):
    check = Mock(side_effect=error)
    stream = Mock(side_effect=AssertionError("doctor opened a recording stream"))
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(check_input_settings=check, RawInputStream=stream))

    _, status, hint = microphone()
    check.assert_called_once_with(samplerate=16000, channels=1, dtype="int16")
    stream.assert_not_called()
    if error is None:
        assert status == "ok"
    else:
        assert status == "unavailable"
        assert "default input" in hint and "--voice" in hint
        assert str(error) not in hint


@pytest.mark.parametrize(
    ("error", "summary"),
    [(None, "All good"), (RuntimeError("no default input"), "Text dry run is ready")],
)
def test_doctor_summary_accounts_for_optional_mic(monkeypatch, capsys, error, summary):
    check = Mock(side_effect=error)
    stream = Mock(side_effect=AssertionError("doctor opened a recording stream"))
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(check_input_settings=check, RawInputStream=stream))
    monkeypatch.setattr(cli, "_perm_checks", cli._perm_checks_windows)
    monkeypatch.setattr(
        cli, "_config_from_args", lambda _: Config(provider="ollama:demo", decider="local", key_envs={})
    )
    monkeypatch.setattr(
        cli, "_local_servers", AsyncMock(return_value=[("ollama", "reachable at localhost (1 models)")])
    )
    monkeypatch.setattr(cli, "_port_open", lambda *args: True)
    monkeypatch.setattr(cli, "app_selection", lambda: (None, None))
    monkeypatch.setattr(cli, "agent_accounts_check", lambda: [])
    monkeypatch.setattr(cli, "pointer_check", lambda cfg: ("off", None))
    monkeypatch.setattr(cli, "voice_check", lambda cfg: ("ok", None))
    monkeypatch.setattr(cli, "chatgpt_plan_check", lambda cfg: ("unused", None))
    monkeypatch.setattr("freefall.capture.displays.list_displays", lambda: [])
    monkeypatch.setattr("freefall.capture.displays.cursor_position", lambda: (0, 0))

    assert cli.main(["doctor"]) == 0
    report = capsys.readouterr().out
    assert report.strip().splitlines()[-1].startswith(summary)
    assert "freefall run --text" in report
    if error:
        assert "unavailable" in report and "All good" not in report
    stream.assert_not_called()


def test_portaudio_initialization_failure_at_import_keeps_doctor_running(tmp_path, monkeypatch):
    # sounddevice initializes PortAudio at import time and defines its own exception.
    (tmp_path / "sounddevice.py").write_text(
        "class PortAudioError(Exception): pass\nraise PortAudioError('private device details')\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "sounddevice", raising=False)

    _, status, hint = microphone()
    assert status == "unavailable"
    assert "PortAudio" in hint and "private device details" not in hint


def test_missing_voice_extra_has_install_instructions(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)
    _, status, hint = microphone()
    assert status == "not checked"
    assert "freefall[voice]" in hint
