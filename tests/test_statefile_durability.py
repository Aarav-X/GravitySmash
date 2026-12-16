"""Every state file the brain replaces in place is flushed before the rename.

A rename is atomic, but it is not durable: the disk can keep the new name and
lose the bytes it points at, and the file comes back empty. These tests run the
same crash matrix against the shared helper and against the two stores that use
it, so a store that grows its own write path again fails here.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path

import httpx
import pytest

from freefall import catalog, server, statefile
from freefall.config import Config


def record(monkeypatch, calls: list[tuple[str, bool]]) -> None:
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        calls.append(("fsync", stat.S_ISDIR(os.fstat(fd).st_mode)))
        real_fsync(fd)

    def replace(src, dst, *args, **kwargs):
        calls.append(("replace", False))
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(statefile.os, "fsync", fsync)
    monkeypatch.setattr(statefile.os, "replace", replace)


def test_the_bytes_and_then_the_name_reach_the_disk(tmp_path, monkeypatch):
    calls: list[tuple[str, bool]] = []
    record(monkeypatch, calls)
    target = tmp_path / "state.json"

    statefile.write_atomic(target, b'{"a": 1}')

    assert calls.count(("replace", False)) == 1
    renamed = calls.index(("replace", False))
    assert ("fsync", False) in calls[:renamed], "the temp file must be flushed before the rename"
    assert ("fsync", True) in calls[renamed:], "the folder must be flushed after the rename"
    assert json.loads(target.read_text()) == {"a": 1}


def test_a_write_that_cannot_be_published_leaves_the_old_file(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_text("old")
    attempts = []

    def locked(src, dst):
        attempts.append(src)
        exc = PermissionError("in use")
        exc.winerror = 32
        raise exc

    monkeypatch.setattr(statefile.os, "replace", locked)
    with pytest.raises(PermissionError):
        statefile.write_atomic(target, b"new")

    assert len(attempts) == len(statefile.SHARING_RETRY_S) + 1, "the rename is retried, the write is not"
    assert target.read_text() == "old"
    assert list(tmp_path.iterdir()) == [target], "the temp file is cleaned up"


def test_a_rename_that_another_program_holds_once_is_retried(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    attempts = []
    real_replace = os.replace

    def busy_once(src, dst):
        attempts.append(src)
        if len(attempts) == 1:
            exc = PermissionError("in use")
            exc.winerror = 5
            raise exc
        real_replace(src, dst)

    monkeypatch.setattr(statefile.os, "replace", busy_once)
    statefile.write_atomic(target, b"new")
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert target.read_bytes() == b"new"


@pytest.mark.parametrize("where", ["fsync", "open"])
def test_a_folder_that_cannot_be_flushed_does_not_fail_the_write(tmp_path, monkeypatch, where):
    real_fsync, real_open = os.fsync, os.open

    if where == "fsync":

        def fsync(fd: int) -> None:
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(22, "Invalid argument")
            real_fsync(fd)

        monkeypatch.setattr(statefile.os, "fsync", fsync)
    else:

        def opener(path, flags, *args, **kwargs):
            if str(path) == str(tmp_path):
                raise PermissionError(13, "Permission denied")
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(statefile.os, "open", opener)

    target = tmp_path / "state.json"
    statefile.write_atomic(target, b"new")
    assert target.read_bytes() == b"new"


def test_a_new_state_file_is_owner_only(tmp_path):
    target = tmp_path / "state.json"
    statefile.write_atomic(target, b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_temp_file_left_by_a_killed_write_is_swept(tmp_path):
    target = tmp_path / "state.json"
    stale = tmp_path / "state.json.a1b2c3.tmp"
    other = tmp_path / "other.json.a1b2c3.tmp"
    stale.write_text("half")
    other.write_text("keep")

    statefile.sweep_temps(target)

    assert not stale.exists()
    assert other.exists(), "only temp files for this file are removed"


def test_the_model_cache_is_flushed_before_it_is_published(tmp_path, monkeypatch):
    calls: list[tuple[str, bool]] = []
    record(monkeypatch, calls)
    cfg = Config(data_dir=str(tmp_path))
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": [{"id": "m1"}]}))

    catalog.load("openrouter", cfg, refresh=True, transport=transport)

    path = catalog.cache_path(cfg, "openrouter")
    assert json.loads(path.read_text())["models"][0]["id"] == "m1"
    renamed = calls.index(("replace", False))
    assert ("fsync", False) in calls[:renamed] and ("fsync", True) in calls[renamed:]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_control_endpoint_file_is_written_whole(tmp_path):
    async def run():
        path = tmp_path / "control-1.json"
        control = await server._start_windows_control(server.Hub(Config()), path)
        async with control:
            endpoint = json.loads(Path(path).read_text(encoding="utf-8"))
            assert set(endpoint) == {"port", "token"} and len(endpoint["token"]) == 64
            assert stat.S_IMODE(Path(path).stat().st_mode) == 0o600

    asyncio.run(run())
