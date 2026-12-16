"""Drive mode verifies keyboard focus before typing (app InputFocus.swift).

The client reports the text input it verified in the ack's observed
(focus_role, focus_name, focus_editable). The brain uses that only to drop
the "focused element is unknown" floor; risk scores, the name floor and
password fields still ask as before.
"""

import asyncio

import pytest

from freefall.brain.loop import verified_focus
from freefall.commands import parse_line
from freefall.decide.fake import FakeDecider
from freefall.safety.gate import UNKNOWN_FOCUS, SafetyGate, Verdict
from freefall.server.dispatch import recoverable

from brain_host import as_brain_host

SEARCH = {"focus_role": "AXTextField", "focus_name": "Search", "focus_editable": "true", "focus_verified": "true"}


@pytest.fixture(autouse=True)
def mac_brain(monkeypatch):
    as_brain_host(monkeypatch, "macos")


def gate(risk=0):
    return SafetyGate(FakeDecider({"risk": risk}), platform="macos")


def assess(g, line):
    return asyncio.run(g.assess(parse_line(line), None, "Task: search YouTube for Geo News"))


def test_verified_focus_reads_only_editable_non_secure_inputs():
    assert verified_focus(SEARCH) == {"role": "AXTextField", "title": "Search"}
    assert verified_focus({**SEARCH, "focus_editable": "false"}) is None
    assert verified_focus({**SEARCH, "focus_secure": "true"}) is None
    assert verified_focus({"via": "hid-events"}) is None
    assert verified_focus(None) is None
    assert verified_focus({**SEARCH, "focus_role": "x" * 65}) is None
    assert verified_focus({**SEARCH, "focus_name": "n" * 200})["title"] == "n" * 80


def test_unknown_focus_still_asks_without_a_verified_field():
    for line in ("press return", 'type "Geo News"'):
        v = assess(gate(), line)
        assert v.action == "confirm" and v.reason == UNKNOWN_FOCUS


def test_verified_search_field_drops_only_the_unknown_floor():
    g = gate()
    for line in ("press return", 'type "Geo News"'):
        cmd = parse_line(line)
        v = g.with_verified_focus(cmd, assess(g, line), verified_focus(SEARCH))
        assert v.action == "allow" and v.reason.startswith("focus verified")


def test_risky_field_name_still_asks():
    g = gate()
    send = verified_focus({**SEARCH, "focus_name": "Send message"})
    v = g.with_verified_focus(parse_line("press return"), assess(g, "press return"), send)
    assert v.action == "confirm" and v.reason.startswith("target is")


def test_high_risk_still_asks_with_a_verified_field():
    g = gate(risk=4)
    v0 = assess(g, "press return")
    assert v0.action == "confirm" and v0.reason != UNKNOWN_FOCUS
    assert g.with_verified_focus(parse_line("press return"), v0, verified_focus(SEARCH)) is v0


def test_other_verdicts_are_unchanged():
    g = gate()
    focus = verified_focus(SEARCH)
    for v in (Verdict("deny", "rule"), Verdict("allow"), Verdict("confirm", "no usable risk score: x")):
        assert g.with_verified_focus(parse_line("press return"), v, focus) is v
    unknown = Verdict("confirm", UNKNOWN_FOCUS, 0.0, 0.0, "fake")
    assert g.with_verified_focus(parse_line("press return"), unknown, None) is unknown
    # Tab then a space presses whatever took focus after the Tab: still asks.
    tab = parse_line('type "a\tb c"')
    assert g.with_verified_focus(tab, unknown, focus) is unknown


def test_input_not_focused_is_recoverable_in_drive_only_that_one():
    assert recoverable("input_not_focused: nothing has keyboard focus", "drive")
    assert recoverable("typed_text_not_seen: x", "drive") is None  # keys went out: stop
    assert recoverable("no_target_app", "drive") is None
    assert recoverable("no_target_app", "background")
