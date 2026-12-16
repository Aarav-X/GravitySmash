"""The buddy (the drop) on screen: it follows the pointer, flies to the target, and shows the state,
the confirmation, the reply and Guide's drawings. Shapes and timings come from
BuddyViews.swift, Flight.swift and Overlay.swift.

The mouse passes through these windows (except the pills) and they never take focus.
The Rust client removes the `ai.freefall.*` classes from the capture; the drawing sheet
has another class on purpose, so the model can check where it drew.
"""

import math
import re
import time

import cairo
import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import theme as T  # noqa: E402

BOX = 120  # the drop's window; the 28 px body sits in the middle
PAD = (BOX - 28) / 2
TIP = PAD + 3
SETTLE_S = 0.5  # as on macOS: a click already on its way when the question appears cannot approve it
DOTS = {
    "listening": "canopy",
    "thinking": "canopy",
    "working": "canopy",
    "waiting": "hold",
    "error": "cutaway",
    "done": "landed",
}


def overlay(own=True):
    w = Gtk.Window(type=Gtk.WindowType.POPUP)
    w.set_visual(w.get_screen().get_rgba_visual() or w.get_screen().get_system_visual())
    w.set_app_paintable(True)
    w.set_keep_above(True)
    w.set_accept_focus(False)
    w.get_style_context().add_class("clear")
    if not own:
        w.set_wmclass("freefall-ink", "freefall-ink")
    return w


def through(w):
    """Clicks go to whatever is behind."""
    w.realize()
    w.get_window().input_shape_combine_region(cairo.Region(), 0, 0)


def drop_path(cr):
    cr.new_path()
    cr.move_to(3, 3)
    cr.line_to(18.43, 7.34)
    cr.arc(16, 16, 9, math.atan2(-8.66, 2.43), math.atan2(2.43, -8.66))
    cr.close_path()


def draw_drop(cr, state="idle", t=0.0, glow=True):
    """The 28x28 drop at the context's origin."""
    hi, lo = {"waiting": ("hold", "holdDeep"), "error": ("cutaway", "cutaway")}.get(state, ("canopyHi", "canopyDeep"))
    if glow:
        g = cairo.RadialGradient(15, 16, 4, 15, 16, 26)
        g.add_color_stop_rgba(0, *T.rgba(lo, 0.42))
        g.add_color_stop_rgba(1, *T.rgba(lo, 0))
        cr.set_source(g)
        cr.arc(15, 16, 26, 0, 7)
        cr.fill()
    cr.set_line_join(cairo.LineJoin.ROUND)
    drop_path(cr)
    fill = cairo.LinearGradient(5, 5, 23, 24)
    fill.add_color_stop_rgba(0, *T.rgba(hi))
    fill.add_color_stop_rgba(1, *T.rgba(lo))
    cr.set_source(fill)
    cr.fill_preserve()
    if state == "thinking":  # a glint crosses the body every 1.1 s
        x = (t / 1.1 % 1) * 44 - 10
        band = cairo.LinearGradient(x - 7, x - 7, x + 7, x + 7)
        band.add_color_stop_rgba(0, 1, 1, 1, 0)
        band.add_color_stop_rgba(0.5, 1, 1, 1, 0.75)
        band.add_color_stop_rgba(1, 1, 1, 1, 0)
        cr.set_source(band)
        cr.fill_preserve()
    cr.set_source_rgba(1, 1, 1, 0.95)
    cr.set_line_width(1.6)
    cr.stroke()
    cr.save()
    cr.translate(12.5, 12.5)
    cr.rotate(-math.pi / 4)
    cr.scale(4.5, 3)
    cr.arc(0, 0, 1, 0, 7)
    cr.restore()
    cr.set_source_rgba(1, 1, 1, 0.35)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.97)
    cr.set_line_cap(cairo.LineCap.ROUND)
    if state == "waiting":
        for x in (13, 17):
            cr.rectangle(x, 12.5, 2.2, 7.5)
        cr.fill()
    elif state == "error":
        cr.set_line_width(2)
        cr.move_to(16, 12)
        cr.line_to(16, 16.6)
        cr.move_to(16, 20)
        cr.line_to(16, 20.05)
        cr.stroke()
    elif state == "done":
        cr.set_line_width(1.9)
        cr.move_to(12.4, 16.4)
        cr.line_to(15, 19)
        cr.line_to(19.8, 13.4)
        cr.stroke()


def flight(a, b, seconds):
    """An upward arc with a soft start and landing, the drop tilted: f(t) -> x, y, angle, scale."""
    d = math.dist(a, b)
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2 - min(0.22 * d, 110))

    def at(t):
        u = min(1, max(0, t / seconds)) if seconds else 1
        u = 4 * u**3 if u < 0.5 else 1 - (-2 * u + 2) ** 3 / 2
        x, y = ((1 - u) ** 2 * p + 2 * u * (1 - u) * m + u * u * q for p, m, q in zip(a, mid, b))
        bell = math.sin(math.pi * u)
        tilt = max(-40, min(40, (b[0] - a[0]) / 12)) * bell
        return x, y, math.radians(tilt), 1 + 0.12 * bell

    return at


def numbers(line):
    """The numbers before the first quoted text."""
    return [float(n) for n in re.findall(r"-?\d+(?:\.\d+)?", re.split(r"[\"']", line)[0])]


def quoted(line):
    m = re.search(r"\"((?:[^\"\\]|\\.)*)\"|'((?:[^'\\]|\\.)*)'", line)
    return re.sub(r"\\(.)", r"\1", m.group(1) or m.group(2) or "") if m else ""


class Buddy:
    def __init__(self, on_stop):
        self.on_stop = on_stop
        self.visible = self.follow = True
        self.state, self.label, self.since = "idle", "", 0.0
        self.level = 0.0  # microphone level, 0 to 1
        self.pos = self.vel = None
        self.target = None  # parked on a target instead of following the pointer
        self.still = 0.0
        self.path = None
        self.landed = -9.0
        self.ink = []
        self.confirm = self.bubble = None
        self.reset = 0
        self.scale = 1

        self.win = overlay()
        self.win.set_default_size(BOX, BOX)
        self.win.resize(BOX, BOX)
        self.win.connect("draw", self._draw)
        through(self.win)
        self.sheet = overlay(own=False)  # full screen: shown only in flight or with a drawing
        self.sheet.connect("draw", self._draw_sheet)
        through(self.sheet)
        self.pill, self.talk = overlay(), overlay()
        for w in (self.pill, self.talk):
            w.set_resizable(False)
        self.last = time.monotonic()
        self._schedule(16)

    # -------------------------------------------------------------- state

    def set(self, state, label=""):
        if (state, label) == (self.state, self.label):
            return
        self.state, self.label, self.since = state, label, time.monotonic()
        if self.reset:
            GLib.source_remove(self.reset)
            self.reset = 0
        if state in ("done", "error"):
            self.reset = GLib.timeout_add(4000, self._back_to_idle)
        if state == "idle":
            self.target = None
        self._fill_pill()

    def _back_to_idle(self):
        self.reset = 0
        self.set("idle")
        return False

    def fly(self, x, y, seconds):
        """The drop's tip flies to (x, y) and waits there until the state is idle again."""
        x, y = x / self.scale, y / self.scale
        self.target = (x, y)
        if self.visible and self.pos and seconds > 0:
            self.path = (flight(self.pos, self.target, seconds - 0.05), time.monotonic(), seconds - 0.05)
            self.win.hide()
            self._sheet_on()
        else:
            self.pos = self.target
            self.landed = time.monotonic()

    def ask(self, summary, seconds, answer):
        self.confirm = {
            "summary": summary,
            "left": seconds,
            "total": seconds,
            "answer": answer,
            "hover": False,
            "since": time.monotonic(),
        }
        self.state, self.since = "waiting", time.monotonic()
        self._fill_pill()

    def reply(self, ok):
        """Answer the open question; without one, do nothing."""
        c = self.confirm
        if ok and c and time.monotonic() - c["since"] < SETTLE_S:
            return
        self.confirm = None
        if c:
            self.set("working", "Working")
            self._fill_pill()
            c["answer"](ok)

    def drop_question(self):
        self.confirm = None
        self._fill_pill()

    def say(self, words):
        T.clear(self.talk)
        label = T.text("", wrap=True, width=28)
        label.set_size_request(min(216, 12 * len(words)), -1)
        self.talk.add(T.vbox(label, css="bubble"))
        self.talk.get_child().show_all()
        start, rate = time.monotonic(), min(0.022, 0.9 / max(1, len(words)))
        self.bubble = (label, words, start, rate, start + 3 + 0.04 * len(words) + len(words) * rate)

    def draw_line(self, line, region, frame):
        """A Guide drawing: circle X Y R, arrow X1 Y1 X2 Y2, highlight X Y W H, clear."""
        verb = line.split(None, 1)[0].lower()
        if verb == "clear":
            self.ink = []
            self.sheet.queue_draw()
            return
        n = numbers(line)
        if len(n) < (3 if verb == "circle" else 4) or not region:
            return
        s = region[2] / frame[0] / self.scale
        p = [v * s for v in n[:4]]
        p[0] += region[0] / self.scale
        p[1] += region[1] / self.scale
        if verb == "arrow":
            p[2] += region[0] / self.scale
            p[3] += region[1] / self.scale
        self.ink.append((verb, p, quoted(line), time.monotonic()))
        self._sheet_on()

    def tag(self, x, y, words, wait):
        """The label of a `point`, shown when the drop lands."""
        self.ink.append(("tag", (x / self.scale, y / self.scale + 48), words, time.monotonic() + wait))
        self._sheet_on()

    # -------------------------------------------------------------- frame by frame

    def _schedule(self, ms):
        GLib.timeout_add(ms, self._tick)

    def _tick(self):
        now = time.monotonic()
        dt, self.last = min(0.05, now - self.last), now
        moving = self._move(now, dt)
        if self.confirm:
            self._count_down(dt)
        self._bubble(now)
        self.ink = [i for i in self.ink if now - i[3] < 6.8]
        if self.sheet.get_visible():
            if self.path or self.ink:
                self.sheet.queue_draw()
            else:
                self.sheet.hide()
        show = self.visible and self.pos is not None and not self.path
        if show != self.win.get_visible():
            self.win.set_visible(show)
        if show:
            self.win.move(round(self.pos[0] - TIP), round(self.pos[1] - TIP))
            self.win.queue_draw()
        self._place()
        if self.state == "thinking" and self.label and not self.confirm:
            self._shimmer(now)
        lively = moving or self.path or self.ink or self.bubble or self.confirm or now - self.landed < 0.7
        lively = lively or self.state in ("listening", "thinking", "error", "done")
        # At rest the drop only breathes: a few frames per second are enough.
        self._schedule(16 if lively else 66 if self.visible else 250)
        return False

    def _move(self, now, dt):
        self.scale = self.win.get_scale_factor()
        if self.path:
            f, start, seconds = self.path
            self.pos = f(now - start)[:2]
            if now - start >= seconds:
                self.path, self.pos, self.vel, self.landed = None, self.target, (0, 0), now
            return True
        goal = self.target
        if goal is None:
            if not self.follow and self.pos:
                return False
            _, x, y = Gdk.Display.get_default().get_default_seat().get_pointer().get_position()
            goal = (x + 24, y + 20)
        if self.pos is None:
            self.pos, self.vel = goal, (0, 0)
        k, c = 120, 0.72 * 2 * math.sqrt(120)
        self.vel = tuple(v + (k * (g - p) - c * v) * dt for v, g, p in zip(self.vel or (0, 0), goal, self.pos))
        self.pos = tuple(p + v * dt for p, v in zip(self.pos, self.vel))
        moving = math.dist(self.pos, goal) > 0.5 or math.hypot(*self.vel) > 4
        if moving:
            self.still = now
        return moving

    def _draw(self, _w, cr):
        now = time.monotonic()
        t = now - self.since
        cr.set_operator(cairo.Operator.SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.Operator.OVER)
        centre = PAD + 15
        if self.state == "listening":
            for r, a in ((21, 0.5), (27, 0.25)):
                cr.set_source_rgba(*T.rgba("canopy", a))
                cr.set_line_width(2.5)
                cr.arc(centre, centre, r + 10 * self.level + 1.2 * math.sin(now * 4), 0, 7)
                cr.stroke()
        since = now - self.landed
        if since < 0.6:
            u = since / 0.6
            cr.set_source_rgba(*T.rgba("canopy", 0.5 * (1 - u)))
            cr.set_line_width(2)
            cr.arc(TIP, TIP, 4 + 22 * u, 0, 7)
            cr.stroke()
        if self.state == "done" and t < 0.6:
            for i in range(8):
                a, r = i * math.pi / 4, 14 + 22 * t / 0.6
                cr.set_source_rgba(*T.rgba("landed", 1 - t / 0.6))
                cr.arc(centre + r * math.cos(a), centre + r * math.sin(a), 2, 0, 7)
                cr.fill()
        shake = 6 * math.sin(t / 0.4 * 6 * math.pi) * (1 - t / 0.4) if self.state == "error" and t < 0.4 else 0
        cr.translate(PAD + shake, PAD)
        rest = now - self.still - 2
        if rest > 0 and self.state == "idle":
            s = 1 + 0.035 * math.sin(rest / 3.6 * 2 * math.pi)
            cr.translate(15, 15)
            cr.scale(s, s)
            cr.translate(-15, -15)
        draw_drop(cr, self.state, now)
        return True

    # -------------------------------------------------------------- sheet: flight and drawings

    def _sheet_on(self):
        if not self.sheet.get_visible():
            screen = self.sheet.get_screen()
            self.sheet.move(0, 0)
            self.sheet.resize(screen.get_width(), screen.get_height())
            self.sheet.show()
        self.sheet.queue_draw()

    def _draw_sheet(self, _w, cr):
        now = time.monotonic()
        cr.set_operator(cairo.Operator.SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.Operator.OVER)
        for shape in self.ink:
            self._draw_ink(cr, *shape, now)
        if self.path:
            f, start, _ = self.path
            t = now - start
            for i in range(12, 0, -1):
                if t - i * 0.022 > 0:
                    x, y, _, _ = f(t - i * 0.022)
                    u = i / 12
                    cr.set_source_rgba(*T.rgba("canopy", 0.45 * (1 - u)))
                    cr.arc(x + 12, y + 12, (7 - 6 * u) / 2, 0, 7)
                    cr.fill()
            x, y, angle, s = f(t)
            cr.translate(x - 3 + 15, y - 3 + 15)
            cr.rotate(angle)
            cr.scale(s, s)
            cr.translate(-15, -15)
            draw_drop(cr, self.state, now)
        return True

    def _draw_ink(self, cr, verb, p, words, born, now):
        age = now - born
        if age < 0:
            return
        fade = min(1, (6.8 - age) / 0.8)
        grow = min(1, age / 0.35)
        cr.set_line_width(3)
        cr.set_line_cap(cairo.LineCap.ROUND)
        cr.set_source_rgba(*T.rgba("canopy", fade))
        x, y = p[0], p[1]
        if verb == "circle":
            cr.arc(x, y, max(4, p[2]), -math.pi / 2, -math.pi / 2 + 2 * math.pi * grow)
            cr.stroke()
            at = (x - p[2], y + p[2] + 8)
        elif verb == "highlight":
            cr.rectangle(x, y, p[2] * grow, p[3])
            cr.set_source_rgba(*T.rgba("hold", 0.28 * fade))
            cr.fill_preserve()
            cr.set_source_rgba(*T.rgba("hold", 0.9 * fade))
            cr.set_line_width(2)
            cr.stroke()
            at = (x, y + p[3] + 8)
        elif verb == "tag":
            at = (x, y)
        else:
            ex, ey = x + (p[2] - x) * grow, y + (p[3] - y) * grow
            a = math.atan2(p[3] - y, p[2] - x)
            cr.move_to(x, y)
            cr.line_to(ex, ey)
            for side in (2.6, -2.6):
                cr.move_to(ex, ey)
                cr.line_to(ex + 13 * math.cos(a + side), ey + 13 * math.sin(a + side))
            cr.stroke()
            at = (x, y + 8)
        if words:
            cr.select_font_face("Inter", cairo.FontSlant.NORMAL, cairo.FontWeight.BOLD)
            cr.set_font_size(13)
            e = cr.text_extents(words)
            cr.rectangle(at[0], at[1], e.width + 18, 24)
            cr.set_source_rgba(*T.rgba("panel", fade))
            cr.fill()
            cr.move_to(at[0] + 9, at[1] + 17)
            cr.set_source_rgba(*T.rgba("ink", fade))
            cr.show_text(words)

    # -------------------------------------------------------------- pills

    def _fill_pill(self):
        T.clear(self.pill)
        self.words = None
        if self.confirm:
            c = self.confirm
            self.ring = T.canvas(24, 24, self._draw_ring)
            self.count = T.text("", "ink2 callout")
            sep = T.canvas(1, 16, lambda cr: (cr.set_source_rgba(*T.rgba("hairlineStrong")), cr.paint()))
            no = T.button("Cancel", "cancel", lambda: self.reply(False))
            yes = T.button("Now", "now", lambda: self.reply(True))
            for b in (no, yes):
                b.get_child().get_style_context().add_class("label")
            what = T.text(c["summary"], "label", cut=True)
            what.set_max_width_chars(46)
            row = T.hbox(self.ring, what, self.count, sep, no, yes, css="pill confirm")
            events = Gtk.EventBox()
            events.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)

            def hover(_w, e):
                if e.detail != Gdk.NotifyType.INFERIOR:
                    c["hover"] = e.type == Gdk.EventType.ENTER_NOTIFY

            events.connect("enter-notify-event", hover)
            events.connect("leave-notify-event", hover)
            events.add(row)
            self.pill.add(events)
        elif self.label and self.state != "idle":
            self.words = T.text(self.label, "label", cut=True)
            self.words.set_max_width_chars(40)
            halt = T.button(T.canvas(8, 8, self._draw_square), "halt", self.on_stop, "Stop")
            self.pill.add(T.hbox(T.dot(DOTS.get(self.state, "canopy")), self.words, halt, css="pill"))
        if self.pill.get_child():
            self.pill.get_child().show_all()
        self._place()

    def _draw_square(self, cr):
        cr.set_source_rgba(*T.rgba("ink"))
        cr.rectangle(0, 0, 8, 8)
        cr.fill()

    def _draw_ring(self, cr):
        c = self.confirm
        if not c:
            return
        cr.set_line_width(2)
        cr.set_source_rgba(*T.rgba("hold", 0.25))
        cr.arc(12, 12, 10, 0, 7)
        cr.stroke()
        cr.set_source_rgba(*T.rgba("hold"))
        cr.arc(12, 12, 10, -math.pi / 2, -math.pi / 2 + 2 * math.pi * c["left"] / c["total"])
        cr.stroke()
        cr.set_source_rgba(*T.rgba("ink"))
        cr.select_font_face("Inter", cairo.FontSlant.NORMAL, cairo.FontWeight.BOLD)
        cr.set_font_size(10)
        n = str(math.ceil(c["left"]))
        e = cr.text_extents(n)
        cr.move_to(12 - e.width / 2 - e.x_bearing, 12 + e.height / 2)
        cr.show_text(n)

    def _count_down(self, dt):
        c = self.confirm
        if not c["hover"]:
            c["left"] -= dt
        if c["left"] <= 0:
            self.reply(False)  # no answer means no
            return
        self.count.set_text(f"in {math.ceil(c['left'])} s")
        self.ring.queue_draw()

    def _shimmer(self, now):
        at = (now / 1.1 % 1) * (len(self.label) + 4) - 2
        sky = T.COLORS["sky"][T.dark()]
        if self.words:
            self.words.set_markup(
                "".join(
                    f'<span foreground="{sky}">{GLib.markup_escape_text(ch)}</span>'
                    if abs(i - at) < 1.8
                    else GLib.markup_escape_text(ch)
                    for i, ch in enumerate(self.label)
                )
            )

    def _bubble(self, now):
        if not self.bubble:
            return
        label, words, start, rate, end = self.bubble
        if now > end + 0.4:
            self.bubble = None
            self.talk.hide()
            return
        shown = words[: int((now - start) / rate) + 1]
        if label.get_text() != shown:
            label.set_text(shown)
        self.talk.set_opacity(max(0.0, min(1.0, (end + 0.4 - now) / 0.4)))

    def _place(self):
        """The pill below the drop and the reply beside it, inside the drop's monitor."""
        if not self.pos:
            return
        x, y = self.pos[0] + 13, self.pos[1] + 13
        area = Gdk.Display.get_default().get_monitor_at_point(int(x), int(y)).get_geometry()
        for w, on in ((self.pill, self.pill.get_child() and (self.visible or self.confirm)), (self.talk, self.bubble)):
            if not on:
                if w.get_visible():
                    w.hide()
                continue
            need = w.get_preferred_size()[1]
            if w is self.pill:
                left, top = x - need.width / 2, y + 22
            else:
                left, top = x + 14, y - need.height - 4
                if left + need.width > area.x + area.width:
                    left = x - need.width - 14
            left = max(area.x, min(left, area.x + area.width - need.width))
            top = max(area.y, min(top, area.y + area.height - need.height))
            w.move(round(left), round(top))
            if not w.get_visible():
                w.show()
