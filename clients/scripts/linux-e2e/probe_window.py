#!/usr/bin/env python3
"""Fullscreen solid-orange GTK3 window for the portal e2e scripts.

Gives the capture known pixels (the headless compositors have no wallpaper)
and reports where the pointer is: one `pointer X Y` line per motion event,
in surface coordinates, which equal global coordinates on the single
fullscreen output. Wayland gives clients no other way to read the pointer.

  probe_window.py [SECONDS]
"""

import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

css = Gtk.CssProvider()
css.load_from_data(b"window { background-color: #ff8800; }")
Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

win = Gtk.Window(title="Freefall Probe")
win.add_events(Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.ENTER_NOTIFY_MASK)


def report(_w, ev):
    print(f"pointer {ev.x:.0f} {ev.y:.0f}", flush=True)
    return False


win.connect("motion-notify-event", report)
win.connect("enter-notify-event", report)
win.connect("destroy", Gtk.main_quit)
win.fullscreen()
win.show_all()
GLib.timeout_add(500, lambda: print("ready", flush=True) and False)
GLib.timeout_add_seconds(int(sys.argv[1]) if len(sys.argv) > 1 else 300, Gtk.main_quit)
Gtk.main()
