"""Wave-5 audit perf #19: Bench.read_label / calibrate's locate must use the
in-process AX helpers (_ax_read_label / _ax_locate, mirroring the Swift
client's Probe.read / Probe.locate) instead of spawning a `freefall
read/locate` subprocess per poll, falling back to the subprocess form only
when the in-process path raises (e.g. no ApplicationServices off macOS).

Offline and deterministic: the module-level in-process helpers are
monkeypatched to canned values, asyncio.create_subprocess_exec is patched
to record/raise, and the real _ax_read_label/_ax_locate logic is exercised
against a patched _ax_find_element and fake displays.
"""
import asyncio
from pathlib import Path

import pytest

from freefall import bench_live
from freefall.bench_live import Bench, _AXFound, _ax_locate, _ax_read_label
from freefall.capture import displays as displays_mod
from freefall.config import Config
from freefall.types import DisplayGeometry


def run(coro):
    return asyncio.run(coro)


def make_bench(tmp_path):
    return Bench(Config(), freefall=Path("fake-freefall"),
                 fixture=Path("FixtureApp.app"), out_dir=tmp_path)


class FakeProc:
    def __init__(self, out=b""):
        self._out = out
        self.waited = False

    async def communicate(self):
        return self._out, None

    async def wait(self):
        self.waited = True
        return 0


# --------------------------------------------------------------------- read
def test_read_label_in_process_strips_without_spawning(monkeypatch, tmp_path):
    calls = []

    def fake_read(app, ident):
        calls.append((app, ident))
        return "  Opened Jev result 2\n"

    async def boom(*args, **kwargs):
        raise AssertionError("read_label spawned a subprocess")

    monkeypatch.setattr(bench_live, "_ax_read_label", fake_read)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", boom)

    bench = make_bench(tmp_path)
    assert run(bench.read_label("opened-label")) == "Opened Jev result 2"
    assert calls == [("FixtureApp", "opened-label")]


def test_read_label_falls_back_to_subprocess_when_in_process_raises(monkeypatch, tmp_path):
    def raising_read(app, ident):
        raise ImportError("no ApplicationServices on this platform")

    spawns = []

    async def fake_exec(*args, **kwargs):
        spawns.append(args)
        return FakeProc(b"  Nothing opened\n")

    monkeypatch.setattr(bench_live, "_ax_read_label", raising_read)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bench = make_bench(tmp_path)
    assert run(bench.read_label("opened-label")) == "Nothing opened"
    assert spawns == [("fake-freefall", "read", "--app", "FixtureApp",
                       "--id", "opened-label")]


# ------------------------------------------------------- _ax_read_label logic
@pytest.mark.parametrize("found,expected", [
    (_AXFound("the value", "the title"), "the value"),
    (_AXFound("", "the title"), ""),
    (_AXFound(None, "Results for Jev"), "Results for Jev"),
    (_AXFound(None, ""), ""),
    (None, ""),
])
def test_ax_read_label_value_then_title(monkeypatch, found, expected):
    monkeypatch.setattr(bench_live, "_ax_find_element",
                        lambda app, ident: found)
    assert _ax_read_label("FixtureApp", "result-label") == expected


# --------------------------------------------------------- _ax_locate logic
def _fake_displays(monkeypatch):
    display = DisplayGeometry(display_id=1, x=100, y=200,
                              width_pt=1000, height_pt=500, scale=2,
                              is_main=True)
    monkeypatch.setattr(displays_mod, "list_displays", lambda: [display])
    return display


def test_ax_locate_center_in_shot_pixels(monkeypatch):
    _fake_displays(monkeypatch)
    # Element frame (100, 200, 100, 100): center (150, 250), i.e. local
    # (50, 50) on a 1000x500pt @2x display capped at a 1280 long edge
    # (1280x640 shot): 50 * 1280 / 1000 == 64 and 50 * 640 / 500 == 64.
    found = _AXFound(None, "", 100, 200, 100, 100, True)
    monkeypatch.setattr(bench_live, "_ax_find_element",
                        lambda app, ident: found)
    assert _ax_locate("FixtureApp", "search-field") == "64 64"


@pytest.mark.parametrize("found", [
    None,
    _AXFound(None, "", 100, 200, 100, 100, False),
    _AXFound(None, "", 5000, 5000, 100, 100, True),
])
def test_ax_locate_empty_when_not_locatable(monkeypatch, found):
    _fake_displays(monkeypatch)
    monkeypatch.setattr(bench_live, "_ax_find_element",
                        lambda app, ident: found)
    assert _ax_locate("FixtureApp", "search-field") == ""


# ----------------------------------------------------------------- calibrate
def test_calibrate_locate_uses_in_process(monkeypatch, tmp_path):
    locate_calls = []

    def fake_locate(app, ident):
        locate_calls.append((app, ident))
        return {"search-field": " 10 20\n", "result-2": "30 40"}[ident]

    spawns = []

    async def fake_exec(*args, **kwargs):
        spawns.append(args)
        return FakeProc()

    async def fake_fixture_up(self):
        return None

    monkeypatch.setattr(bench_live, "_ax_locate", fake_locate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(Bench, "fixture_up", fake_fixture_up)

    bench = make_bench(tmp_path)
    scripts = run(bench.calibrate())

    assert scripts == [
        'click 10 20\ntype "Jev"\npress enter\n',
        'click 30 40\ndone "opened the second result"\n',
    ]
    assert locate_calls == [("FixtureApp", "search-field"),
                            ("FixtureApp", "result-2")]
    # The only spawn left in calibrate is the one `act` run (once per
    # calibration, outside the timed loops); no locate subprocess.
    assert len(spawns) == 1
    assert spawns[0][1] == "act" and "click 10 20" in spawns[0]


def test_calibrate_locate_falls_back_to_subprocess(monkeypatch, tmp_path):
    def raising_locate(app, ident):
        raise OSError("ApplicationServices unavailable")

    spawns = []

    async def fake_exec(*args, **kwargs):
        spawns.append(args)
        if "locate" in args:
            return FakeProc(b" 11 22\n")
        return FakeProc()

    async def fake_fixture_up(self):
        return None

    monkeypatch.setattr(bench_live, "_ax_locate", raising_locate)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(Bench, "fixture_up", fake_fixture_up)

    bench = make_bench(tmp_path)
    scripts = run(bench.calibrate())

    assert scripts[0].startswith("click 11 22\n")
    assert scripts[1].startswith("click 11 22\n")
    locate_spawns = [a for a in spawns if "locate" in a]
    assert locate_spawns == [
        ("fake-freefall", "locate", "--app", "FixtureApp", "--id", "search-field"),
        ("fake-freefall", "locate", "--app", "FixtureApp", "--id", "result-2"),
    ]
