"""Windows SendInput backend: pure translations tested with a fake dispatcher.

Nothing here calls SendInput: tests stay offline and inject no real input.
"""

from __future__ import annotations

import ctypes
import sys
from types import SimpleNamespace

import pytest

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")


def signed32(value: int) -> int:
    return value - (1 << 32) if value >= (1 << 31) else value


@pytest.fixture
def backend(monkeypatch):
    from freefall.act.windows import WindowsBackend

    monkeypatch.setattr("freefall.act.windows.time", SimpleNamespace(sleep=lambda _s: None))
    instance = WindowsBackend.__new__(WindowsBackend)
    instance._user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, mode: 30)
    instance._virtual_screen = lambda: (0, 0, 1920, 1080)
    sent: list = []
    instance._dispatch = sent.append
    return instance, sent


@windows_only
def test_input_struct_layout_matches_win32():
    from freefall.act import windows as W

    expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
    assert ctypes.sizeof(W.INPUT) == expected


def test_key_map_covers_shared_key_names():
    from freefall.act import windows as W
    from freefall.act.keys import KEY_CODES

    assert set(KEY_CODES) - set(W.VK_NAMES) == {"fn"}
    assert W.VK_NAMES["a"] == 0x41 and W.VK_NAMES["7"] == 0x37
    assert W.VK_NAMES["cmd"] == 0x5B  # Windows key
    assert W.VK_NAMES["option"] == 0xA4  # Alt
    assert W.VK_NAMES["escape"] == 0x1B and W.VK_NAMES["return"] == 0x0D


def test_normalize_absolute_handles_multi_monitor_and_clamps():
    from freefall.act.windows import normalize_absolute

    assert normalize_absolute(0, 0, 0, 0, 1920, 1080) == (0, 0)
    assert normalize_absolute(1919, 1079, 0, 0, 1920, 1080) == (65535, 65535)
    assert normalize_absolute(0, 0, -1920, -200, 3200, 1280) == (
        round(1920 * 65535 / 3199),
        round(200 * 65535 / 1279),
    )
    assert normalize_absolute(-9999, 9999, 0, 0, 1920, 1080) == (0, 65535)


def test_mouse_move_is_absolute_virtual_desk_and_tagged(backend):
    from freefall.act import windows as W
    from freefall._win32 import OUR_TAG
    from freefall.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("mouse_move", 959.5, 539.5))
    assert len(sent) == 1 and len(sent[0]) == 1
    inp = sent[0][0]
    assert inp.type == W.INPUT_MOUSE
    assert inp.mi.dwFlags == (W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK)
    assert inp.mi.dx == round(959.5 * 65535 / 1919)
    assert inp.mi.dy == round(539.5 * 65535 / 1079)
    assert inp.mi.dwExtraInfo == OUR_TAG


def test_mouse_buttons_and_double_click(backend):
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("mouse_down", 10, 20, button="right"))
    flags = [i.mi.dwFlags for i in sent[-1]]
    assert flags[0] == (W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK)
    assert flags[-1] == W.MOUSEEVENTF_RIGHTDOWN
    b.post(OSEvent("mouse_up", button="right"))  # hold/release has no coordinates
    assert [i.mi.dwFlags for i in sent[-1]] == [W.MOUSEEVENTF_RIGHTUP]
    b.post(OSEvent("mouse_move", 30, 40))  # move with a held button is a drag on Windows too
    assert [i.mi.dwFlags for i in sent[-1]] == [W.MOUSEEVENTF_MOVE | W.MOUSEEVENTF_ABSOLUTE | W.MOUSEEVENTF_VIRTUALDESK]


def test_scroll_directions_and_wheel_units(backend):
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("scroll", 10, 20, dx=-2, dy=-3))  # CG: dy -3 = down, dx -2 = right
    inputs = sent[-1]
    assert inputs[0].mi.dwFlags & W.MOUSEEVENTF_MOVE
    wheels = [i for i in inputs if i.mi.dwFlags in {W.MOUSEEVENTF_WHEEL, W.MOUSEEVENTF_HWHEEL}]
    assert [i.mi.dwFlags for i in wheels] == [W.MOUSEEVENTF_WHEEL, W.MOUSEEVENTF_HWHEEL]
    assert signed32(wheels[0].mi.mouseData) == -360  # 3 lines down
    assert signed32(wheels[1].mi.mouseData) == 240  # 2 lines right


def test_key_events_use_virtual_keys_scan_codes_and_tags(backend):
    from freefall.act import windows as W
    from freefall._win32 import OUR_TAG
    from freefall.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("key_down", keycode=55, key="cmd"))
    inp = sent[-1][0]
    assert inp.type == W.INPUT_KEYBOARD
    assert inp.ki.wVk == 0x5B
    assert inp.ki.dwFlags & W.KEYEVENTF_EXTENDEDKEY and not inp.ki.dwFlags & W.KEYEVENTF_KEYUP
    assert inp.ki.dwExtraInfo == OUR_TAG
    b.post(OSEvent("key_up", keycode=0, key="a"))
    inp = sent[-1][0]
    assert inp.ki.wVk == 0x41 and inp.ki.wScan > 0
    assert inp.ki.dwFlags & W.KEYEVENTF_KEYUP and not inp.ki.dwFlags & W.KEYEVENTF_EXTENDEDKEY
    with pytest.raises(ValueError, match="unavailable key"):
        b.post(OSEvent("key_down", keycode=63, key="fn"))


def test_unicode_types_utf16_code_units_without_layout(backend):
    from freefall.act import windows as W
    from freefall._win32 import OUR_TAG
    from freefall.act.events import OSEvent

    b, sent = backend
    b.post(OSEvent("unicode", text="a\U0001f600"))
    inputs = [i for call in sent for i in call]  # one call per character (see below)
    assert len(inputs) == 6
    assert [i.ki.wScan for i in inputs] == [0x61, 0x61, 0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [i.ki.dwFlags for i in inputs] == [
        W.KEYEVENTF_UNICODE,
        W.KEYEVENTF_UNICODE | W.KEYEVENTF_KEYUP,
    ] * 3
    assert all(i.ki.wVk == 0 and i.ki.dwExtraInfo == OUR_TAG for i in inputs)


def test_send_input_failure_surfaces_uipi(monkeypatch):
    from freefall.act.windows import WindowsBackend
    from freefall.act.events import OSEvent

    monkeypatch.setattr(ctypes, "get_last_error", lambda: 0, raising=False)
    b = WindowsBackend.__new__(WindowsBackend)
    b._virtual_screen = lambda: (0, 0, 1920, 1080)
    b._user32 = SimpleNamespace(SendInput=lambda *a: 0)
    with pytest.raises(OSError, match="elevated"):
        b.post(OSEvent("mouse_move", 1, 2))
    with pytest.raises(ValueError, match="unknown event kind"):
        b._dispatch = lambda inputs: None
        b.post(OSEvent("bogus"))


@windows_only
def test_backend_factory_selects_by_platform():
    from freefall.act.backend import make_input_backend
    from freefall.act.quartz import DryRunBackend
    from freefall.act.windows import WindowsBackend

    assert isinstance(make_input_backend(False), DryRunBackend)
    assert isinstance(make_input_backend(True), WindowsBackend)


def test_unicode_newlines_and_tabs_use_virtual_keys(monkeypatch):
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    dispatched = []
    b = W.WindowsBackend.__new__(W.WindowsBackend)
    b._user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, mode: 0x1C if vk == W.VK_NAMES["return"] else 0x0F)
    b._dispatch = dispatched.extend
    monkeypatch.setattr(W.time, "sleep", lambda _: None)

    b.post(OSEvent("unicode", text="a\r\nb\tc😀"))

    # a, Return, b, Tab, c (down/up each), then the emoji's surrogate pair (down/up each).
    assert len(dispatched) == 14
    assert dispatched[0].ki.wScan == ord("a") and dispatched[0].ki.dwFlags == W.KEYEVENTF_UNICODE
    assert dispatched[2].ki.wVk == W.VK_NAMES["return"] and dispatched[2].ki.dwFlags == 0
    assert dispatched[3].ki.wVk == W.VK_NAMES["return"] and dispatched[3].ki.dwFlags == W.KEYEVENTF_KEYUP
    assert dispatched[4].ki.wScan == ord("b") and dispatched[4].ki.dwFlags == W.KEYEVENTF_UNICODE
    assert dispatched[6].ki.wVk == W.VK_NAMES["tab"] and dispatched[6].ki.dwFlags == 0
    assert dispatched[7].ki.wVk == W.VK_NAMES["tab"] and dispatched[7].ki.dwFlags == W.KEYEVENTF_KEYUP
    assert dispatched[8].ki.wScan == ord("c") and dispatched[8].ki.dwFlags == W.KEYEVENTF_UNICODE
    assert [d.ki.wScan for d in dispatched[10:]] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]


# ---- one character per SendInput call, paced (public #939, #1260) ------------
#
# Windows 11 Notepad dropped and repeated characters when a whole chunk went in
# one SendInput call. Like clients/windows/src/keys.rs, the backend sends one
# character per call and the executor spaces the characters.
#
# These tests use fake dispatchers (the executor tests a real, short pause). They
# pin the call pattern, the pacing and the stop behaviour. They do NOT prove that Windows delivers the
# text; that needs the native check (native_type_experiment.py, run by hand on Windows 11).


def _recording_backend(monkeypatch):
    """Backend whose _dispatch and time.sleep record the order of calls."""
    from freefall.act import windows as W

    log: list = []
    b = W.WindowsBackend.__new__(W.WindowsBackend)
    b._user32 = SimpleNamespace(MapVirtualKeyW=lambda vk, mode: 0x1C if vk == W.VK_NAMES["return"] else 0x0F)
    b._dispatch = lambda inputs: log.append(("send", list(inputs)))
    monkeypatch.setattr(W, "time", SimpleNamespace(sleep=lambda s: log.append(("sleep", s))))
    return b, log


def test_backend_sends_one_character_per_call_with_a_pause_between_them(monkeypatch):
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    b, log = _recording_backend(monkeypatch)
    b.post(OSEvent("unicode", text="hello from Freefall"))  # 19 characters: one TYPE_CHUNK, as in #1260

    sends = [entry[1] for entry in log if entry[0] == "send"]
    assert len(sends) == 19 and all(len(call) == 2 for call in sends)  # one down/up pair each
    assert "".join(chr(call[0].ki.wScan) for call in sends) == "hello from Freefall"
    assert [entry[0] for entry in log] == ["send", "sleep"] * 18 + ["send"]  # between characters, none after the last
    assert all(entry[1] == W.TYPE_GAP_S for entry in log if entry[0] == "sleep")
    assert W.WindowsBackend.type_gap_s == W.TYPE_GAP_S >= 0.015  # the measured pause in keys.rs TYPE_GAP_MS


def test_backend_keeps_a_surrogate_pair_in_one_call_and_crlf_is_one_return(monkeypatch):
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    b, log = _recording_backend(monkeypatch)
    b.post(OSEvent("unicode", text="\U0001f600\r\nb\tc"))

    sends = [entry[1] for entry in log if entry[0] == "send"]
    assert len(sends) == 5  # emoji, Return, b, Tab, c
    assert [i.ki.wScan for i in sends[0]] == [0xD83D, 0xD83D, 0xDE00, 0xDE00]
    assert [i.ki.wVk for i in sends[1]] == [W.VK_NAMES["return"]] * 2
    assert [i.ki.wVk for i in sends[3]] == [W.VK_NAMES["tab"]] * 2


def test_every_unicode_record_obeys_the_keybdinput_contract(monkeypatch):
    """Microsoft: with KEYEVENTF_UNICODE wVk must be 0 and the flag combines only
    with KEYEVENTF_KEYUP; each down is followed by its own up."""
    from freefall.act import windows as W
    from freefall.act.events import OSEvent

    b, log = _recording_backend(monkeypatch)
    b.post(OSEvent("unicode", text="ab"))
    for call in (entry[1] for entry in log if entry[0] == "send"):
        down, up = call
        assert down.ki.wVk == up.ki.wVk == 0 and down.ki.wScan == up.ki.wScan
        assert down.ki.dwFlags == W.KEYEVENTF_UNICODE
        assert up.ki.dwFlags == W.KEYEVENTF_UNICODE | W.KEYEVENTF_KEYUP


def test_press_win_and_enter_log_macos_codes_but_dispatch_windows_vks(monkeypatch):
    """#1260 items 1-2: the log shows the shared macOS table (cmd=0x37,
    return=0x24); the Windows backend never reads e.keycode, it maps e.key.
    Passes with and without the typing fix: it documents the logging only."""
    from freefall.act.events import HeldState, plan_events
    from freefall.commands import parse_line

    b, log = _recording_backend(monkeypatch)
    for line, logged, vk in (("press win", "cmd=0x37", 0x5B), ("press enter", "return=0x24", 0x0D)):
        events = plan_events(parse_line(line, width=80, height=60), None, HeldState())
        assert logged in events[0].describe()  # cosmetic: the macOS code is what gets printed
        log.clear()
        for ev in events:
            b.post(ev)
        sent = [entry[1][0].ki.wVk for entry in log if entry[0] == "send"]
        assert sent[0] == vk and 0x37 not in sent and 0x24 not in sent


# ---- the executor paces and stays stoppable ----------------------------------


def _paced_executor(**kw):
    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.clock import SessionClock
    from freefall.safety.killswitch import KillSwitch

    class PacedDryRun(DryRunBackend):
        type_gap_s = 0.004  # what WindowsBackend asks for, shortened for the test

    backend = PacedDryRun()
    ks = KillSwitch()
    return backend, ks, Executor(backend, SessionClock(), ks, **kw)


def test_executor_posts_paced_text_one_character_at_a_time_across_chunks():
    import asyncio
    import time

    from freefall.commands import parse_line

    backend, ks, ex = _paced_executor(live=True)
    stamps: list[float] = []
    post = backend.post
    backend.post = lambda ev: (stamps.append(time.perf_counter()), post(ev))[1]
    res = asyncio.run(ex.execute(parse_line('type "' + "x" * 45 + '"'), None))  # 20 + 20 + 5

    assert res.error is None and res.injected
    assert [e.text for e in backend.posted] == ["x"] * 45
    assert [len(e.text) for e in res.events] == [20, 20, 5]  # the report still shows the planned chunks
    # the pause holds at the chunk boundaries too (characters 20 and 40)
    assert min(b - a for a, b in zip(stamps, stamps[1:])) >= backend.type_gap_s * 0.5


LINE = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFGHI"  # 45 distinct characters: chunks of 20, 20, 5
STOPS = {"kill switch": "stopped by kill switch", "takeover": "typing interrupted by user input"}


def _type_line_and_interrupt(source, after):
    """Type LINE live with shift held, and raise `source` from another thread
    (the way the input hook does) right after `after` characters went out.
    after=0 raises it before the first character. Returns (backend, executor, result)."""
    import asyncio
    import threading

    from freefall.commands import parse_line

    backend, ks, ex = _paced_executor(live=True)
    takeovers = {"n": 0}
    ex.user_event_count = lambda: takeovers["n"]
    if source == "takeover" and after == 0:
        # A takeover that is already counted when the first character is due. (One raised
        # on the hook thread during that very first yield reaches the loop a callback later,
        # so a takeover can let one more character out; the kill switch is a flag, with no lag.)
        reads = iter([0])
        ex.user_event_count = lambda: next(reads, 1)
    post = backend.post

    def raise_signal(loop):
        if source == "kill switch":
            work = threading.Thread(target=ks.trigger, args=("Esc pressed twice",))
        else:  # reaches the loop the way brain.interrupt does
            work = threading.Thread(target=loop.call_soon_threadsafe, args=(lambda: takeovers.update(n=1),))
        work.start()
        work.join()

    def counting_post(ev):
        post(ev)
        if ev.kind == "unicode" and sum(len(e.text) for e in backend.posted if e.kind == "unicode") == after:
            raise_signal(asyncio.get_running_loop())

    backend.post = counting_post

    async def go():
        await ex.execute(parse_line("hold shift"), None)
        if after == 0 and source == "kill switch":  # runs when the typing first yields, before any character
            loop = asyncio.get_running_loop()
            loop.call_soon(raise_signal, loop)
        return await ex.execute(parse_line(f'type "{LINE}"'), None)

    return backend, ex, asyncio.run(go())


@pytest.mark.parametrize("source", list(STOPS))
@pytest.mark.parametrize("after", [0, 1, 19, 20, 23, 44, 45])
def test_an_interruption_at_any_point_reports_exactly_what_was_typed(source, after):
    """Before the first character (0), early (1), either side of a chunk end
    (19, 20, 23), just before the end (44) and right after the final character
    (45): the CLI's report matches what went out, nothing more is typed, the line
    is not `injected`, and held keys are let go."""
    backend, ex, res = _type_line_and_interrupt(source, after)

    typed = "".join(e.text for e in backend.posted if e.kind == "unicode")
    assert typed == LINE[:after]  # at most the character already past the check goes out
    assert [e.text for e in res.events] == [LINE[i : min(i + 20, after)] for i in range(0, after, 20)]
    assert res.error == STOPS[source] and not res.injected
    assert backend.posted[0].key == "shift" and backend.posted[-1].kind == "key_up" and backend.posted[-1].key == "shift"
    assert not ex.held.keys  # release_all ran after the stop


def test_a_stop_while_waiting_between_characters_is_seen_after_at_most_one_pause():
    import asyncio
    import time

    from freefall.commands import parse_line

    backend, ks, ex = _paced_executor(live=True)
    backend.type_gap_s = 0.05

    async def go():
        asyncio.get_running_loop().call_later(0.02, ks.trigger, "stop")  # mid-pause after the first character
        started = time.monotonic()
        res = await ex.execute(parse_line('type "' + "z" * 45 + '"'), None)
        return res, time.monotonic() - started

    res, took = asyncio.run(go())
    assert res.error == "stopped by kill switch" and len(backend.posted) == 1
    assert took < 0.05 + 0.1  # one pause plus slack, not the 20 x 50 ms of the chunk


def test_executor_with_the_real_backend_paces_once_not_twice(monkeypatch):
    """The executor posts one character at a time, so WindowsBackend.post never
    sees a second character and never sleeps. The only pause is the executor's."""
    import asyncio
    import time as real_time

    from freefall.act.executor import Executor
    from freefall.clock import SessionClock
    from freefall.commands import parse_line
    from freefall.safety.killswitch import KillSwitch

    b, log = _recording_backend(monkeypatch)  # W.time.sleep is recorded; the executor's asyncio pause is not
    b.type_gap_s = 0.004
    stamps: list[float] = []
    send = b._dispatch
    b._dispatch = lambda inputs: (stamps.append(real_time.perf_counter()), send(inputs))[1]
    res = asyncio.run(Executor(b, SessionClock(), KillSwitch(), live=True).execute(parse_line('type "hello from Freefall"'), None))

    assert res.error is None and res.injected
    assert [entry[0] for entry in log] == ["send"] * 19  # one call per character and no backend sleep at all
    assert min(y - x for x, y in zip(stamps, stamps[1:])) >= b.type_gap_s * 0.5  # spaced by the executor


def test_executor_normalises_crlf_and_keeps_an_emoji_whole():
    import asyncio

    from freefall.commands import Command

    backend, ks, ex = _paced_executor(live=True)
    asyncio.run(ex.execute(Command("type", {"text": "a\r\nb\U0001f600"}, "", 0), None))
    assert [e.text for e in backend.posted] == ["a", "\n", "b", "\U0001f600"]  # CRLF is one Return; the emoji is one post


def test_executor_only_paces_live_typing_for_backends_that_ask():
    import asyncio

    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.clock import SessionClock
    from freefall.commands import parse_line

    backend, ks, ex = _paced_executor(live=False)  # dry run: whole chunks, as before
    asyncio.run(ex.execute(parse_line('type "' + "x" * 45 + '"'), None))
    assert [len(e.text) for e in backend.posted] == [20, 20, 5]

    plain = DryRunBackend()  # live, but the backend sets no type_gap_s (macOS): unchanged
    asyncio.run(Executor(plain, SessionClock(), live=True).execute(parse_line('type "' + "x" * 45 + '"'), None))
    assert [len(e.text) for e in plain.posted] == [20, 20, 5]
