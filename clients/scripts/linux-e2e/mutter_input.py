#!/usr/bin/env python3
"""Input for the headless GNOME e2e through Mutter's own RemoteDesktop D-Bus
API (no portal, no dialog). It stands in for the user's hands:

  mutter_input.py move DX DY   relative pointer motion
  mutter_input.py key NAME     press and release one key (space, Return, Tab)
  mutter_input.py click X Y W H  left click at point X, Y of a W x H screen.
                               Moves to the bottom-right corner first (Mutter
                               takes absolute motion only against a
                               screen-cast stream; the top-left corner is the
                               hot corner that opens the overview).

GNOME runs here without Xwayland, so xdotool has nothing to talk to.
"""

import sys
import time

from gi.repository import Gio, GLib

KEYSYMS = {"space": 0x20, "return": 0xFF0D, "tab": 0xFF09, "escape": 0xFF1B}
RD = "org.gnome.Mutter.RemoteDesktop"
bus = Gio.bus_get_sync(Gio.BusType.SESSION)


def call(path, iface, method, args=None):
    return bus.call_sync(RD, path, iface, method, args, None, Gio.DBusCallFlags.NONE, 5000, None)


session = call("/org/gnome/Mutter/RemoteDesktop", RD, "CreateSession").unpack()[0]
s = RD + ".Session"
call(session, s, "Start")
time.sleep(0.5)
if sys.argv[1] == "move":
    dx, dy = float(sys.argv[2]), float(sys.argv[3])
    # Two steps: the first motion after Start can be dropped.
    for step in ((1.0, 1.0), (dx - 1.0, dy - 1.0)):
        call(session, s, "NotifyPointerMotionRelative", GLib.Variant("(dd)", step))
        time.sleep(0.4)
elif sys.argv[1] == "click":
    x, y, w, h = (float(v) for v in sys.argv[2:6])
    for step in ((1.0, 1.0), (100000.0, 100000.0), (x - w + 1, y - h + 1)):
        call(session, s, "NotifyPointerMotionRelative", GLib.Variant("(dd)", step))
        time.sleep(0.3)
    for pressed in (True, False):
        call(session, s, "NotifyPointerButton", GLib.Variant("(ib)", (0x110, pressed)))
        time.sleep(0.1)
else:
    sym = KEYSYMS[sys.argv[2].lower()]
    for pressed in (True, False):
        call(session, s, "NotifyKeyboardKeysym", GLib.Variant("(ub)", (sym, pressed)))
        time.sleep(0.1)
time.sleep(0.6)  # Stop drops events still queued
call(session, s, "Stop")
print(" ".join(sys.argv[1:]))
