#!/usr/bin/python3
"""Checks the parts that need no screen: step texts, drawings, the flight and loading old settings."""

import math

import session
from buddy import flight, numbers, quoted
from freefall_gtk import question, words

assert words("click 712 116") == "Clicked"
assert words('type "Joe\\"s"') == 'Typed “Joe"s”'
assert words("press ctrl+c", done=False) == "Press ctrl+c"
assert words('point 5 6 "Save"') == "Pointed at “Save”"
assert question('type "hi" (the focused element is unknown)') == "Type “hi” (the focused element is unknown)"
assert question("Send the email?") == "Send the email?"
assert numbers('circle 10 20 -3.5 "step 9"') == [10, 20, -3.5]
assert quoted("point 1 2") == ""
at = flight((0, 0), (300, 0), 1)
assert math.dist(at(0)[:2], (0, 0)) < 1e-6 and math.dist(at(1)[:2], (300, 0)) < 1e-6 and at(0.5)[1] < 0
session.read_json = lambda *_: {"provider": 3, "mode": 1, "app": "x"}
cfg = session.load_config()
assert (cfg["provider"], cfg["mode"], cfg["app"]) == ("fake", "dry-run", "x")
session.read_json = lambda *_: {"mode": "drive", "drive": False}
assert session.load_config()["mode"] == "dry-run"  # without the permission it never opens in Drive
print("ok")
