"""Click-through transparent draw overlay and Answer Card for Windows.

Implements the Freefall v1 `x-draw` contract:
- At most 24 active drawings on screen (oldest non-`keep` evicted on overflow;
  8 kept max, otherwise `draw_limit`).
- Never draws over secure/password field rectangles (`draw_secure_field`).
- Renders `box`, `ellipse`, `line`, `arrow`, `stroke`, `pen`, `marker`,
  `step`, `label`, `text`, `card`, `point`, `erase`, `clear`, and `answer`.
- Single Esc clears all drawings and emits `draw.event` (`cleared`).
"""

from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..commands import Command, parse_line

MAX_ACTIVE_DRAWINGS = 24
MAX_KEPT_DRAWINGS = 8
DEFAULT_TTL_S = 6.0

NAMED_COLORS: dict[str, str] = {
    "red": "#ff3b30",
    "orange": "#ff9500",
    "yellow": "#ffcc00",
    "green": "#34c759",
    "mint": "#00c7be",
    "teal": "#30b0c7",
    "cyan": "#32ade6",
    "blue": "#007aff",
    "indigo": "#5856d6",
    "purple": "#af52de",
    "pink": "#ff2d55",
    "brown": "#a2845e",
    "gray": "#8e8e93",
    "white": "#f5f5f7",
    "black": "#111111",
}

TRANSPARENT_KEY = "#010203"


def resolve_color(raw: str | None, default: str = "#3b82f6") -> str:
    if not raw:
        return default
    c = raw.strip().lower()
    if c in NAMED_COLORS:
        return NAMED_COLORS[c]
    if c.startswith("#") and len(c) in (7, 9):
        return c[:7]
    return default


def rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and ax + aw > bx and ay < by + bh and ay + ah > by


@dataclass
class DrawItem:
    item_id: str
    kind: str
    args: dict[str, Any]
    bbox: tuple[int, int, int, int]
    color: str
    width: int = 3
    keep: bool = False
    expires_at: float | None = None
    element_ref: dict[str, Any] | None = None


@dataclass
class AnswerState:
    text: str = ""
    x: int | None = None
    y: int | None = None
    visible: bool = False


def _bbox_for(kind: str, args: dict[str, Any]) -> tuple[int, int, int, int]:
    if kind in ("box", "highlight", "ellipse", "rect"):
        return int(args["x"]), int(args["y"]), max(1, int(args["w"])), max(1, int(args["h"]))
    if kind == "circle":
        r = max(1, int(args.get("r", 18)))
        return int(args["x"]) - r, int(args["y"]) - r, 2 * r, 2 * r
    if kind in ("line", "arrow"):
        x1, y1, x2, y2 = int(args["x1"]), int(args["y1"]), int(args["x2"]), int(args["y2"])
        lx, ty = min(x1, x2), min(y1, y2)
        return lx, ty, max(4, abs(x2 - x1)), max(4, abs(y2 - y1))
    if kind == "stroke":
        pts = args.get("pts") or [[0, 0]]
        xs = [int(p[0]) for p in pts]
        ys = [int(p[1]) for p in pts]
        return min(xs), min(ys), max(4, max(xs) - min(xs)), max(4, max(ys) - min(ys))
    if kind in ("pen", "marker"):
        x, y = int(args["x"]), int(args["y"])
        xs, ys = [x], [y]
        for dx, dy in args.get("moves", []):
            x += int(dx)
            y += int(dy)
            xs.append(x)
            ys.append(y)
        return min(xs), min(ys), max(4, max(xs) - min(xs)), max(4, max(ys) - min(ys))
    if kind in ("step", "label", "text", "card", "point_at"):
        return int(args.get("x", 0)) - 12, int(args.get("y", 0)) - 12, 160, 44
    return 0, 0, 0, 0


class OverlayModel:
    """Platform-independent drawing & answer card state (tested offline)."""

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self.items: list[DrawItem] = []
        self.answer = AnswerState()
        self.paused = False
        self.secure_rects: list[tuple[int, int, int, int]] = []
        self._seq = 0

    def set_secure_rects(self, rects: list[tuple[int, int, int, int]]) -> None:
        self.secure_rects = list(rects)

    def prune_expired(self) -> bool:
        t = self._now()
        before = len(self.items)
        self.items = [it for it in self.items if it.keep or it.expires_at is None or it.expires_at > t]
        return len(self.items) != before

    def clear(self) -> list[str]:
        ids = [it.item_id for it in self.items if not it.item_id.startswith("_auto_")]
        self.items.clear()
        self.answer = AnswerState()
        return ids

    def apply_ink(self, payload: dict[str, Any]) -> str | None:
        """Apply a brain `ink.draw` event. Returns error code or None."""
        shape = payload.get("shape", "")
        if shape == "clear":
            self.clear()
            return None
        if self.paused:
            return "draw_paused"
        params = dict(payload.get("params") or {})
        ttl_ms = payload.get("ttl_ms")
        ttl = (ttl_ms / 1000.0) if isinstance(ttl_ms, (int, float)) and ttl_ms > 0 else DEFAULT_TTL_S
        return self._add_item(shape, params, payload.get("color"), ttl_s=ttl)

    def apply_command(self, cmd: Command, elements_table: dict[int, dict[str, Any]] | None = None) -> str | None:
        """Apply a parsed `Command` from `computer.commands`. Returns error code or None."""
        verb = cmd.verb
        args = dict(cmd.args)
        if verb == "clear":
            self.clear()
            return None
        if verb == "erase":
            if "id" in args:
                self.items = [it for it in self.items if it.item_id != args["id"]]
            elif all(k in args for k in ("x", "y", "w", "h")):
                box = (int(args["x"]), int(args["y"]), int(args["w"]), int(args["h"]))
                self.items = [it for it in self.items if not rects_overlap(it.bbox, box)]
            return None
        if self.paused:
            return "draw_paused"

        if verb in ("el_box", "el_step", "el_answer", "el_point"):
            el_id = args.get("el")
            el = (elements_table or {}).get(el_id) if el_id is not None else None
            if not isinstance(el, dict):
                return "stale_target"
            cx = int(el["x"]) + int(el["w"]) // 2
            cy = int(el["y"]) + int(el["h"]) // 2
            if verb == "el_box":
                verb = "box"
                args = {**args, "x": int(el["x"]), "y": int(el["y"]), "w": int(el["w"]), "h": int(el["h"])}
            elif verb == "el_step":
                verb = "step"
                args = {**args, "x": cx, "y": cy}
            elif verb == "el_point":
                verb = "point_at"
                args = {**args, "x": cx, "y": cy}
            elif verb == "el_answer":
                verb = "answer"
                args = {**args, "x": cx, "y": cy}

        if verb == "answer":
            bbox = (int(args.get("x", 0)), int(args.get("y", 0)), 360, 220)
            if "x" in args and "y" in args and any(rects_overlap(bbox, sr) for sr in self.secure_rects):
                return "draw_secure_field"
            self.answer = AnswerState(text=str(args.get("text", "")), x=args.get("x"), y=args.get("y"), visible=True)
            return None

        return self._add_item(verb, args, args.get("color"))

    def apply_line(self, line: str, width: int, height: int, elements_table=None) -> str | None:
        parsed = parse_line(line, width=width, height=height, elements=elements_table)
        if not isinstance(parsed, Command):
            return "bad_command"
        raw_table = getattr(elements_table, "_by_id", None) if elements_table else None
        return self.apply_command(parsed, raw_table)

    def _add_item(
        self,
        kind: str,
        args: dict[str, Any],
        color: str | None,
        *,
        ttl_s: float = DEFAULT_TTL_S,
    ) -> str | None:
        self.prune_expired()
        bbox = _bbox_for(kind, args)
        if any(rects_overlap(bbox, sr) for sr in self.secure_rects):
            return "draw_secure_field"
        keep = bool(args.get("keep"))
        item_id = str(args.get("id") or "")
        if item_id:
            self.items = [it for it in self.items if it.item_id != item_id]
        else:
            self._seq += 1
            item_id = f"_auto_{self._seq}"

        if keep and sum(1 for it in self.items if it.keep) >= MAX_KEPT_DRAWINGS:
            return "draw_limit"
        while len(self.items) >= MAX_ACTIVE_DRAWINGS:
            evict_idx = next((i for i, it in enumerate(self.items) if not it.keep), None)
            if evict_idx is None:
                return "draw_limit"
            self.items.pop(evict_idx)

        expires = None if keep else (self._now() + ttl_s)
        self.items.append(
            DrawItem(
                item_id=item_id,
                kind=kind,
                args=args,
                bbox=bbox,
                color=resolve_color(color, "#ff9500" if kind in ("marker", "highlight") else "#3b82f6"),
                width=max(1, min(24, int(args.get("width", 3)))),
                keep=keep,
                expires_at=expires,
            )
        )
        return None


def virtual_screen(root=None) -> tuple[int, int, int, int]:
    """(left, top, width, height) of the whole desktop across all monitors."""
    if sys.platform == "win32":
        try:
            gm = ctypes.windll.user32.GetSystemMetrics
            w, h = gm(78), gm(79)  # SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN
            if w > 0 and h > 0:
                return gm(76), gm(77), w, h  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN
        except Exception:
            pass
    if root is not None:
        return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()
    return 0, 0, 1920, 1080


class DrawOverlayWindow:
    """Click-through transparent topmost Tk overlay synchronized with OverlayModel."""

    def __init__(self, root, model: OverlayModel):
        import tkinter as tk

        self.root = root
        self.model = model
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=TRANSPARENT_KEY)
        if sys.platform == "win32":
            self.win.attributes("-transparentcolor", TRANSPARENT_KEY)

        # Cover every monitor: items use screen coordinates, so the canvas
        # origin is the virtual desktop's top-left (negative left of the main one).
        vx, vy, sw, sh = virtual_screen(root)
        self.win.geometry(f"{sw}x{sh}{vx:+d}{vy:+d}")
        self.canvas = tk.Canvas(
            self.win, width=sw, height=sh, bg=TRANSPARENT_KEY, highlightthickness=0, bd=0,
            scrollregion=(vx, vy, vx + sw, vy + sh),
        )
        self.canvas.xview_moveto(0)
        self.canvas.yview_moveto(0)
        self.canvas.pack(fill="both", expand=True)
        self.win.update_idletasks()
        self._apply_click_through()

    def _apply_click_through(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = self.win.winfo_id()
            # Tk Toplevel winfo_id() returns the wrapper frame; GetParent reaches top HWND.
            parent = ctypes.windll.user32.GetParent(hwnd)
            target = parent or hwnd
            gwl_exstyle = -20
            ws_ex_layered = 0x00080000
            ws_ex_transparent = 0x00000020
            ws_ex_toolwindow = 0x00000080
            ws_ex_noactivate = 0x08000000
            cur = ctypes.windll.user32.GetWindowLongW(target, gwl_exstyle)
            ctypes.windll.user32.SetWindowLongW(
                target,
                gwl_exstyle,
                cur | ws_ex_layered | ws_ex_transparent | ws_ex_toolwindow | ws_ex_noactivate,
            )
        except Exception:
            pass

    def redraw(self) -> None:
        self.model.prune_expired()
        self.canvas.delete("all")
        for it in self.model.items:
            self._draw_item(it)

    def _draw_item(self, it: DrawItem) -> None:
        a = it.args
        c = self.canvas
        col = it.color
        w = it.width
        if it.kind in ("box", "highlight", "rect"):
            x, y, bw, bh = int(a["x"]), int(a["y"]), int(a["w"]), int(a["h"])
            stipple = "gray25" if it.kind == "highlight" else ""
            c.create_rectangle(x, y, x + bw, y + bh, outline=col, width=w, fill=col if stipple else "", stipple=stipple)
            if a.get("label"):
                self._tag(x, max(4, y - 20), str(a["label"]), col)
        elif it.kind == "ellipse":
            x, y, bw, bh = int(a["x"]), int(a["y"]), int(a["w"]), int(a["h"])
            c.create_oval(x, y, x + bw, y + bh, outline=col, width=w)
        elif it.kind == "circle":
            x, y, r = int(a["x"]), int(a["y"]), int(a.get("r", 18))
            c.create_oval(x - r, y - r, x + r, y + r, outline=col, width=w)
            if a.get("label"):
                self._tag(x - r, max(4, y - r - 22), str(a["label"]), col)
        elif it.kind in ("line", "arrow"):
            x1, y1, x2, y2 = int(a["x1"]), int(a["y1"]), int(a["x2"]), int(a["y2"])
            arrow = "last" if it.kind == "arrow" else None
            c.create_line(x1, y1, x2, y2, fill=col, width=w, arrow=arrow, smooth=not a.get("straight"))
            if a.get("label"):
                self._tag((x1 + x2) // 2, (y1 + y2) // 2 - 14, str(a["label"]), col)
        elif it.kind == "stroke":
            pts = [coord for pt in a.get("pts", []) for coord in (int(pt[0]), int(pt[1]))]
            if len(pts) >= 4:
                c.create_line(*pts, fill=col, width=w, smooth=True)
        elif it.kind in ("pen", "marker"):
            x, y = int(a["x"]), int(a["y"])
            pts = [x, y]
            for dx, dy in a.get("moves", []):
                x += int(dx)
                y += int(dy)
                pts.extend((x, y))
            if len(pts) >= 4:
                c.create_line(*pts, fill=col, width=max(w, 12 if it.kind == "marker" else w), smooth=True)
        elif it.kind == "step":
            x, y, n = int(a["x"]), int(a["y"]), int(a.get("n", 1))
            c.create_oval(x - 14, y - 14, x + 14, y + 14, fill=col, outline="#ffffff", width=2)
            c.create_text(x, y, text=str(n), fill="#ffffff", font=("Segoe UI", 10, "bold"))
            if a.get("label"):
                self._tag(x + 18, y - 10, str(a["label"]), col)
        elif it.kind in ("label", "text", "card"):
            self._tag(int(a["x"]), int(a["y"]), str(a.get("text", "")), col)
        elif it.kind == "point_at":
            x, y = int(a["x"]), int(a["y"])
            c.create_oval(x - 16, y - 16, x + 16, y + 16, outline="#3b82f6", width=3)
            c.create_oval(x - 4, y - 4, x + 4, y + 4, fill="#3b82f6", outline="")
            if a.get("label"):
                self._tag(x + 20, y - 10, str(a["label"]), "#1d4ed8")

    def _tag(self, x: int, y: int, text: str, bg: str) -> None:
        tid = self.canvas.create_text(
            x + 6, y + 4, text=text, fill="#ffffff", anchor="nw", font=("Segoe UI", 10, "bold")
        )
        bbox = self.canvas.bbox(tid)
        if bbox:
            pad = (bbox[0] - 4, bbox[1] - 2, bbox[2] + 4, bbox[3] + 2)
            rid = self.canvas.create_rectangle(*pad, fill=bg, outline="#ffffff", width=1)
            self.canvas.tag_lower(rid, tid)
