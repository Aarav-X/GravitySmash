#!/usr/bin/python3
from __future__ import annotations

import ctypes
import html
import json
import math
import os
import re
import shlex
import subprocess
import sys
import threading
import time

if "libgtk4-layer-shell" not in os.environ.get("LD_PRELOAD", "") and os.path.exists("/usr/lib/libgtk4-layer-shell.so"):
    existing = os.environ.get("LD_PRELOAD", "")
    os.environ["LD_PRELOAD"] = (
        f"{existing}:/usr/lib/libgtk4-layer-shell.so" if existing else "/usr/lib/libgtk4-layer-shell.so"
    )
    os.execve(sys.executable, [sys.executable, os.path.abspath(__file__), *sys.argv[1:]], os.environ)

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
gi.require_foreign("cairo")

from gi.repository import Gdk, Gio, GLib, Gtk, Pango, PangoCairo  # noqa: E402


def click_through_shim():
    source = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ff_overlay_shim.c")
    cache_dir = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "freefall")
    target = os.path.join(cache_dir, "ff-overlay-shim.so")
    if not os.path.exists(target) or os.path.getmtime(target) < os.path.getmtime(source):
        os.makedirs(cache_dir, exist_ok=True)
        flags = subprocess.run(
            ["pkg-config", "--cflags", "--libs", "gtk4", "wayland-client"],
            capture_output=True,
            text=True,
            check=True,
        )
        tmp = f"{target}.{os.getpid()}.tmp"
        subprocess.run(
            ["cc", "-shared", "-fPIC", "-O2", "-o", tmp, source, *shlex.split(flags.stdout)],
            capture_output=True,
            text=True,
            check=True,
        )
        os.replace(tmp, target)
    lib = ctypes.CDLL(target)
    lib.ff_set_click_through.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.ff_set_click_through.restype = None
    return lib


try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402
except (ValueError, ImportError):
    Gtk4LayerShell = None

COLORS = {
    "red": "#FF3B30",
    "orange": "#FF9500",
    "yellow": "#FFCC00",
    "green": "#34C759",
    "mint": "#00C7BE",
    "teal": "#30B0C7",
    "cyan": "#32ADE6",
    "blue": "#007AFF",
    "indigo": "#5856D6",
    "purple": "#AF52DE",
    "pink": "#FF2D55",
    "brown": "#A2845E",
    "gray": "#8E8E93",
    "white": "#FFFFFF",
    "black": "#000000",
}
DEFAULT_COLOR = "#FF3B30"
ACCENT = "#FF9A78"
LIFE = 6.0
FADE_IN = 0.15
FADE_OUT = 0.8


def color_rgba(value: str | None, default: str = DEFAULT_COLOR) -> tuple[float, float, float, float]:
    raw = (value or default).strip().lower()
    if raw in COLORS:
        raw = COLORS[raw]
    if raw.startswith("#") and len(raw) in (7, 9):
        try:
            r = int(raw[1:3], 16) / 255.0
            g = int(raw[3:5], 16) / 255.0
            b = int(raw[5:7], 16) / 255.0
            a = int(raw[7:9], 16) / 255.0 if len(raw) == 9 else 1.0
            return (r, g, b, max(a, 0x40 / 255.0))
        except ValueError:
            pass
    return color_rgba(default, default)


def ease_out(u: float) -> float:
    return 1.0 - (1.0 - max(0.0, min(1.0, u))) ** 3


def rounded_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
    r = max(0.0, min(r, w / 2.0, h / 2.0))
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def layout_for(cr, text: str, size: float, weight: int = 400, width: float | None = None, mono: bool = False):
    layout = PangoCairo.create_layout(cr)
    desc = Pango.FontDescription()
    desc.set_family("monospace" if mono else "Sans")
    desc.set_absolute_size(int(size * Pango.SCALE))
    desc.set_weight(weight)
    layout.set_font_description(desc)
    layout.set_text(text, -1)
    if width is not None:
        layout.set_width(int(width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD_CHAR)
    return layout


def inline_markup(text: str) -> str:
    out = html.escape(text)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"`([^`]+)`", r'<span font_family="monospace">\1</span>', out)
    out = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", out)
    return out


def layout_size(layout) -> tuple[float, float]:
    w, h = layout.get_pixel_size()
    return float(w), float(h)


def smooth_path(cr, pts: list[tuple[float, float]], progress: float = 1.0) -> None:
    if not pts:
        return
    use = partial_points(pts, progress)
    if len(use) == 1:
        cr.move_to(*use[0])
        return
    cr.move_to(*use[0])
    if len(use) == 2:
        cr.line_to(*use[1])
        return
    for i in range(len(use) - 1):
        p0 = use[max(0, i - 1)]
        p1 = use[i]
        p2 = use[i + 1]
        p3 = use[min(len(use) - 1, i + 2)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6.0, p1[1] + (p2[1] - p0[1]) / 6.0)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6.0, p2[1] - (p3[1] - p1[1]) / 6.0)
        cr.curve_to(c1[0], c1[1], c2[0], c2[1], p2[0], p2[1])


def partial_points(pts: list[tuple[float, float]], progress: float) -> list[tuple[float, float]]:
    if progress >= 1.0 or len(pts) < 2:
        return list(pts)
    total = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
    if total <= 0:
        return list(pts)
    left = max(0.0, min(1.0, progress)) * total
    out = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        if left <= d:
            k = 0.0 if d == 0 else left / d
            out.append((a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
            break
        out.append(b)
        left -= d
    return out


def arrow_control(a: tuple[float, float], b: tuple[float, float], straight: bool) -> tuple[float, float] | None:
    if straight:
        return None
    dx, dy = b[0] - a[0], b[1] - a[1]
    d = math.hypot(dx, dy)
    if d <= 1:
        return None
    nx, ny = -dy / d, dx / d
    if ny > 0 or (ny == 0 and nx > 0):
        nx, ny = -nx, -ny
    bend = min(d * 0.2, 80.0)
    return ((a[0] + b[0]) / 2.0 + nx * bend, (a[1] + b[1]) / 2.0 + ny * bend)


class Overlay:
    def __init__(self):
        self.items: list[dict] = []
        self.timer = 0
        self.window: Gtk.ApplicationWindow | None = None
        self.area: Gtk.DrawingArea | None = None
        self.click_through_done = False
        self.click_through_lib = None
        self.stdin_eof = False
        self.quit_scheduled = False

    def activate(self, app: Gtk.Application) -> None:
        win = Gtk.ApplicationWindow(application=app)
        win.set_decorated(False)
        win.add_css_class("ff-overlay")
        provider = Gtk.CssProvider()
        provider.load_from_data(b"window.ff-overlay { background-color: transparent; }", -1)
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
        area = Gtk.DrawingArea()
        area.set_hexpand(True)
        area.set_vexpand(True)
        area.set_draw_func(self.on_draw)
        win.set_child(area)
        if Gtk4LayerShell is not None and Gtk4LayerShell.is_supported():
            Gtk4LayerShell.init_for_window(win)
            Gtk4LayerShell.set_namespace(win, "freefall-overlay")
            Gtk4LayerShell.set_layer(win, Gtk4LayerShell.Layer.OVERLAY)
            for edge in (
                Gtk4LayerShell.Edge.LEFT,
                Gtk4LayerShell.Edge.RIGHT,
                Gtk4LayerShell.Edge.TOP,
                Gtk4LayerShell.Edge.BOTTOM,
            ):
                Gtk4LayerShell.set_anchor(win, edge, True)
            Gtk4LayerShell.set_exclusive_zone(win, -1)
            Gtk4LayerShell.set_keyboard_mode(win, Gtk4LayerShell.KeyboardMode.NONE)
        win.present()
        self.window = win
        self.area = area
        GLib.timeout_add(450, self.make_click_through)
        GLib.timeout_add(1200, self.make_click_through)
        self.ensure_timer()
        if not self.items:
            GLib.timeout_add_seconds(8, self.quit_if_empty)

    def quit_if_empty(self):
        if not self.items and self.stdin_eof:
            self.quit()
            return False
        return False

    def make_click_through(self):
        try:
            surface = self.window.get_surface() if self.window is not None else None
            display = Gdk.Display.get_default()
            if surface is not None and display is not None:
                if self.click_through_lib is None:
                    self.click_through_lib = click_through_shim()
                self.click_through_lib.ff_set_click_through(
                    ctypes.c_void_p(hash(surface)), ctypes.c_void_p(hash(display))
                )
                self.click_through_done = True
        except Exception as exc:
            print(f"freefall overlay click-through: {exc}", file=sys.stderr, flush=True)
            self.schedule_quit(0)
        return False

    def quit(self) -> None:
        if self.window is not None:
            self.window.close()

    def ensure_timer(self) -> None:
        if not self.timer:
            self.timer = GLib.timeout_add(33, self.tick)

    def tick(self):
        now = time.monotonic()
        before = len(self.items)
        self.items = [it for it in self.items if not self.gone(it, now)]
        if self.area is not None:
            self.area.queue_draw()
        active = any(self.is_active(it, now) for it in self.items)
        if not active and not self.stdin_eof:
            self.timer = 0
            return False
        if not self.items and self.stdin_eof:
            self.schedule_quit(0)
        if before != len(self.items) and not self.items:
            self.timer = 0
            return False
        return True

    def gone(self, item: dict, now: float) -> bool:
        if item.get("keep") or item.get("shape") in ("answer", "point"):
            until = item.get("until")
            return until is not None and now > until
        until = item.get("until")
        return until is not None and now > until + FADE_OUT

    def is_active(self, item: dict, now: float) -> bool:
        if now < item.get("start", 0.0) + item.get("draw_time", 0.45) + FADE_IN:
            return True
        until = item.get("until")
        if until is not None and now < until + FADE_OUT:
            return True
        return False

    def opacity(self, item: dict, now: float) -> float:
        start = item.get("start", 0.0)
        until = item.get("until")
        in_k = max(0.0, min(1.0, (now - start) / FADE_IN))
        out_k = 1.0 if until is None else max(0.0, min(1.0, (until + FADE_OUT - now) / FADE_OUT))
        return in_k * out_k

    def progress(self, item: dict, now: float) -> float:
        draw_time = item.get("draw_time", 0.45)
        if draw_time <= 0:
            return 1.0
        u = max(0.0, min(1.0, (now - item.get("start", 0.0)) / draw_time))
        if item.get("shape") in ("stroke", "pen", "marker"):
            return u
        return ease_out(u)

    def handle(self, msg: dict) -> None:
        if not isinstance(msg, dict):
            return
        cmd = msg.get("cmd")
        now = time.monotonic()
        if cmd == "clear":
            self.items = []
        elif cmd == "erase":
            ids = set(str(i) for i in msg.get("ids", []))
            self.items = [it for it in self.items if it.get("id") not in ids]
        elif cmd == "point":
            item = {
                "id": "point",
                "shape": "point",
                "x": float(msg.get("x", 0.0)),
                "y": float(msg.get("y", 0.0)),
                "label": msg.get("label") or "",
                "rect": msg.get("rect"),
                "start": now,
                "until": now + 3.5,
                "keep": False,
                "draw_time": 0.3,
            }
            self.items = [it for it in self.items if it.get("shape") != "point"]
            self.items.append(item)
        elif cmd == "draw":
            spec = msg.get("spec") or {}
            placement = msg.get("placement") or {}
            shape = spec.get("shape", "")
            if not shape:
                return
            draw_time = 0.45
            if shape in ("stroke", "pen", "marker"):
                pts = [tuple(p) for p in placement.get("points", [])]
                length = sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))
                speed = float(spec.get("speed") or (900 if shape == "marker" else 1400 if shape == "stroke" else 700))
                draw_time = min(max(length / max(speed, 1.0), 0.2), 6.0)
            keep = bool(spec.get("keep")) or shape == "answer"
            item = {
                "id": str(msg.get("id") or spec.get("id") or f"item-{now}"),
                "wire_id": spec.get("id"),
                "shape": shape,
                "spec": spec,
                "rect": [float(v) for v in placement.get("rect", [0, 0, 0, 0])],
                "points": [[float(v) for v in p] for p in placement.get("points", [])],
                "anchor": [float(v) for v in placement.get("anchor", [0, 0])],
                "on_element": bool(placement.get("on_element")),
                "free_card": bool(msg.get("free_card")),
                "keep": keep,
                "start": now,
                "draw_time": draw_time,
                "until": None if keep else now + draw_time + LIFE,
            }
            existing = next((i for i, it in enumerate(self.items) if it.get("id") == item["id"]), None)
            if existing is not None:
                self.items[existing] = item
            else:
                self.items.append(item)
        if self.items:
            self.ensure_timer()
            if self.area is not None:
                self.area.queue_draw()
        if cmd == "quit":
            self.schedule_quit(0)

    def schedule_quit(self, delay_ms: int) -> None:
        if self.quit_scheduled:
            return
        self.quit_scheduled = True
        idle = int(os.environ.get("FREEFALL_OVERLAY_IDLE_MS", "20000"))

        def later():
            self.quit()
            return False

        GLib.timeout_add(max(0, delay_ms if delay_ms else idle), later)

    def on_stdin_eof(self) -> None:
        self.stdin_eof = True
        idle = int(os.environ.get("FREEFALL_OVERLAY_IDLE_MS", "20000"))
        if self.items or idle <= 0:
            self.schedule_quit(idle)
        else:
            self.schedule_quit(0)

    def on_draw(self, _area, cr, width: int, height: int) -> None:
        now = time.monotonic()
        for item in self.items:
            alpha = self.opacity(item, now)
            if alpha <= 0.001:
                continue
            progress = self.progress(item, now)
            cr.save()
            cr.push_group()
            try:
                self.draw_item(cr, item, progress, width, height, now)
            except Exception as exc:
                print(f"freefall overlay draw: {exc}", file=sys.stderr, flush=True)
            cr.pop_group_to_source()
            cr.paint_with_alpha(alpha)
            cr.restore()

    def draw_item(self, cr, item: dict, progress: float, width: int, height: int, now: float) -> None:
        shape = item["shape"]
        if shape == "point":
            self.draw_point(cr, item, progress, width, height)
            return
        spec = item["spec"]
        color = color_rgba(spec.get("color"), DEFAULT_COLOR)
        w = float(spec.get("width") or self.default_width(shape))
        text = spec.get("text")
        step = spec.get("step")
        if shape in ("box", "highlight"):
            x, y, rw, rh = item["rect"]
            rounded_rect(cr, x, y, rw, rh, min(8.0, min(rw, rh) / 3.0))
            if shape == "highlight":
                cr.set_source_rgba(color[0], color[1], color[2], 0.18)
                cr.fill_preserve()
            cr.set_source_rgba(*color)
            cr.set_line_width(w)
            cr.stroke()
            if text:
                self.draw_smart_label(cr, item, text, width, height)
        elif shape in ("circle", "ellipse"):
            x, y, rw, rh = item["rect"]
            cr.save()
            cr.translate(x + rw / 2.0, y + rh / 2.0)
            cr.scale(max(rw / 2.0, 0.1), max(rh / 2.0, 0.1))
            cr.arc(0, 0, 1, 0, 2 * math.pi)
            cr.restore()
            cr.set_source_rgba(*color)
            cr.set_line_width(w)
            cr.stroke()
            if text:
                self.draw_smart_label(cr, item, text, width, height)
        elif shape in ("line", "arrow"):
            pts = item["points"]
            if len(pts) >= 2:
                a, b = tuple(pts[0]), tuple(pts[-1])
                control = arrow_control(a, b, bool(spec.get("straight"))) if shape == "arrow" else None
                cr.set_source_rgba(*color)
                cr.set_line_width(w)
                cr.set_line_cap(1)
                if control:
                    cr.move_to(*a)
                    cr.curve_to(
                        a[0] + (control[0] - a[0]) * progress,
                        a[1] + (control[1] - a[1]) * progress,
                        b[0] + (control[0] - b[0]) * progress,
                        b[1] + (control[1] - b[1]) * progress,
                        a[0] + (b[0] - a[0]) * progress,
                        a[1] + (b[1] - a[1]) * progress,
                    )
                else:
                    cr.move_to(*a)
                    cr.line_to(a[0] + (b[0] - a[0]) * progress, a[1] + (b[1] - a[1]) * progress)
                cr.stroke()
                if shape == "arrow" and progress >= 0.98:
                    tip = b
                    ref = control or a
                    angle = math.atan2(tip[1] - ref[1], tip[0] - ref[0])
                    spread = math.pi / 7
                    size = max(12.0, w * 4.0)
                    p1 = (tip[0] - math.cos(angle - spread) * size, tip[1] - math.sin(angle - spread) * size)
                    p2 = (tip[0] - math.cos(angle + spread) * size, tip[1] - math.sin(angle + spread) * size)
                    cr.move_to(*tip)
                    cr.line_to(*p1)
                    cr.line_to(*p2)
                    cr.close_path()
                    cr.fill()
                if text:
                    self.draw_smart_label(cr, item, text, width, height)
        elif shape in ("stroke", "pen", "marker"):
            pts = [tuple(p) for p in item["points"]]
            if pts:
                cr.set_source_rgba(*color)
                if shape == "marker":
                    cr.set_source_rgba(color[0], color[1], color[2], 0.42)
                cr.set_line_width(w)
                cr.set_line_cap(1)
                cr.set_line_join(1)
                smooth_path(cr, pts, progress if shape != "stroke" else progress)
                cr.stroke()
        elif shape == "step":
            ax, ay = item["anchor"]
            badge = 26.0
            cr.set_source_rgba(*color)
            cr.arc(ax, ay, badge / 2.0, 0, 2 * math.pi)
            cr.fill()
            label = str(step if step is not None else 1)
            layout = layout_for(cr, label, 12.5, 700)
            lw, lh = layout_size(layout)
            cr.set_source_rgba(1, 1, 1, 1)
            cr.move_to(ax - lw / 2.0, ay - lh / 2.0)
            PangoCairo.show_layout(cr, layout)
            if text:
                self.draw_label_at(cr, item, text, (ax + badge / 2.0 + 8.0, ay), width, height, centered_y=True)
        elif shape == "label":
            ax, ay = item["anchor"]
            self.draw_label_at(cr, item, text or "", (ax, ay), width, height)
        elif shape == "text":
            ax, ay = item["anchor"]
            self.draw_plain_text(cr, item, text or "", ax, ay)
        elif shape in ("card", "answer"):
            self.draw_card(cr, item, width, height, progress)
        else:
            self.draw_smart_label(cr, item, text or "", width, height)

    def default_width(self, shape: str) -> float:
        return {
            "marker": 16.0,
            "arrow": 3.5,
            "stroke": 3.5,
            "pen": 3.5,
            "line": 3.0,
        }.get(shape, 3.0)

    def draw_point(self, cr, item: dict, progress: float, width: int, height: int) -> None:
        x, y = item["x"], item["y"]
        color = color_rgba(None, ACCENT)
        rect = item.get("rect")
        if rect and len(rect) == 4 and rect[2] > 2 and rect[3] > 2:
            rounded_rect(cr, rect[0] - 4, rect[1] - 4, rect[2] + 8, rect[3] + 8, 8)
            cr.set_source_rgba(color[0], color[1], color[2], 0.95)
            cr.set_line_width(3)
            cr.stroke()
        pulse = 1.0 - progress
        cr.set_source_rgba(color[0], color[1], color[2], 0.9)
        cr.arc(x, y, 5.0 + 10.0 * (1.0 - pulse), 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(color[0], color[1], color[2], 0.28)
        cr.arc(x, y, 14.0 + 10.0 * pulse, 0, 2 * math.pi)
        cr.set_line_width(2)
        cr.stroke()
        label = item.get("label")
        if label:
            y_anchor = y + 34.0
            if rect and len(rect) == 4:
                y_anchor = max(y_anchor, rect[1] + rect[3] + 8.0)
            self.draw_label_at(cr, item, label, (x, y_anchor), width, height, use_item_spec=False)

    def draw_smart_label(self, cr, item: dict, text: str, width: int, height: int) -> None:
        if not text:
            return
        shape = item["shape"]
        rect = item["rect"]
        if shape in ("arrow", "line"):
            pts = item["points"]
            a = tuple(pts[0]) if pts else tuple(item["anchor"])
            b = tuple(pts[-1]) if pts else a
            lw, lh = self.measure_label(cr, text)
            up = a[1] <= b[1]
            pos = (a[0], a[1] - lh - 12 if up else a[1] + 12)
        elif shape == "step":
            return
        else:
            ax, ay = item["anchor"]
            pos = (ax, ay + 8)
            lw, lh = self.measure_label(cr, text)
            if pos[1] + lh > height - 8:
                pos = (ax, rect[1] - lh - 8)
        self.draw_label_pill(cr, item["spec"], text, pos)

    def measure_label(self, cr, text: str, spec: dict | None = None) -> tuple[float, float]:
        layout = layout_for(cr, text, 12.5, 600, width=280)
        tw, th = layout_size(layout)
        w = tw + 44.0
        h = max(24.0, th + 10.0)
        return w, h

    def draw_label_at(
        self,
        cr,
        item: dict,
        text: str,
        anchor: tuple[float, float],
        width: int,
        height: int,
        centered_y: bool = False,
        use_item_spec: bool = True,
    ) -> None:
        if not text:
            return
        spec = item.get("spec", {}) if use_item_spec else {}
        layout = layout_for(cr, text, 12.5, 600, width=280)
        tw, th = layout_size(layout)
        w = tw + 44.0
        h = max(24.0, th + 10.0)
        x = anchor[0] - w / 2.0
        y = anchor[1] - h / 2.0 if centered_y else anchor[1]
        if x + w > width - 8:
            x = width - 8 - w
        if x < 8:
            x = 8
        if y + h > height - 8:
            y = height - 8 - h
        if y < 8:
            y = 8
        self.draw_label_pill(cr, spec, text, (x, y), rect=(x, y, w, h))

    def draw_label_pill(self, cr, spec: dict, text: str, pos: tuple[float, float], rect=None) -> None:
        layout = layout_for(cr, text, 12.5, 600, width=280)
        tw, th = layout_size(layout)
        w = tw + 44.0
        h = max(24.0, th + 10.0)
        x, y = (rect[0], rect[1]) if rect else pos
        color = color_rgba(spec.get("color") if isinstance(spec, dict) else None, DEFAULT_COLOR)
        rounded_rect(cr, x, y, w, h, min(8.0, h / 2.0))
        cr.set_source_rgba(0.09, 0.10, 0.13, 0.94)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.18)
        cr.set_line_width(1)
        cr.stroke()
        cr.set_source_rgba(*color)
        cr.arc(x + 14.0, y + h / 2.0, 4.5, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(0.96, 0.96, 0.98, 1)
        cr.move_to(x + 26.0, y + (h - th) / 2.0)
        PangoCairo.show_layout(cr, layout)

    def draw_plain_text(self, cr, item: dict, text: str, x: float, y: float) -> None:
        spec = item["spec"]
        color = color_rgba(spec.get("color"), DEFAULT_COLOR)
        layout = layout_for(cr, text, 15, 600)
        tw, th = layout_size(layout)
        rounded_rect(cr, x - 6, y - 4, tw + 34, th + 8, 6)
        cr.set_source_rgba(0.07, 0.08, 0.10, 0.78)
        cr.fill()
        cr.set_source_rgba(*color)
        cr.arc(x + 7, y + th / 2.0 + 2, 4, 0, 2 * math.pi)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 1)
        cr.move_to(x + 18, y)
        PangoCairo.show_layout(cr, layout)

    def card_content(self, cr, item: dict, max_width: float) -> tuple[list[dict], float]:
        spec = item["spec"]
        text = str(spec.get("text") or "")
        shape = item["shape"]
        blocks: list[dict] = []
        if shape == "answer":
            in_code = False
            code_lines: list[str] = []
            for raw in text.replace("\r\n", "\n").split("\n"):
                line = raw.rstrip()
                stripped = line.strip()
                if stripped.startswith("```"):
                    if in_code:
                        blocks.append({"kind": "code", "text": "\n".join(code_lines)})
                        code_lines = []
                        in_code = False
                    else:
                        in_code = True
                    continue
                if in_code:
                    code_lines.append(line)
                    continue
                if not stripped:
                    blocks.append({"kind": "space", "text": ""})
                elif stripped.startswith("### "):
                    blocks.append({"kind": "h3", "text": stripped[4:]})
                elif stripped.startswith("## "):
                    blocks.append({"kind": "h2", "text": stripped[3:]})
                elif stripped.startswith("# "):
                    blocks.append({"kind": "h1", "text": stripped[2:]})
                elif stripped in ("---", "***"):
                    blocks.append({"kind": "rule", "text": ""})
                elif stripped.startswith(("- ", "* ", "• ")):
                    blocks.append({"kind": "bullet", "text": stripped[2:]})
                else:
                    blocks.append({"kind": "p", "text": stripped})
            if in_code and code_lines:
                blocks.append({"kind": "code", "text": "\n".join(code_lines)})
        else:
            blocks = [{"kind": "p", "text": text} for text in [text]]
        measured: list[tuple[dict, object, float, float]] = []
        total_h = 16.0 + 24.0
        for block in blocks:
            kind = block["kind"]
            if kind == "space":
                total_h += 5
                continue
            if kind == "rule":
                measured.append((block, None, max_width, 9.0))
                total_h += 9.0
                continue
            if kind == "code":
                layout = layout_for(cr, block["text"], 12.0, 400, width=max_width - 16, mono=True)
            elif kind == "bullet":
                layout = layout_for(cr, "", 13.0, 400, width=max_width)
                layout.set_markup("•  " + inline_markup(block["text"]), -1)
            elif kind == "h1":
                layout = layout_for(cr, "", 18.0, 700, width=max_width)
                layout.set_markup(inline_markup(block["text"]), -1)
            elif kind == "h2":
                layout = layout_for(cr, "", 15.0, 700, width=max_width)
                layout.set_markup(inline_markup(block["text"]), -1)
            elif kind == "h3":
                layout = layout_for(cr, "", 13.5, 700, width=max_width)
                layout.set_markup(inline_markup(block["text"]), -1)
            else:
                layout = layout_for(cr, "", 13.0, 400, width=max_width)
                layout.set_markup(inline_markup(block["text"]), -1)
            lw, lh = layout_size(layout)
            extra = 8.0 if kind == "code" else 0.0
            measured.append((block, layout, lw, lh + extra))
            total_h += lh + extra + 4.0
        return measured, total_h

    def draw_card(self, cr, item: dict, width: int, height: int, progress: float) -> None:
        spec = item["spec"]
        shape = item["shape"]
        color = color_rgba(spec.get("color"), DEFAULT_COLOR)
        max_width = 380.0 if shape == "answer" else 300.0
        inner_w = max_width - 28.0
        measured, total_h = self.card_content(cr, item, inner_w)
        margin = 16.0
        top_inset = 40.0
        max_h = max(120.0, height - top_inset - margin - 8.0) if shape == "answer" else 320.0
        total_h = min(total_h, max_h)
        card_w = max_width
        card_h = max(64.0, total_h)
        rect = item["rect"]
        anchor = item["anchor"]
        if item.get("free_card"):
            x = width - margin - card_w
            y = top_inset
        else:
            ax, ay = anchor
            if item.get("on_element") and rect[2] > 0:
                target = (rect[0], rect[1], rect[2], rect[3])
            else:
                target = (ax, ay, 0.0, 0.0)
            right = target[0] + target[2] + 14.0
            left = target[0] - 14.0 - card_w
            below_x = target[0] - target[2] / 2.0 if target[2] else target[0]
            below_y = target[1] + target[3] + 14.0
            if right + card_w <= width - margin and target[1] + card_h <= height - margin:
                x, y = right, target[1]
            elif left >= margin and target[1] + card_h <= height - margin:
                x, y = left, target[1]
            else:
                x, y = below_x, below_y
            x = max(margin, min(x, width - margin - card_w))
            y = max(top_inset, min(y, max(top_inset, height - margin - card_h)))
            if item.get("on_element") or spec.get("text"):
                cr.set_source_rgba(color[0], color[1], color[2], 0.8)
                cr.set_line_width(1.5)
                cr.move_to(ax, ay)
                end_x = x if ax < x else x + card_w
                cr.line_to(end_x, y + 14.0)
                cr.stroke()
        rounded_rect(cr, x, y, card_w, card_h, 12)
        cr.set_source_rgba(0.09, 0.10, 0.13, 0.93)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.18)
        cr.set_line_width(1)
        cr.stroke()
        cr.set_source_rgba(*color)
        cr.arc(x + 16.0, y + 18.0, 4.5, 0, 2 * math.pi)
        cr.fill()
        header = layout_for(cr, "Freefall", 11.0, 700)
        cr.set_source_rgba(0.82, 0.84, 0.88, 0.9)
        cr.move_to(x + 27.0, y + 11.0)
        PangoCairo.show_layout(cr, header)
        cr.save()
        cr.rectangle(x + 10.0, y + 32.0, card_w - 20.0, card_h - 42.0)
        cr.clip()
        cursor_y = y + 36.0
        limit_y = y + card_h - 8.0
        for block, layout, _lw, lh in measured:
            if cursor_y + lh > limit_y:
                break
            kind = block["kind"]
            if kind == "space":
                cursor_y += 5.0
                continue
            if kind == "rule":
                cr.set_source_rgba(1, 1, 1, 0.16)
                cr.set_line_width(1)
                cr.move_to(x + 14.0, cursor_y + 4.0)
                cr.line_to(x + card_w - 14.0, cursor_y + 4.0)
                cr.stroke()
                cursor_y += 9.0
                continue
            if kind == "code":
                rounded_rect(cr, x + 12.0, cursor_y - 2.0, card_w - 24.0, lh, 5)
                cr.set_source_rgba(0.0, 0.0, 0.0, 0.35)
                cr.fill()
                cr.set_source_rgba(0.92, 0.94, 0.98, 1)
                cr.move_to(x + 20.0, cursor_y + 2.0)
                PangoCairo.show_layout(cr, layout)
                cursor_y += lh + 4.0
                continue
            if kind in ("h1", "h2", "h3"):
                cr.set_source_rgba(1, 1, 1, 0.98)
            else:
                cr.set_source_rgba(0.92, 0.93, 0.96, 0.96)
            cr.move_to(x + 14.0, cursor_y)
            PangoCairo.show_layout(cr, layout)
            cursor_y += lh + 4.0
        cr.restore()

    def feed(self) -> None:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            GLib.idle_add(self.handle, msg)
        GLib.idle_add(self.on_stdin_eof)


def main() -> int:
    overlay = Overlay()
    app = Gtk.Application(application_id="ai.freefall.Overlay", flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: overlay.activate(a))
    threading.Thread(target=overlay.feed, daemon=True).start()
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())
