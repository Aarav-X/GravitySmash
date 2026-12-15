#!/usr/bin/env python3
"""Approve xdg-desktop-portal dialogs through AT-SPI, as a user would.

Polls the accessibility bus for a portal dialog (KDE: xdg-desktop-portal-kde,
GNOME: xdg-desktop-portal-gnome or gnome-shell), picks a source when the
dialog needs one, then presses its Share / Allow / OK button.

  approve_portal.py [--pick TEXT] [--key CMD] [--focus CMD] [--click CMD --screen WxH+TOP]
                    [--log FILE] [--dump] [--seconds N]

--pick TEXT  select the list item whose name contains TEXT (a window title);
             without it the first selectable item is picked when needed.
--key CMD    command that presses the key named after it (`xdotool key`
             through Xwayland on KDE, `mutter_input.py key` on GNOME). Used
             when the AT-SPI action does not select the item: KDE's multi-select screen cards update their
             model only on a real toggle and GTK4's window list refuses
             AT-SPI selection, so the item gets AT-SPI focus and a key
             press instead.
--focus CMD  command run before the keys to give the dialog keyboard focus.
             Headless Mutter gives a new portal dialog no focus (no user
             time yet); `mutter_input.py click 640 400 1280 800` clicks the middle of
             the screen, where the centered dialog's empty body is.
--click CMD  command that left-clicks screen point X Y of a W H screen,
             given after it (`mutter_input.py click`).
             With --pick, a list row that AT-SPI cannot select (GTK4) is
             clicked instead. GTK4 on Wayland reports extents relative to
             the window, so the point is the row's window extents plus the
             dialog's origin: GNOME centers the dialog in the work area,
             the WxH screen below a TOP-pixel top bar.
--log FILE   append one line per approved dialog (the e2e scripts count them).
--dump       print every app's accessible tree once and exit.
"""

import argparse
import subprocess
import sys
import time
import warnings

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi  # noqa: E402

warnings.filterwarnings("ignore", category=DeprecationWarning)

ACCEPT = ("share", "allow", "ok", "start", "continue", "approve", "accept")
DIALOG_APPS = ("portal", "gnome-shell", "plasma", "kwin")
PICK_ROLES = {
    Atspi.Role.LIST_ITEM, Atspi.Role.TABLE_CELL, Atspi.Role.CHECK_BOX, Atspi.Role.RADIO_BUTTON,
    Atspi.Role.TOGGLE_BUTTON, Atspi.Role.TREE_ITEM, Atspi.Role.CHECK_MENU_ITEM,
}


def say(*a):
    print("approve:", *a, file=sys.stderr, flush=True)


def walk(node, depth=0, limit=40):
    if node is None or depth > limit:
        return
    yield node, depth
    try:
        n = node.get_child_count()
    except Exception:
        return
    for i in range(min(n, 500)):
        try:
            c = node.get_child_at_index(i)
        except Exception:
            continue
        yield from walk(c, depth + 1, limit)


def states(node):
    try:
        return node.get_state_set()
    except Exception:
        return None


def has(node, st):
    s = states(node)
    return bool(s and s.contains(st))


def name(node):
    try:
        return (node.get_name() or "").strip()
    except Exception:
        return ""


def role(node):
    try:
        return node.get_role()
    except Exception:
        return None


def actions(node):
    try:
        a = node.get_action_iface()
    except Exception:
        a = None
    if a is None:
        return None, []
    try:
        # get_action_name is deprecated, but get_name resolves to
        # Accessible.get_name on the same PyGObject object.
        return a, [a.get_action_name(i) for i in range(a.get_n_actions())]
    except Exception:
        return a, []


def press(node, prefer=("press", "click", "activate", "toggle", "select")):
    a, names = actions(node)
    if a is None or not names:
        return False
    idx = 0
    for p in prefer:
        for i, n in enumerate(names):
            if n.lower() == p:
                idx = i
                break
        else:
            continue
        break
    try:
        return bool(a.do_action(idx))
    except Exception as e:
        say("do_action failed:", e)
        return False


def select(item):
    """Select a list item: through its parent's Selection, else its action."""
    parent = item.get_parent()
    try:
        sel = parent.get_selection_iface() if parent else None
        if sel is not None and sel.select_child(item.get_index_in_parent()):
            return True
    except Exception:
        pass
    if role(item) in (Atspi.Role.CHECK_BOX, Atspi.Role.TOGGLE_BUTTON, Atspi.Role.CHECK_MENU_ITEM) and has(item, Atspi.StateType.CHECKED):
        return True
    return press(item, ("toggle", "click", "press", "activate", "select"))


def dialog_apps():
    d = Atspi.get_desktop(0)
    for i in range(d.get_child_count()):
        app = d.get_child_at_index(i)
        if app is None:
            continue
        n = name(app).lower()
        if any(k in n for k in DIALOG_APPS):
            yield app


def accept_button(window):
    for node, _ in walk(window):
        if role(node) != Atspi.Role.PUSH_BUTTON:
            continue
        n = name(node).lower()
        if n and any(n == k or n.startswith(k) for k in ACCEPT) and has(node, Atspi.StateType.SHOWING):
            return node
    return None


def wait_sensitive(button, seconds):
    for _ in range(int(seconds * 10)):
        if has(button, Atspi.StateType.SENSITIVE):
            return True
        time.sleep(0.1)
    return has(button, Atspi.StateType.SENSITIVE)


FOCUS = None
CLICK = None
SCREEN = (1280, 800, 0)


def click_item(window, item):
    """Click the middle of `item`, placing the window centered in the work area."""
    w, h, top = SCREEN
    f = Atspi.Component.get_extents(window, Atspi.CoordType.WINDOW)
    e = Atspi.Component.get_extents(item, Atspi.CoordType.WINDOW)
    ox, oy = (w - f.width) // 2, top + (h - top - f.height) // 2
    x, y = ox + e.x + e.width // 2, oy + e.y + e.height // 2
    subprocess.run(f"{CLICK} {x} {y} {w} {h}", shell=True, check=False, stdout=subprocess.DEVNULL)
    say("clicked", repr(name(item)), "at", x, y)


def key_select(item, key):
    """Focus the item, as a keyboard user would, then press Space. Focus
    through AT-SPI first; GTK4 refuses that, so then Tab until it has it."""
    a, names = actions(item)
    if a is not None and "SetFocus" in names:
        a.do_action(names.index("SetFocus"))
    else:
        try:
            Atspi.Component.grab_focus(item)
        except Exception:
            pass
    time.sleep(0.3)
    if FOCUS and not has(item, Atspi.StateType.FOCUSED):
        subprocess.run(FOCUS, shell=True, check=False, stdout=subprocess.DEVNULL)
        time.sleep(0.3)
    for _ in range(12):
        if has(item, Atspi.StateType.FOCUSED):
            break
        subprocess.run(f"{key} Tab", shell=True, check=False, stdout=subprocess.DEVNULL)
        time.sleep(0.2)
    if not has(item, Atspi.StateType.FOCUSED):
        # Space would toggle whatever has the focus (KDE's "Share virtual
        # screen" adds a 1920x1080 output): try again on the next scan.
        say("no keyboard focus on", repr(name(item)), "- not pressing Space")
        return
    subprocess.run(f"{key} space", shell=True, check=False, stdout=subprocess.DEVNULL)
    say("key Space on", repr(name(item)))


GRANT_WORDS = ("allow", "remember", "restor")
TOGGLE_ROLES = {Atspi.Role.SWITCH, Atspi.Role.CHECK_BOX, Atspi.Role.TOGGLE_BUTTON}


def grant_options(nodes):
    """Turn on what a user turns on to grant control and keep the grant:
    GNOME's "Allow Remote Interaction" switch (off by default: without it
    the session gets no pointer or keyboard) and "Remember This Selection"
    (the restore token). KDE's "Allow restoring" is already on."""
    for n in nodes:
        if role(n) not in TOGGLE_ROLES or has(n, Atspi.StateType.CHECKED):
            continue
        if not any(w in name(n).lower() for w in GRANT_WORDS):
            continue
        a, names = actions(n)
        if not names:
            continue  # a labelled wrapper: its inner toggle has the action
        ok = press(n, ("toggle", "click", "press", "activate"))
        say("turned on", repr(name(n)), "->", ok)


def try_window(window, pick, key, portal=True):
    nodes = [n for n, _ in walk(window) if has(n, Atspi.StateType.SHOWING)]
    items = [n for n in nodes if role(n) in PICK_ROLES and name(n)]
    if pick and portal:
        # A single-select picker may show each source as a push button that
        # accepts on click and no Share button at all (KDE): pressing the
        # card answers the dialog.
        cards = [n for n in nodes if role(n) == Atspi.Role.PUSH_BUTTON and pick.lower() in name(n).lower()]
        if cards and not any(pick.lower() in name(n).lower() for n in items):
            ok = press(cards[0])
            say("pressed card", repr(name(cards[0])), "->", ok)
            return ok
    button = accept_button(window)
    if button is None:
        return False
    if pick:
        chosen = [n for n in items if pick.lower() in name(n).lower()]
        if not chosen:
            say(f"waiting for '{pick}' among", [name(n) for n in items][:12])
            return False
        target = chosen[0]
    elif not has(button, Atspi.StateType.SENSITIVE) and items:
        target = items[0]
    else:
        target = None
    if target is not None:
        select(target)
        say("picked", repr(name(target)))
        if not wait_sensitive(button, 1.0) and CLICK and role(target) == Atspi.Role.LIST_ITEM:
            click_item(window, target)
        if not wait_sensitive(button, 1.0) and key:
            key_select(target, key)
    grant_options(nodes)
    if not wait_sensitive(button, 2.0):
        say("accept button still insensitive in", repr(name(window)))
        return False
    ok = press(button)
    say("pressed", repr(name(button)), "in", repr(name(window)), "->", ok)
    return ok


def dump():
    d = Atspi.get_desktop(0)
    for i in range(d.get_child_count()):
        app = d.get_child_at_index(i)
        for node, depth in walk(app, limit=25):
            r = role(node)
            print("  " * depth + f"[{r.value_nick if r else '?'}] {name(node)!r} actions={actions(node)[1]}")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--pick")
    p.add_argument("--key")
    p.add_argument("--focus")
    p.add_argument("--click")
    p.add_argument("--screen", default="1280x800+0")
    p.add_argument("--log")
    p.add_argument("--dump", action="store_true")
    p.add_argument("--seconds", type=float, default=600)
    a = p.parse_args()
    global FOCUS, CLICK, SCREEN
    FOCUS, CLICK = a.focus, a.click
    size, _, top = a.screen.partition("+")
    SCREEN = (*(int(v) for v in size.split("x")), int(top or 0))
    Atspi.init()
    if a.dump:
        dump()
        return
    end = time.time() + a.seconds
    while time.time() < end:
        try:
            for app in dialog_apps():
                for i in range(app.get_child_count()):
                    w = app.get_child_at_index(i)
                    if w is None or not has(w, Atspi.StateType.SHOWING):
                        continue
                    title = (name(app), name(w))
                    if try_window(w, a.pick, a.key, "portal" in title[0]):
                        if a.log:
                            with open(a.log, "a") as f:
                                f.write(f"{time.time():.1f} {title[0]} {title[1]!r}\n")
                        time.sleep(1.0)
        except Exception as e:
            say("scan error:", e)
        time.sleep(0.3)


if __name__ == "__main__":
    main()
