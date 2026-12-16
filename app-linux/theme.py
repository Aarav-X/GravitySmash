"""Freefall's colors, type and style: the values in Theme.swift and OnboardingStyle.swift."""

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

# name: (light, dark)
COLORS = {
    "canopy": ("#FF6233", "#FF7246"),
    "canopyHi": ("#FF8F61", "#FF9C73"),
    "canopyDeep": ("#E34A1C", "#F0582B"),
    "sky": ("#5E9BFF", "#7EAFFF"),
    "hold": ("#F2A600", "#FFBB2E"),
    "holdDeep": ("#D48A00", "#E8A010"),
    "cutaway": ("#E3365A", "#FF5577"),
    "landed": ("#1FA971", "#38C98B"),
    "ink": ("#15171C", "#F3F4F7"),
    "ink2": ("#5A606C", "#A4A9B5"),
    "ink3": ("#8C919C", "#6D7380"),
    "hairline": ("rgba(21,23,28,.10)", "rgba(255,255,255,.09)"),
    "hairlineStrong": ("rgba(21,23,28,.16)", "rgba(255,255,255,.16)"),
    "surface": ("#FFFFFF", "#1D1F26"),
    "sunken": ("#F2F3F5", "#15171C"),
    "panel": ("#FBFBFC", "#1E2028"),
    "soft": ("rgba(255,98,51,.12)", "rgba(255,114,70,.16)"),
    # onboarding
    "obInk2": ("#50555F", "#B4B9C4"),
    "obSurface": ("#FFFFFF", "#17191F"),
    "obCard": ("#F6F7F9", "#22252D"),
    "obCardOn": ("#FFF3EE", "#3A2620"),
    "obAction": ("#C93C12", "#C93C12"),
    "obAccent": ("#B33A10", "#FF9A78"),
    "obOk": ("#137A50", "#4FD39A"),
    "obLine": ("#D5D8DE", "#3A3E48"),
    "obSky": ("#A9C6F2, #D3DCEF, #F8D9C2, #F6BE9E", "#121A33, #1E2747, #3B2E4A, #5A3542"),
}

CSS = """
* { font-family: Inter, sans-serif; -gtk-icon-style: symbolic; outline: none; }
window.clear, window.clear decoration { background: none; box-shadow: none; }
.mono, .mono * { font-family: "JetBrains Mono", monospace; }
label { color: @ink; font-size: 13px; }
.display { font-size: 26px; font-weight: 600; }
.title { font-size: 15px; font-weight: 600; }
.headline { font-size: 13px; font-weight: 600; }
.label { font-size: 12px; font-weight: 600; }
.callout { font-size: 12px; }
.caption { font-size: 11px; font-weight: 500; }
label.mono { font-size: 11px; }
.ink2 { color: @ink2; } .ink3 { color: @ink3; } .hold { color: @hold; } .accent { color: @canopy; }
.cutaway { color: @cutaway; } .landed { color: @landed; }

.panel { background: @panel; border: 1px solid @hairlineStrong; border-radius: 14px;
  box-shadow: 0 6px 14px rgba(0,0,0,.28); margin: 8px 22px 30px 22px; padding: 14px; }
.card { background: @sunken; border-radius: 10px; padding: 10px; }
.offer { border: 1px solid alpha(@hold, .6); }
.rule { background: @hairline; min-height: 1px; }
.ask { background: @sunken; border: 1px solid @hairline; border-radius: 8px; min-height: 38px; padding: 0 7px 0 5px; }
.ask.focus { border-color: alpha(@canopy, .6); box-shadow: inset 0 0 0 .5px alpha(@canopy, .6); }
.ask .ghost { color: @ink3; }
.ask entry { background: none; border: none; box-shadow: none; color: @ink; font-size: 13px; min-height: 30px; padding: 0; }
entry { caret-color: @canopy; } entry selection, label selection { background: @canopy; color: white; }
button { background: none; border: none; box-shadow: none; text-shadow: none; min-height: 0; min-width: 0; padding: 0; }
button:focus { box-shadow: 0 0 0 2px alpha(@canopy, .35); }
button:disabled { opacity: .45; }
.mic { border: 1.2px solid @canopy; border-radius: 14px; min-width: 26px; min-height: 26px; color: @canopy; }
.mic.on { background: @canopy; color: white; }
.kbd { background: @surface; border: 1px solid @hairlineStrong; border-radius: 5px; padding: 1px 6px; min-height: 0;
  font-family: "JetBrains Mono"; font-size: 11px; color: @ink2; }
.track { background: @sunken; border-radius: 9px; padding: 2px; }
.track button { border-radius: 7px; min-height: 24px; transition: background 180ms ease-out; }
.track button label { font-size: 12px; font-weight: 500; }
.track button.on { background: @surface; box-shadow: 0 1px 2px rgba(0,0,0,.18); }
.track button.on label { font-weight: 600; }
.track button.off label { color: @ink3; }
.gear { min-width: 24px; min-height: 24px; color: @ink2; border-radius: 7px; } .gear:hover { background: @hairline; }
.link label { font-size: 12px; color: @ink2; } .link:hover label { color: @ink; }
.primary { background-image: linear-gradient(@canopyHi, @canopy); border-radius: 7px; min-height: 28px; padding: 0 12px;
  box-shadow: 0 2px 6px alpha(@canopy, .35); }
.primary label { color: white; font-size: 12.5px; font-weight: 600; } .primary:active { opacity: .85; }
.secondary { background: @surface; border: 1px solid @hairlineStrong; border-radius: 7px; min-height: 26px; padding: 0 11px; }
.secondary label { font-size: 12.5px; font-weight: 500; } .secondary:hover { background: @sunken; }
.stop { background: @surface; border: 1px solid @hairlineStrong; border-radius: 11px; min-height: 20px; padding: 0 7px; }

switch { background: @hairlineStrong; border: none; border-radius: 10px; min-height: 19px; min-width: 32px; padding: 0;
  box-shadow: none; transition: background 180ms; }
switch:checked { background: @canopy; }
switch slider { background: white; border: none; border-radius: 9px; min-width: 15px; min-height: 15px; margin: 2px;
  box-shadow: 0 1px 2px rgba(0,0,0,.25); }
switch image { color: transparent; -gtk-icon-transform: scale(0); margin: 0; min-width: 0; }
scale { min-height: 18px; padding: 0 6px; } scale trough { background: @hairlineStrong; border: none; min-height: 4px; border-radius: 2px; }
scale highlight { background: @canopy; border: none; border-radius: 2px; min-height: 4px; }
scale slider { background: white; border: none; box-shadow: 0 1px 3px rgba(0,0,0,.35); min-width: 14px; min-height: 14px;
  margin: -6px; border-radius: 8px; }
combobox button, .field { background: @surface; border: 1px solid @hairlineStrong; border-radius: 7px; min-height: 26px;
  padding: 0 8px; color: @ink; box-shadow: none; }
combobox label, combobox cellview { font-size: 12.5px; color: @ink; }
.field:focus { border-color: alpha(@canopy, .6); }
menu, .popup { background: @surface; color: @ink; border: 1px solid @hairlineStrong; }
menuitem { padding: 5px 10px; } menuitem:hover { background: @canopy; } menuitem:hover * { color: white; }

window.plain { background: @surface; }
window.plain headerbar { background: @surface; border: none; box-shadow: none; min-height: 38px; }
window.plain headerbar .title { color: @ink; } window.plain headerbar button { color: @ink2; min-width: 24px; min-height: 24px; }
.sidebar { background: @sunken; padding: 10px 8px; border-right: 1px solid @hairline; }
.sidebar button { border-radius: 7px; padding: 5px 7px; } .sidebar button.on { background: @canopy; }
.sidebar button.on label { color: white; }
.tile { border-radius: 5px; min-width: 20px; min-height: 20px; color: white; }
.form { background: @sunken; border: 1px solid @hairline; border-radius: 10px; }
.formrow { padding: 9px 12px; } .formrow.more { border-top: 1px solid @hairline; }
.historyrow { border-radius: 7px; padding: 4px 8px; } .historyrow.on { background: @soft; }

.pill { background: @panel; border: 1px solid @hairlineStrong; border-radius: 18px; box-shadow: 0 3px 8px rgba(0,0,0,.28);
  margin: 4px 14px 16px 14px; padding: 0 5px 0 10px; min-height: 26px; }
.pill.confirm { min-height: 34px; padding: 0 5px; }
.pill .halt { background: @hairlineStrong; border-radius: 9px; min-width: 18px; min-height: 18px; }
.pill .cancel { background: @hairlineStrong; border-radius: 12px; min-height: 24px; padding: 0 12px; }
.pill .now { border-radius: 12px; min-height: 24px; padding: 0 12px; } .pill .now label { color: @canopy; }
.bubble { background: @panel; border: 1px solid @hairlineStrong; border-radius: 14px; box-shadow: 0 4px 10px rgba(0,0,0,.28);
  margin: 4px 14px 18px 14px; padding: 9px 12px; }
.bubble label { font-size: 13.5px; font-weight: 500; }

window.ob { background: @obSurface; } .ob .sky { background-image: linear-gradient(@obSkyStops); }
.ob .big { font-size: 56px; font-weight: 700; letter-spacing: -1.5px; } .ob .lead { font-size: 21.5px; font-weight: 500; }
.ob .h1 { font-size: 32px; font-weight: 700; letter-spacing: -.6px; } .ob .sub { font-size: 16px; color: @obInk2; }
.ob .body { font-size: 13px; font-weight: 600; } .ob .t3 { font-size: 15px; font-weight: 600; }
.ob .call { font-size: 12px; color: @obInk2; } .ob .callb { font-size: 12px; font-weight: 600; }
.ob .accent { color: @obAccent; font-size: 12px; font-weight: 600; }
.ob .act { background: @obAction; border-radius: 10px; min-height: 38px; padding: 0 20px; }
.ob .act label { color: white; font-weight: 700; } .ob .act:active { opacity: .85; }
.ob .sec { background: @obCard; border: 1px solid @obLine; border-radius: 10px; min-height: 34px; padding: 0 16px; }
.ob .sec label { font-weight: 600; } .ob .quiet label { font-weight: 500; color: @obInk2; } .ob .quiet { padding: 6px 4px; }
.ob .bar { background: @obLine; border-radius: 3px; min-height: 5px; } .ob .bar.on { background: @obAction; }
.ob .obcard { background: @obCard; border: 1px solid @obLine; border-radius: 14px; padding: 12px; }
.ob .obcard.on { background: @obCardOn; border-color: @obAction; box-shadow: inset 0 0 0 1.5px @obAction; }
.ob .icon { background: @obSurface; border-radius: 8px; min-width: 30px; min-height: 30px; color: @ink; }
.ob .obcard.on .icon { background: @obAction; color: white; }
.ob .seg { background: @obSurface; border: 1px solid @obLine; border-radius: 16px; min-height: 28px; padding: 0 12px; }
.ob .seg.on { background: @obAction; border-color: @obAction; } .ob .seg label { font-size: 12px; }
.ob .seg.on label { color: white; font-weight: 600; }
.ob .tag { background: @obSurface; border: 1px solid @obLine; border-radius: 13px; min-height: 24px; padding: 0 10px; }
.ob .tag.ok { border-color: @obOk; } .ob .tag.ok label { color: @obOk; } .ob .tag label { font-size: 12px; font-weight: 600; }
.ob .key { background: @obSurface; border: 1px solid @obLine; border-radius: 9px; min-width: 20px; min-height: 38px;
  padding: 0 12px; font-size: 15px; font-weight: 600; box-shadow: 0 2px 0 rgba(0,0,0,.08); }
.ob .stripe { background: @obAction; border-radius: 2px; min-width: 4px; }
.ob .try { background: white; border-radius: 12px; box-shadow: 0 6px 18px rgba(0,0,0,.22); padding: 16px; }
.ob .try label { color: #15171C; } .ob .try .box { border: 1.5px solid #9A9A9A; border-radius: 6px; padding: 6px 10px; }
.ob .try .go { background: #EFEFF1; border-radius: 6px; padding: 6px 12px; }
"""

_settings = Gio.Settings.new("org.gnome.desktop.interface")
_provider = Gtk.CssProvider()
_listeners = []


def dark():
    return _settings.get_string("color-scheme") == "prefer-dark"


def rgba(name, alpha=None):
    c = Gdk.RGBA()
    c.parse(COLORS[name][dark()])
    return c.red, c.green, c.blue, c.alpha if alpha is None else alpha


def _apply(*_):
    css = CSS
    for name in sorted(COLORS, key=len, reverse=True):
        css = css.replace("@obSkyStops" if name == "obSky" else "@" + name, COLORS[name][dark()])
    _provider.load_from_data(css.encode())
    for f in _listeners:
        f()


def start(*listeners):
    _listeners.extend(listeners)
    screen = Gdk.Screen.get_default()
    Gtk.StyleContext.add_provider_for_screen(screen, _provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
    _settings.connect("changed::color-scheme", _apply)
    _apply()


# ---------------------------------------------------------------- parts


def add(box, *widgets, expand=None):
    for w in widgets:
        box.pack_start(w, w is expand, w is expand, 0)
    return box


def hbox(*widgets, gap=8, expand=None, css=""):
    return _styled(add(Gtk.Box(spacing=gap), *widgets, expand=expand), css)


def vbox(*widgets, gap=8, expand=None, css=""):
    return _styled(add(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=gap), *widgets, expand=expand), css)


def _styled(w, css):
    for c in css.split():
        w.get_style_context().add_class(c)
    return w


def mark(w, css, on):
    (w.get_style_context().add_class if on else w.get_style_context().remove_class)(css)


def text(s, css="", wrap=False, cut=False, select=False, width=-1):
    from gi.repository import Pango

    w = Gtk.Label(label=s, xalign=0, selectable=select)
    w.set_can_focus(False)
    if wrap:
        w.set_line_wrap(True)
        w.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        w.set_max_width_chars(width if width > 0 else 20)
    if cut:
        w.set_ellipsize(Pango.EllipsizeMode.END)
    return _styled(w, css)


def icon(name, size=13):
    w = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.MENU)
    w.set_pixel_size(size)
    return w


def button(child, css, action, tip=None):
    b = Gtk.Button()
    b.add(text(child) if isinstance(child, str) else child)
    if isinstance(child, str):
        b.get_child().set_xalign(0.5)
    b.set_valign(Gtk.Align.CENTER)
    b.connect("clicked", lambda *_: action())
    if tip:
        b.set_tooltip_text(tip)
        b.get_accessible().set_name(tip)
    return _styled(b, css)


def rule():
    return _styled(Gtk.Box(), "rule")


def clear(box):
    for w in box.get_children():
        w.destroy()


def canvas(w, h, draw):
    """A drawing area: `draw(cr)` gets the cairo context."""
    area = Gtk.DrawingArea()
    area.set_size_request(w, h)
    area.set_valign(Gtk.Align.CENTER)
    area.set_halign(Gtk.Align.CENTER)
    area.connect("draw", lambda _a, cr: draw(cr) and False)
    return area


def dot(color, size=6):
    def draw(cr):
        cr.set_source_rgba(*rgba(color))
        cr.arc(size / 2, size / 2, size / 2, 0, 7)
        cr.fill()

    return canvas(size, size, draw)
