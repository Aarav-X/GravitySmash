#!/usr/bin/env python3
"""GTK3 window for the AT-SPI end-to-end test: a button, a text entry and a
password entry. Prints one line per event on stdout so the test can check it.
Run it under an X server with the accessibility bus up (NO_AT_BRIDGE unset)."""

import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402


def say(line):
    print(line, flush=True)


win = Gtk.Window(title="Freefall Fixture")
win.set_default_size(320, 200)
win.move(40, 30)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=12)
win.add(box)

button = Gtk.Button(label="Say hello")
button.connect("clicked", lambda _b: say("clicked"))
box.pack_start(button, False, False, 0)

entry = Gtk.Entry()
entry.get_accessible().set_name("Name")
entry.connect("changed", lambda e: say("entry=" + e.get_text()))
box.pack_start(entry, False, False, 0)

password = Gtk.Entry(visibility=False)
password.get_accessible().set_name("Password")
password.set_text("hunter2")
box.pack_start(password, False, False, 0)

win.connect("destroy", Gtk.main_quit)
win.show_all()
GLib.timeout_add(300, lambda: say("ready") and False)
GLib.timeout_add_seconds(int(sys.argv[1]) if len(sys.argv) > 1 else 60, Gtk.main_quit)
Gtk.main()
