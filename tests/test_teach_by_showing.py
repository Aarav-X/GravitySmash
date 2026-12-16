"""Teach-by-showing conversion (#139 brain slice): recorded logs -> routines.

Synthetic logs only. The load-bearing assertions: secure-field text never
appears anywhere in the output, bare coordinates/keys become plan steps,
and non-request typed values become review parameters, not copied text."""

import json

from freefall.tasks.routines import Routine
from freefall.tasks.teach import SECURE_PLACEHOLDER, convert

SEARCH_FIELD = {"role": "AXTextField", "title": "Search"}
SEARCH_BUTTON = {"role": "AXButton", "title": "Search"}
AMOUNT_FIELD = {"role": "AXTextField", "title": "Amount"}
PASSWORD_FIELD = {"role": "AXTextField", "subrole": "AXSecureTextField", "title": "Password"}


def test_recorded_search_converts_to_a_replayable_routine():
    teaching = convert(
        [
            {"kind": "type", "text": "Jev", "element": SEARCH_FIELD},
            {"kind": "click", "element": SEARCH_BUTTON},
        ],
        request="search for Jev",
        target="FixtureApp",
    )
    assert teaching.routine is not None
    assert teaching.payload()["routine"]["steps"] == [
        {"action": "type", "role": "AXTextField", "label": "Search", "word": 3},
        {"action": "press", "role": "AXButton", "label": "Search"},
    ]
    assert teaching.parameters == ()
    # Round-trips through the validator replay uses.
    assert Routine.read(teaching.routine.payload()) == teaching.routine


def test_secure_typing_becomes_a_placeholder_and_leaks_nothing():
    secret = "hunter2-secret"
    teaching = convert(
        [
            {"kind": "type", "text": secret, "element": PASSWORD_FIELD},
            {"kind": "click", "element": SEARCH_BUTTON},
        ],
        request="search for Jev",
        target="FixtureApp",
    )
    encoded = json.dumps(teaching.payload())
    assert secret not in encoded
    assert teaching.secure_steps == 1
    assert teaching.routine.steps[0].action == "plan"
    assert SECURE_PLACEHOLDER == "user types password"


def test_password_named_field_is_secure_even_without_subrole():
    teaching = convert(
        [{"kind": "type", "text": "s3cret", "element": {"role": "AXTextField", "title": "Password"}}],
        request="open the vault",
        target="FixtureApp",
    )
    assert "s3cret" not in json.dumps(teaching.payload())
    assert teaching.secure_steps == 1


def test_changing_values_become_review_parameters_not_copied_text():
    teaching = convert(
        [{"kind": "type", "text": "42.50", "element": AMOUNT_FIELD}],
        request="submit the expense",
        target="FixtureApp",
    )
    assert [p.name for p in teaching.parameters] == ["amount"]
    assert teaching.parameters[0].field_label == "Amount"
    assert "42.50" not in json.dumps(teaching.payload()["routine"])


def test_bare_clicks_and_keys_hand_off_instead_of_replaying():
    teaching = convert(
        [
            {"kind": "click", "x": 412, "y": 230},  # no element: never reuse coordinates
            {"kind": "key", "chord": "cmd+t"},
            {"kind": "click", "element": {"role": "AXStaticText", "title": "Hello"}},
        ],
        request="open a tab",
        target="FixtureApp",
    )
    assert [s.action for s in teaching.routine.steps] == ["plan", "plan", "plan"]


def test_bad_logs_convert_to_nothing_not_crashes():
    assert convert([], request="x", target="FixtureApp").routine is None
    assert (
        convert(
            [{"kind": "type", "text": "a\nb", "element": SEARCH_FIELD}], request="search", target="FixtureApp"
        ).routine
        is not None
    )
    assert convert("nope", request="search", target="FixtureApp").routine is None
    assert convert([{"kind": "click", "element": SEARCH_BUTTON}], request="", target="FixtureApp").routine is None


def test_dialogue_labels_are_not_recorded_as_press_targets():
    # An element inside a dialog/sheet is never a portable press target
    # (same rule as Recording): it hands off to the planner.
    teaching = convert(
        [{"kind": "click", "element": {"role": "AXButton", "title": "Delete", "dialog": "Delete this report?"}}],
        request="delete the report",
        target="FixtureApp",
    )
    assert teaching.routine.steps[0].action == "plan"  # dialog elements hand off, like Recording
