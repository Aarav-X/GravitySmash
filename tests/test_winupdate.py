"""Windows auto-update (freefall.winupdate) and the release's signed manifest
(scripts/ci/update_manifest.py), against the fake GitHub on 127.0.0.1."""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

import fake_github  # noqa: E402
from fake_github import FakeGitHub, keygen, keys_json, write_release  # noqa: E402
from freefall import update, winupdate  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("update_manifest", ROOT / "scripts" / "ci" / "update_manifest.py")
update_manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(update_manifest)

SETUP = b"fake setup program " * 2000


@pytest.fixture
def key(tmp_path):
    priv, pub = keygen()
    keys = tmp_path / "keys.json"
    keys.write_text(keys_json(pub))
    return priv, pub, keys


@pytest.fixture
def gh(tmp_path, key, monkeypatch):
    feed = tmp_path / "feed"
    feed.mkdir()
    # Releases name the Windows setup programs, as release.yml signs them.
    monkeypatch.setitem(fake_github.NAMES, "windows-x64", "Freefall-windows-x64-setup.exe")
    monkeypatch.setitem(fake_github.NAMES, "windows-arm64", "Freefall-windows-arm64-setup.exe")
    with FakeGitHub(feed) as fake:
        monkeypatch.setenv(update.TEST_FEED_ENV, fake.base)
        monkeypatch.setenv(update.TEST_KEYS_ENV, str(key[2]))
        monkeypatch.setattr(update, "platform_id", lambda *a: "windows-x64")
        fake.feed = feed
        yield fake


@pytest.fixture
def installed(tmp_path):
    folder = tmp_path / "Program Files" / "Freefall"
    folder.mkdir(parents=True)
    (folder / "version.txt").write_text("0.2.0\r\n", encoding="ascii")
    return folder


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(winupdate.subprocess, "Popen", lambda cmd, **kw: calls.append((cmd, kw)))
    return calls


def env_for(tmp_path) -> dict:
    return {"LOCALAPPDATA": str(tmp_path / "local")}


def run(installed, tmp_path, *extra):
    return winupdate.run(["--install-dir", str(installed), *extra], environ=env_for(tmp_path))


def test_a_newer_release_is_downloaded_verified_and_installed(gh, key, installed, tmp_path, started, capsys):
    write_release(gh.feed, "0.3.0", {"windows-x64": SETUP}, key[0])
    assert run(installed, tmp_path) == winupdate.APPLYING
    folder = tmp_path / "local" / "Freefall" / "updates"
    setup = folder / "Freefall-windows-x64-setup.exe"
    assert setup.read_bytes() == SETUP
    ((cmd, kw),) = started
    script = folder / winupdate.APPLY_SCRIPT
    assert f'/d /s /c ""{script}" {setup.name} "{installed}""' in cmd
    assert kw["cwd"] == str(folder)
    text = script.read_bytes()
    assert text.isascii() and b"\r\n" in text and b"\n" not in text.replace(b"\r\n", b"")
    assert b'"%~dp0%~1" /passive /norestart' in text
    assert b'start "Freefall" /d "%~2" "%~2\\freefall.cmd"' in text
    out = capsys.readouterr().out
    assert "Updating Freefall 0.2.0 to 0.3.0" in out


def test_up_to_date_starts_nothing(gh, key, installed, tmp_path, started):
    write_release(gh.feed, "0.2.0", {"windows-x64": SETUP}, key[0])
    assert run(installed, tmp_path) == 0
    assert started == [] and not (tmp_path / "local").exists()


def test_notify_only_downloads_nothing(gh, key, installed, tmp_path, started, capsys):
    write_release(gh.feed, "0.3.0", {"windows-x64": SETUP}, key[0])
    assert run(installed, tmp_path, "--notify-only") == 0
    assert started == [] and not (tmp_path / "local").exists()
    assert "Freefall 0.3.0 is available" in capsys.readouterr().out


def test_a_release_signed_by_another_key_is_not_installed(gh, installed, tmp_path, started, capsys):
    other, _ = keygen()
    write_release(gh.feed, "0.3.0", {"windows-x64": SETUP}, other)
    assert run(installed, tmp_path) == 0
    assert started == []
    assert "not signed by Freefall's update key" in capsys.readouterr().out


def test_a_download_that_does_not_match_is_not_installed(gh, key, installed, tmp_path, started, capsys):
    d = write_release(gh.feed, "0.3.0", {"windows-x64": SETUP}, key[0])
    (d / "Freefall-windows-x64-setup.exe").write_bytes(SETUP[:-1] + b"X")
    assert run(installed, tmp_path) == 0
    assert started == []
    assert not list((tmp_path / "local" / "Freefall" / "updates").glob("*.exe"))
    assert "does not match the signed manifest" in capsys.readouterr().out


def test_no_build_for_this_pc_starts_nothing(gh, key, installed, tmp_path, started):
    write_release(gh.feed, "0.3.0", {"windows-arm64": SETUP}, key[0])
    assert run(installed, tmp_path) == 0 and started == []


def test_no_network_starts_freefall_as_it_is(installed, tmp_path, started, monkeypatch, capsys):
    def offline(*a, **kw):
        raise update.UpdateError("Could not reach GitHub. Check your connection and try again.")

    monkeypatch.setattr(update, "check", offline)
    assert run(installed, tmp_path) == 0 and started == []
    assert "Update check skipped: Could not reach GitHub" in capsys.readouterr().out


@pytest.mark.parametrize("stamp", [None, "", "0.2", "v0.2.0", "latest"])
def test_no_or_bad_version_file_means_no_check(tmp_path, started, monkeypatch, stamp):
    folder = tmp_path / "inst"
    folder.mkdir()
    if stamp is not None:
        (folder / "version.txt").write_text(stamp)
    monkeypatch.setattr(update, "check", lambda *a, **kw: pytest.fail("checked without a version"))
    assert winupdate.run(["--install-dir", str(folder)], environ={}) == 0


def test_opt_out(installed, tmp_path, monkeypatch):
    monkeypatch.setattr(update, "check", lambda *a, **kw: pytest.fail("checked despite the opt-out"))
    env = {**env_for(tmp_path), winupdate.OPT_OUT_ENV: "1"}
    assert winupdate.run(["--install-dir", str(installed)], environ=env) == 0


def test_any_failure_still_starts_freefall(monkeypatch, capsys):
    def boom(*a, **kw):
        raise RuntimeError("surprise")

    monkeypatch.setattr(winupdate, "run", boom)
    assert winupdate.main() == 0
    assert "Update check skipped: surprise" in capsys.readouterr().out


def test_install_dir_is_three_folders_above_python(monkeypatch, tmp_path):
    exe = tmp_path / "Freefall" / "brain" / "python" / "python.exe"
    monkeypatch.setattr(winupdate.sys, "executable", str(exe))
    assert winupdate.install_dir() == (tmp_path / "Freefall").resolve()


def test_leftovers_of_an_earlier_update_are_cleared(tmp_path):
    d = tmp_path / "u"
    d.mkdir()
    for name in ("old-setup.exe", ".download-x.part", winupdate.APPLY_SCRIPT, "keep.txt"):
        (d / name).write_text("x")
    winupdate._clear(d)
    assert sorted(p.name for p in d.iterdir()) == ["keep.txt"]


def test_this_build_ships_an_update_key():
    assert len(update.load_keys()) >= 1


# ---------------------------------------------------------- update_manifest
def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def dist_with(tmp_path, *names) -> Path:
    d = tmp_path / "dist"
    d.mkdir()
    for n in names:
        (d / n).write_bytes(n.encode() * 100)
    return d


def test_the_manifest_is_signed_and_reads_back_as_the_app_reads_it(tmp_path, key):
    priv, pub, keys = key
    dist = dist_with(tmp_path, "Freefall-windows-x64-setup.exe", "Freefall-windows-arm64-setup.exe", "x.msi")
    assert update_manifest.sign(dist, "v0.3.0", "owner/repo", b64(priv), keys) == ["windows-arm64", "windows-x64"]
    raw = (dist / "freefall-update.json").read_bytes()
    update.verify_signature(raw, (dist / "freefall-update.json.sig").read_bytes(), [pub])
    m = update.parse_manifest(raw)
    assert (m.version, m.tag) == ("0.3.0", "v0.3.0")
    assert m.notes_url == "https://github.com/owner/repo/releases/tag/v0.3.0"
    a = m.assets["windows-x64"]
    assert a.name == "Freefall-windows-x64-setup.exe" and a.size == len(a.name) * 100
    assert set(json.loads(raw)["assets"]) == {"windows-x64", "windows-arm64"}


def test_a_key_the_apps_do_not_ship_is_refused(tmp_path, key):
    other, _ = keygen()
    dist = dist_with(tmp_path, "Freefall-windows-x64-setup.exe")
    with pytest.raises(SystemExit, match="not in"):
        update_manifest.sign(dist, "v0.3.0", "owner/repo", b64(other), key[2])
    assert not (dist / "freefall-update.json").exists()


def test_the_shipped_keys_check_the_real_secret_shape(tmp_path):
    dist = dist_with(tmp_path, "Freefall-windows-x64-setup.exe")
    with pytest.raises(SystemExit, match="not a base64 Ed25519 private key"):
        update_manifest.sign(dist, "v0.3.0", "owner/repo", "not-a-key")


@pytest.mark.parametrize(("tag", "names"), [("0.3.0", ["Freefall-windows-x64-setup.exe"]), ("v0.3.0", [])])
def test_bad_tag_or_no_setup_program_refused(tmp_path, key, tag, names):
    dist = dist_with(tmp_path, *names)
    with pytest.raises(SystemExit):
        update_manifest.sign(dist, tag, "owner/repo", b64(key[0]), key[2])
