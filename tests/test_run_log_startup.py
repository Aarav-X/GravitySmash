"""Requested run logs must open before a CLI run or a client session starts."""

import asyncio
import json
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import cli, providers
from freefall.capture import displays
from freefall.config import Config
from freefall.server import Hub, session


@pytest.mark.parametrize("failure", ["folder", "file"])
def test_run_reports_log_errors_before_provider_or_capture(tmp_path, monkeypatch, capsys, failure):
    runs = tmp_path / "logs"
    if failure == "folder":
        runs.write_bytes(b"occupied")
    else:
        runs.mkdir()
        original = os.open

        def fail_log(path, *args, **kwargs):
            if str(path).endswith(".jsonl"):
                raise PermissionError(13, "access denied")
            return original(path, *args, **kwargs)

        monkeypatch.setattr("freefall.telemetry.os.open", fail_log)
    provider = Mock(side_effect=AssertionError("unexpected provider"))
    display = Mock(side_effect=AssertionError("unexpected display"))
    monkeypatch.setattr(providers, "get_provider", provider)
    monkeypatch.setattr(displays, "pick_display", display)
    cfg = tmp_path / "freefall.toml"
    cfg.write_text('provider = "fake:demo"\n', encoding="utf-8")
    code = cli.main(["run", "--config", str(cfg), "--text", "test", "--dry-run", "--runs-dir", str(runs)])
    output = capsys.readouterr()
    assert code == 2 and "cannot open run log" in output.err and str(runs) in output.err
    assert not output.out and "Traceback" not in output.err
    provider.assert_not_called()
    display.assert_not_called()


def test_session_log_failure_closes_history_and_reports_no_local_path_to_client(tmp_path, monkeypatch, caplog):
    runs = tmp_path / "private-logs"
    runs.write_bytes(b"occupied")
    hub = Hub(Config(log_sessions=True, runs_dir=str(runs)))
    tasks = Mock()
    monkeypatch.setattr(session, "TaskStore", lambda: tasks)
    ws = SimpleNamespace(request=SimpleNamespace(path="/v1/session"), close=AsyncMock())
    asyncio.run(hub.websocket(ws))
    tasks.close.assert_called_once_with()
    ws.close.assert_awaited_once_with(1011, "cannot open run log")
    assert str(runs) in caplog.text and not hub.sessions


def test_disabled_session_logging_does_not_touch_the_folder(tmp_path):
    runs = tmp_path / "logs"
    runs.write_bytes(b"occupied")
    s = session.Session(Config(log_sessions=False, runs_dir=str(runs)))
    try:
        assert s.telemetry is None and runs.read_bytes() == b"occupied"
    finally:
        s.tasks.close()


def test_retry_after_fixing_the_log_folder_writes_a_normal_session(tmp_path):
    runs = tmp_path / "logs"
    cfg = Config(log_sessions=True, runs_dir=str(runs))
    runs.write_bytes(b"occupied")
    with pytest.raises(OSError, match="cannot open run log"):
        session.Session(cfg)
    runs.unlink()
    s = session.Session(cfg)
    try:
        s.telemetry.event("task_start", task_id=42)
    finally:
        asyncio.run(s.close())
    log = runs / f"{s.id}.jsonl"
    assert json.loads(log.read_text(encoding="utf-8"))["task_id"] == 42
