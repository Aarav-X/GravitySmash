"""Colours for the Windows app: light and dark, a pickable accent, and a recolour walk.

`build(mode, accent)` returns one flat dict of colour tokens. `retint(root, old, new)` swaps the
old token values for the new ones on every widget already on screen, so a theme change needs no
restart. Pure Python except `system_is_dark` (Windows registry) and `retint` (Tk widgets).
"""

from __future__ import annotations

import colorsys
import re
import sys
from typing import Any

MODES = ("system", "light", "dark")
ACCENTS = {  # name -> the colour used on a dark background
    "teal": "#2DD4BF",
    "indigo": "#818CF8",
    "orange": "#F08A5D",
    "rose": "#FB7185",
}
DEFAULT_ACCENT = "teal"
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")

_BASE = {
    "dark": dict(
        BG="#0B0F17", SURFACE="#131A26", SURFACE_2="#1A2332", BORDER="#2A374D",
        FG="#EEF2F8", FG_DIM="#9AA7BD", FG_MUTED="#6A7891",
        GREEN="#4FC58A", AMBER="#F2B84B", RED="#EE5D7B", PURPLE="#A78BFA",
        HOVER="#222D41", LOG_BG="#080B11",
        OK_BG="#12332A", OK_FG="#7DE0B0", WARN_BG="#3A2D12", WARN_FG="#F8D27A",
        BANNER_BG="#2A2112", BANNER_FG="#FDE68A", ERR_BG="#40202A", ERR_FG="#FDA4B4", ERR_STRONG="#7F1D2E",
        LIVE_BG="#3B2A6B", LIVE_FG="#EDE9FE", ALLOW="#16A34A", ALLOW_HOVER="#15803D",
    ),
    "light": dict(
        BG="#EEF2F7", SURFACE="#FFFFFF", SURFACE_2="#F3F6FA", BORDER="#D8E0EC",
        FG="#0F1724", FG_DIM="#51607A", FG_MUTED="#8492A8",
        GREEN="#25915E", AMBER="#C98A10", RED="#D03A5B", PURPLE="#7C5CE0",
        HOVER="#E5EAF2", LOG_BG="#E3E9F1",
        OK_BG="#D6F2E3", OK_FG="#167048", WARN_BG="#FBEBC8", WARN_FG="#8A5A00",
        BANNER_BG="#FFF4D6", BANNER_FG="#7A4F00", ERR_BG="#FFE1E7", ERR_FG="#A4213E", ERR_STRONG="#E04467",
        LIVE_BG="#E7E0FF", LIVE_FG="#4C2FB0", ALLOW="#16A34A", ALLOW_HOVER="#15803D",
    ),
}


def system_is_dark() -> bool:
    """Windows "app mode" setting. Dark when it cannot be read (other OS, old Windows)."""
    if sys.platform != "win32":
        return True
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as k:
            return winreg.QueryValueEx(k, "AppsUseLightTheme")[0] == 0
    except OSError:
        return True


def valid_accent(accent: Any) -> str:
    """A preset name or #rrggbb; anything else falls back to the default."""
    a = str(accent or "").strip()
    if a.lower() in ACCENTS:
        return a.lower()
    return a.upper() if _HEX.match(a) else DEFAULT_ACCENT


def _rgb(h: str) -> tuple[float, float, float]:
    return int(h[1:3], 16) / 255, int(h[3:5], 16) / 255, int(h[5:7], 16) / 255


def _hex(r: float, g: float, b: float) -> str:
    return "#%02X%02X%02X" % tuple(round(max(0.0, min(1.0, v)) * 255) for v in (r, g, b))


def _mix(a: str, b: str, t: float) -> str:
    """t of b on top of a."""
    return _hex(*(x + (y - x) * t for x, y in zip(_rgb(a), _rgb(b))))


def _luma(h: str) -> float:
    r, g, b = _rgb(h)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def build(mode: str = "system", accent: str = DEFAULT_ACCENT, system_dark: bool | None = None) -> dict[str, Any]:
    """The colour tokens for a mode ("system", "light", "dark") and accent (name or #rrggbb)."""
    dark = (system_is_dark() if system_dark is None else system_dark) if mode == "system" else mode != "light"
    t: dict[str, Any] = dict(_BASE["dark" if dark else "light"])
    acc = valid_accent(accent)
    base = ACCENTS.get(acc, acc)
    h, s, v = colorsys.rgb_to_hsv(*_rgb(base))
    if dark:
        accent_hex = _hex(*colorsys.hsv_to_rgb(h, s, max(v, 0.75)))  # never too dim on a dark ground
        hover = _mix(accent_hex, "#FFFFFF", 0.18)
        soft = _mix(t["SURFACE"], accent_hex, 0.20)
        text = _mix(accent_hex, "#FFFFFF", 0.35)
    else:
        accent_hex = _hex(*colorsys.hsv_to_rgb(h, min(1.0, s + 0.05), min(v, 0.82)))  # deep enough for white text
        hover = _mix(accent_hex, "#000000", 0.15)
        soft = _mix("#FFFFFF", accent_hex, 0.14)
        text = _mix(accent_hex, "#000000", 0.20)
    t.update(
        ACCENT=accent_hex, ACCENT_HOVER=hover, ACCENT_SOFT=soft, ACCENT_TEXT=text,
        ON_ACCENT="#06201C" if _luma(accent_hex) > 0.55 else "#FDFDFD",  # not pure white: SURFACE is, and they must stay distinct
        DARK=dark, MODE=mode, ACCENT_NAME=acc,
    )
    return t


_COLOR_OPTS = (
    "bg", "fg", "activebackground", "activeforeground", "highlightbackground", "highlightcolor",
    "insertbackground", "selectbackground", "selectforeground", "disabledforeground", "troughcolor",
)


def colour_map(old: dict[str, Any], new: dict[str, Any]) -> dict[str, str]:
    """old colour value -> new colour value. A value two tokens share is left alone (ambiguous)."""
    seen: dict[str, set[str]] = {}
    for k, ov in old.items():
        nv = new.get(k)
        if k != "ACCENT_NAME" and isinstance(ov, str) and isinstance(nv, str) and ov.startswith("#"):
            seen.setdefault(ov.lower(), set()).add(nv)
    return {o: next(iter(n)) for o, n in seen.items() if len(n) == 1 and o != next(iter(n)).lower()}


def retint(widget: Any, mapping: dict[str, str]) -> None:
    """Recolour `widget` and everything below it (frames, labels, buttons, canvases, text tags)."""
    if not mapping:
        return
    try:
        for opt in _COLOR_OPTS:
            try:
                cur = str(widget.cget(opt)).lower()
            except Exception:
                continue
            if cur in mapping:
                widget.configure(**{opt: mapping[cur]})
        hov = getattr(widget, "_hover", None)  # the (normal, hover) pair that _bind_hover keeps
        if hov:
            widget._hover = tuple(mapping.get(str(c).lower(), c) for c in hov)
        kind = widget.winfo_class()
        if kind == "Canvas":
            for item in widget.find_all():
                for opt in ("fill", "outline"):
                    try:
                        cur = str(widget.itemcget(item, opt)).lower()
                    except Exception:
                        continue
                    if cur in mapping:
                        widget.itemconfigure(item, **{opt: mapping[cur]})
        elif kind == "Text":
            for tag in widget.tag_names():
                for opt in ("foreground", "background"):
                    cur = str(widget.tag_cget(tag, opt)).lower()
                    if cur in mapping:
                        widget.tag_configure(tag, **{opt: mapping[cur]})
        for child in widget.winfo_children():
            retint(child, mapping)
    except Exception:
        pass  # a widget destroyed mid-walk: nothing to recolour
