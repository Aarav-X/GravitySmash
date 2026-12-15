"""~/.freefall holds the brain's control endpoint, so it must stay private:
0700 on POSIX, and on Windows an ACL that only the user, SYSTEM and
Administrators appear in (freefall.private_dir)."""

import pytest
from owner_only import WINDOWS, open_up, owner_only, security

from freefall.private_dir import ACCESS_ALLOWED, ACCESS_DENIED, ADMINISTRATORS, SYSTEM, access_by_others
from freefall.server import socket_path
from freefall.tasks import TaskStore


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on Windows
    if WINDOWS:
        # A home that hands write access to Users, so a folder made inside is
        # only private when Freefall makes it so, not by inheritance.
        open_up(tmp_path, "write")
    return tmp_path


def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert owner_only(home / ".freefall", 0o700)


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert socket_path(8765) == home / ".freefall" / "control-8765.sock"


def test_brain_makes_a_new_data_dir_private(home):
    socket_path(8765)
    assert owner_only(home / ".freefall", 0o700)


def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".freefall").mkdir(mode=0o755)
    if WINDOWS:
        open_up(home / ".freefall", "read")
    else:
        (home / ".freefall").chmod(0o755)
    assert not owner_only(home / ".freefall", 0o700)
    socket_path(8765)
    assert owner_only(home / ".freefall", 0o700)


@pytest.mark.parametrize(("unsafe", "how"), [(0o775, "write"), (0o777, "everyone"), (0o757, "add_file")])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe, how):
    (home / ".freefall").mkdir()
    if WINDOWS:
        open_up(home / ".freefall", how)
    else:
        (home / ".freefall").chmod(unsafe)
    before = security(home / ".freefall")
    with pytest.raises(PermissionError):
        socket_path(8765)
    assert security(home / ".freefall") == before


# What others can do, from the owner and DACL alone (runs on every OS).
ME = "S-1-5-21-1-2-3-1001"
OTHER = "S-1-5-21-1-2-3-1002"
USERS = "S-1-5-32-545"
FULL = 0x1F01FF
READ = 0x1200A9
TRUSTED = [(ACCESS_ALLOWED, 3, FULL, SYSTEM), (ACCESS_ALLOWED, 3, FULL, ADMINISTRATORS), (ACCESS_ALLOWED, 3, FULL, ME)]


@pytest.mark.parametrize(
    ("owner", "aces", "expected"),
    [
        (ME, TRUSTED, "none"),
        (ADMINISTRATORS, TRUSTED, "none"),
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 3, FULL, "S-1-3-4")], "none"),  # OWNER RIGHTS
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 0x0B, FULL, "S-1-3-0")], "none"),  # CREATOR OWNER, inherit-only
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 0, 0x00100000, USERS)], "none"),  # SYNCHRONIZE alone
        (ME, [*TRUSTED, (ACCESS_DENIED, 0, FULL, USERS)], "none"),
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 3, READ, USERS)], "read"),
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 3, 0x2, USERS)], "write"),  # add a file
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 3, 0x00040000, OTHER)], "write"),  # change the DACL
        (ME, [*TRUSTED, (ACCESS_ALLOWED, 0x0B, FULL, USERS)], "write"),  # inherit-only still reaches files inside
        (ME, [*TRUSTED, (5, 0, READ, "")], "write"),  # an entry type it does not know
        (ME, None, "write"),  # null DACL: everyone, everything
        (OTHER, TRUSTED, "write"),  # an owner can always rewrite the DACL
    ],
)
def test_access_by_others(owner, aces, expected):
    assert access_by_others(owner, aces, ME) == expected


# When a Win32 ACL call fails, Freefall warns and starts; only a folder that
# others can verifiably write to is refused. Fakes stand in for the Win32
# calls, so these run on every OS.
def fail(*_):
    raise OSError(5, "Access is denied")


@pytest.fixture
def win32(monkeypatch):
    """Fake Win32 calls: a private folder for ME, and a log of DACLs set."""
    import freefall.private_dir as pd

    state = {"aces": TRUSTED, "set": []}
    monkeypatch.setattr(pd, "_current_user_sid", lambda: ME)
    monkeypatch.setattr(pd, "_read_security", lambda path: (ME, state["aces"]))
    monkeypatch.setattr(pd, "_set_dacl", lambda path, sddl: state["set"].append(path))
    return pd, state


def test_a_new_folder_still_appears_when_its_acl_cannot_be_set(win32, monkeypatch, tmp_path, capsys):
    pd, _ = win32
    monkeypatch.setattr(pd, "_set_dacl", fail)
    pd._make_private_dir_windows(tmp_path / "runs")
    assert (tmp_path / "runs").is_dir()
    assert capsys.readouterr().err.startswith(f"warning: could not make {tmp_path / 'runs'} private")


@pytest.mark.parametrize("broken", ["_current_user_sid", "_read_security"])
def test_the_brain_starts_with_a_warning_when_the_acl_cannot_be_read(win32, monkeypatch, tmp_path, capsys, broken):
    pd, _ = win32
    monkeypatch.setattr(pd, broken, fail)
    pd._ensure_private_dir_windows(tmp_path / ".freefall", "~/.freefall")
    assert "warning: could not check that ~/.freefall is private" in capsys.readouterr().err


def test_the_brain_starts_with_a_warning_when_tightening_fails(win32, monkeypatch, tmp_path, capsys):
    pd, state = win32
    (tmp_path / ".freefall").mkdir()
    state["aces"] = [*TRUSTED, (ACCESS_ALLOWED, 3, READ, USERS)]
    monkeypatch.setattr(pd, "_set_dacl", fail)
    pd._ensure_private_dir_windows(tmp_path / ".freefall", "~/.freefall")
    assert "warning: could not make ~/.freefall private" in capsys.readouterr().err


def test_the_brain_tightens_a_readable_folder_quietly(win32, monkeypatch, tmp_path, capsys):
    pd, state = win32
    (tmp_path / ".freefall").mkdir()
    state["aces"] = [*TRUSTED, (ACCESS_ALLOWED, 3, READ, USERS)]
    monkeypatch.setattr(pd, "_set_dacl", lambda path, sddl: (state["set"].append(path), state.update(aces=TRUSTED)))
    pd._ensure_private_dir_windows(tmp_path / ".freefall", "~/.freefall")
    assert state["set"] == [tmp_path / ".freefall"] and capsys.readouterr().err == ""


def test_a_folder_others_can_write_is_still_refused_and_left_alone(win32, tmp_path):
    pd, state = win32
    (tmp_path / ".freefall").mkdir()
    state["aces"] = [*TRUSTED, (ACCESS_ALLOWED, 3, 0x2, USERS)]
    with pytest.raises(PermissionError):
        pd._ensure_private_dir_windows(tmp_path / ".freefall", "~/.freefall")
    assert state["set"] == []
