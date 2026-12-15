"""Modern dark Windows Desktop App UI (tray, composer, confirmations, overlay, voice, settings)."""

from __future__ import annotations

import ctypes
import os
import time
import queue
import sys
import threading
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk
from typing import Any, Callable

from .._win32 import ensure_dpi_aware
from ..memory import MemoryStore
from ..notes import NoteWriter
from . import settings as app_settings
from .audio_win import MicRecorder, SpeechSpeaker, hotkey_down
from .markdown import parse_markdown
from .overlay import DrawOverlayWindow
from .panels import open_memory_notes
from .recorder import NoteRecorder, make_transcriber
from .secrets import KeyStore
from .session_client import AppCallbacks, BrainSessionClient, WinAppConfig
from . import theme
from .tray import TrayIcon

# Palette: set by _set_palette() from theme.build(); these defaults are the dark/teal theme.
_TOKENS = (
    "BG SURFACE SURFACE_2 BORDER FG FG_DIM FG_MUTED ACCENT ACCENT_HOVER ACCENT_SOFT ACCENT_TEXT ON_ACCENT "
    "GREEN AMBER RED PURPLE HOVER LOG_BG OK_BG OK_FG WARN_BG WARN_FG BANNER_BG BANNER_FG ERR_BG ERR_FG "
    "ERR_STRONG LIVE_BG LIVE_FG ALLOW ALLOW_HOVER"
).split()
PAL: dict[str, Any] = {}


def _set_palette(t: dict[str, Any]) -> None:
    """Rebind the colour names below. Widgets built afterwards use the new colours."""
    global PAL
    PAL = t
    g = globals()
    for k in _TOKENS:
        g[k] = t[k]


_set_palette(theme.build("dark"))

FONT_UI = ("Segoe UI", 10)
FONT_SM = ("Segoe UI", 9)
FONT_XS = ("Segoe UI", 8)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_TITLE = ("Segoe UI", 12, "bold")
FONT_MONO = ("Consolas", 9)

# Plain-English labels; the wire names (first column) stay as the protocol defines them.
MODE_META: list[tuple[str, str, str]] = [
    ("dry-run", "Preview", "Plans steps safely without touching your mouse or keyboard."),
    ("guide", "Show Me", "Draws highlights, arrows, and Answer Cards on screen."),
    ("background", "Hands-Free", "Acts silently while you keep working."),
    ("drive", "Take Control", "Moves the mouse and types, with safety confirmations. Press Esc twice to stop."),
]

KEY_FIELDS: list[tuple[str, str]] = [
    ("OPENAI_API_KEY", "OpenAI API Key (Voice STT & GPT models)"),
    ("OPENROUTER_API_KEY", "OpenRouter API Key (Gemini / Claude / GPT routing)"),
    ("ANTHROPIC_API_KEY", "Anthropic API Key"),
    ("GEMINI_API_KEY", "Google Gemini API Key (Planner, Live & Voice)"),
    ("GROQ_API_KEY", "Groq API Key (fast Voice STT & models)"),
    ("GNANI_API_KEY", "Gnani API Key (Indic Voice STT)"),
    ("OPENAI_COMPATIBLE_API_KEY", "Custom endpoint API Key (optional)"),
]

# Valid examples only: what the brain actually accepts.
PROVIDER_HINTS = [
    "openrouter:google/gemini-3.1-flash-lite",
    "gemini:gemini-3.1-flash-lite",
    "groq:meta-llama/llama-4-scout-17b-16e-instruct",
    "anthropic:claude-haiku-5-5",
    "openai:gpt-6-luna",
]
STT_HINTS = [
    "openai:gpt-4o-mini-transcribe",
    "groq:whisper-large-v3-turbo",
    "gemini",
    "gnani:prisma-v3.0",
    "openai-compatible:<model>",
]
DECIDER_HINTS = ["local", "openai-decisions", "structured:<provider>"]
QUICK_CHIPS = [
    ("Summarize screen", "Summarize what is on my screen in a few short bullet points."),
    ("Draft reply", "Read the message on my screen and draft a short, polite reply I can send. Do not send it."),
]


def _style_win11(win: tk.Misc, bg_hex: str | None = None) -> None:
    """Apply Win11 DWM dark title bar, caption color, border, and rounded corners."""
    if sys.platform != "win32":
        return
    try:
        win.update_idletasks()
        hwnd = win.winfo_id()
        parent = ctypes.windll.user32.GetParent(hwnd)
        target = parent or hwnd
        dwm = ctypes.windll.dwmapi
        c_int = ctypes.c_int

        def set_attr(attr: int, val: int) -> None:
            v = c_int(val)
            dwm.DwmSetWindowAttribute(target, attr, ctypes.byref(v), ctypes.sizeof(v))

        bg_hex = bg_hex or BG
        bd = BORDER
        r, g, b = int(bg_hex[1:3], 16), int(bg_hex[3:5], 16), int(bg_hex[5:7], 16)
        colorref = (b << 16) | (g << 8) | r
        set_attr(20, 1 if PAL.get("DARK", True) else 0)  # DWMWA_USE_IMMERSIVE_DARK_MODE
        set_attr(33, 2)  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
        set_attr(35, colorref)  # DWMWA_CAPTION_COLOR
        set_attr(34, (int(bd[5:7], 16) << 16) | (int(bd[3:5], 16) << 8) | int(bd[1:3], 16))  # DWMWA_BORDER_COLOR
    except Exception:
        pass


def _bind_hover(widget: tk.Widget, normal_bg: str, hover_bg: str) -> None:
    widget._hover = (normal_bg, hover_bg)  # retint() swaps these when the theme changes
    widget.bind("<Enter>", lambda _e: widget.configure(bg=widget._hover[1]), add="+")
    widget.bind("<Leave>", lambda _e: widget.configure(bg=widget._hover[0]), add="+")


class ConfirmationPill:
    """Floating bottom-center confirmation card for irreversible actions."""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.win: tk.Toplevel | None = None
        self._reply: Callable[[bool], None] | None = None
        self._timer_id: str | None = None
        self._deadline = 0.0

    def show(self, summary: str, countdown_s: float, reply: Callable[[bool], None]) -> None:
        self.dismiss(notify=False)
        self._reply = reply
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=AMBER, padx=1, pady=1)

        card = tk.Frame(win, bg=SURFACE, padx=16, pady=12)
        card.pack(fill="both", expand=True)

        top = tk.Frame(card, bg=SURFACE)
        top.pack(fill="x")
        tk.Label(top, text="CONFIRM ACTION", bg=WARN_BG, fg=AMBER, font=FONT_XS, padx=7, pady=2).pack(side="left")
        cd_lbl = tk.Label(top, text="", bg=SURFACE, fg=FG_DIM, font=FONT_SM)
        cd_lbl.pack(side="right")
        bar = tk.Canvas(card, height=4, bg=SURFACE_2, highlightthickness=0, bd=0)
        bar.pack(fill="x", pady=(8, 0))
        bar_fill = bar.create_rectangle(0, 0, 0, 4, fill=AMBER, width=0)

        tk.Label(
            card,
            text=summary,
            bg=SURFACE,
            fg=FG,
            font=FONT_BOLD,
            wraplength=420,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(8, 12))

        btns = tk.Frame(card, bg=SURFACE)
        btns.pack(fill="x")

        deny_btn = tk.Button(
            btns,
            text="Deny (Esc)",
            command=lambda: self._respond(False),
            bg=SURFACE_2,
            fg=FG,
            activebackground=HOVER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=FONT_SM,
            cursor="hand2",
        )
        deny_btn.pack(side="right", padx=(8, 0))
        _bind_hover(deny_btn, SURFACE_2, HOVER)

        allow_btn = tk.Button(
            btns,
            text="Allow",
            command=lambda: self._respond(True),
            bg=ALLOW,
            fg="#FFFFFF",
            activebackground=ALLOW_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=18,
            pady=6,
            font=FONT_BOLD,
            cursor="hand2",
        )
        allow_btn.pack(side="right")
        _bind_hover(allow_btn, ALLOW, ALLOW_HOVER)

        win.bind("<Escape>", lambda _e: self._respond(False))
        win.bind("<Return>", lambda _e: self._respond(True))
        win.update_idletasks()
        w = max(420, win.winfo_reqwidth())
        h = win.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win.geometry(f"{w}x{h}+{(sw - w) // 2}+{max(24, sh - h - 76)}")
        _style_win11(win, SURFACE)
        self.win = win
        try:  # take keyboard focus so Esc / Enter answer this card, not the app behind it
            win.focus_force()
            allow_btn.focus_set()
        except Exception:
            pass

        total = max(1.0, float(countdown_s))
        self._deadline = time.monotonic() + total

        def tick() -> None:
            if self.win is None:
                return
            left = self._deadline - time.monotonic()
            if left <= 0:
                self._respond(False)
                return
            cd_lbl.configure(text=f"Auto-denies in {int(left) + 1}s")
            width = bar.winfo_width() or w
            bar.coords(bar_fill, 0, 0, int(width * left / total), 4)
            self._timer_id = self.root.after(100, tick)

        tick()

    def _respond(self, approved: bool) -> None:
        cb = self._reply
        self.dismiss(notify=False)
        if cb is not None:
            cb(approved)

    def dismiss(self, notify: bool = False) -> None:
        if self._timer_id is not None:
            try:
                self.root.after_cancel(self._timer_id)
            except Exception:
                pass
            self._timer_id = None
        cb = self._reply
        self._reply = None
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None
        if notify and cb is not None:
            cb(False)


class AnswerCardWindow:
    """Floating bottom-right answer card for `answer` / Guide explanations."""

    def __init__(
        self,
        root: tk.Tk,
        on_insert: Callable[[str], None] | None = None,
        on_note: Callable[[str], str | None] | None = None,
    ):
        self.root = root
        self.win: tk.Toplevel | None = None
        self._text = ""
        self._on_insert = on_insert
        self._on_note = on_note

    def show(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            self.dismiss()
            return
        self._text = cleaned
        self.dismiss()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=ACCENT, padx=1, pady=1)

        card = tk.Frame(win, bg=SURFACE, padx=14, pady=12)
        card.pack(fill="both", expand=True)

        hdr = tk.Frame(card, bg=SURFACE)
        hdr.pack(fill="x", pady=(0, 8))
        tk.Label(
            hdr, text="FREEFALL ANSWER", bg=ACCENT_SOFT, fg=ACCENT_TEXT, font=FONT_XS, padx=7, pady=2
        ).pack(side="left")

        close_btn = tk.Button(
            hdr,
            text="✕",
            command=self.dismiss,
            bg=SURFACE,
            fg=FG_DIM,
            activebackground=SURFACE_2,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=6,
            pady=1,
            font=FONT_SM,
            cursor="hand2",
        )
        close_btn.pack(side="right")

        copy_btn = tk.Button(
            hdr,
            text="Copy",
            command=lambda: self._copy(copy_btn),
            bg=SURFACE_2,
            fg=FG_DIM,
            activebackground=BORDER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=8,
            pady=2,
            font=FONT_XS,
            cursor="hand2",
        )
        copy_btn.pack(side="right", padx=(0, 6))

        if self._on_insert is not None:
            ins_btn = tk.Button(
                hdr,
                text="Insert",
                command=self._insert,
                bg=SURFACE_2,
                fg=FG_DIM,
                activebackground=BORDER,
                activeforeground=FG,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=FONT_XS,
                cursor="hand2",
            )
            ins_btn.pack(side="right", padx=(0, 6))
        if self._on_note is not None:
            note_btn = tk.Button(
                hdr,
                text="Save as Note",
                command=lambda: self._save(note_btn),
                bg=SURFACE_2,
                fg=FG_DIM,
                activebackground=BORDER,
                activeforeground=FG,
                relief="flat",
                bd=0,
                padx=8,
                pady=2,
                font=FONT_XS,
                cursor="hand2",
            )
            note_btn.pack(side="right", padx=(0, 6))

        body = tk.Text(
            card,
            bg=SURFACE,
            fg=FG,
            font=FONT_UI,
            wrap="word",
            bd=0,
            highlightthickness=0,
            width=44,
            height=min(12, max(3, cleaned.count("\n") + len(cleaned) // 48 + 1)),
            padx=2,
            pady=2,
        )
        body.tag_configure("bold", font=(FONT_UI[0], FONT_UI[1], "bold"))
        body.tag_configure("h", font=(FONT_UI[0], FONT_UI[1] + 1, "bold"), foreground=ACCENT_TEXT)
        body.tag_configure("code", font=FONT_MONO, background=SURFACE_2)
        body.tag_configure("bullet", foreground=ACCENT)
        for chunk, tag in parse_markdown(cleaned):
            body.insert("end", chunk, tag or ())
        body.configure(state="disabled")
        body.pack(fill="both", expand=True)

        win.update_idletasks()
        w = min(440, max(320, win.winfo_reqwidth()))
        h = win.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win.geometry(f"{w}x{h}+{max(16, sw - w - 24)}+{max(24, sh - h - 76)}")
        _style_win11(win, SURFACE)
        self.win = win

    def _insert(self) -> None:
        text = self._text
        self.dismiss()  # give focus back to the app the answer belongs to
        if self._on_insert is not None:
            self.root.after(200, lambda: self._on_insert(text))

    def _save(self, btn: tk.Button) -> None:
        try:
            ok = self._on_note(self._text) if self._on_note else None
            btn.configure(text="Saved" if ok else "Failed")
        except Exception:
            btn.configure(text="Failed")

    def _copy(self, btn: tk.Button) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(self._text)
            btn.configure(text="Copied")
            self.root.after(1200, lambda: btn.winfo_exists() and btn.configure(text="Copy"))
        except Exception:
            pass

    def dismiss(self) -> None:
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None


class FreefallDesktopApp:
    """Modern Tkinter desktop control center + tray + draw overlay + voice/Live."""

    def __init__(self, cfg: WinAppConfig | None = None, minimized: bool = False):
        self.cfg = cfg or WinAppConfig()
        app_settings.apply_to(self.cfg, app_settings.load())  # non-secret choices from last time
        _set_palette(theme.build(self.cfg.theme, self.cfg.accent))
        self.minimized = minimized
        self.keystore = KeyStore()
        try:
            self.keys = self.keystore.load()
        except Exception:
            self.keys = {}

        for name, value in self.keys.items():  # in-process voice notes read keys like the brain does
            os.environ.setdefault(name, value)

        try:
            ensure_dpi_aware()
        except RuntimeError:
            pass

        self.root = tk.Tk()
        self.root.title("Freefall")
        self.root.configure(bg=BG)
        self._style_ttk()
        self.root.after(4000, self._poll_theme)
        self.root.resizable(False, False)
        self.root.protocol("WM_DELETE_WINDOW", self._hide)

        self._ui_q: queue.Queue[Callable[[], None]] = queue.Queue()
        self._logs: deque[str] = deque(maxlen=160)
        self._history: deque[tuple[str, str, str]] = deque(maxlen=4)
        self._mode_btns: dict[str, tk.Button] = {}
        self._logs_open = False
        self._live_on = False
        self._ptt_active = False
        self._ptt_mouse = False
        self._placeholder_on = True
        self._quit_flag = False
        self._status_text = "Starting..."
        self._provider_label = ""
        self._active_task = ""
        self._active_state = "idle"
        self._last_reply = ""

        self.mic = MicRecorder()
        self.speaker = SpeechSpeaker()
        self.memory = MemoryStore()
        self.notes = NoteWriter()
        self._recorder: NoteRecorder | None = None
        self._turns: deque[str] = deque(maxlen=20)
        self._esc_was_down = False
        self._open_was_down = False
        self.overlay_win = DrawOverlayWindow(self.root, self._make_overlay_model())
        self.confirm_pill = ConfirmationPill(self.root)
        self.answer_card = AnswerCardWindow(
            self.root,
            on_insert=lambda t: self.client.insert_answer(t),
            on_note=self._save_answer_note,
        )

        self._client_cfg = self.cfg
        self.client = self._make_client()
        self.overlay_win.model = self.client.overlay

        self._tray = TrayIcon(
            on_toggle=lambda: self._post(self._toggle_visible),
            on_mode=lambda m: self._post(lambda: self._set_mode(m)),
            on_stop=lambda: self._post(self._stop_active),
            on_quit=lambda: self._post(self.quit),
        )

        self._build_ui()
        self._position_window()
        _style_win11(self.root, BG)
        if self.minimized:
            self.root.withdraw()

    def _make_overlay_model(self):
        from .overlay import OverlayModel

        return OverlayModel()

    def _make_client(self) -> BrainSessionClient:
        cbs = AppCallbacks(
            on_status=lambda s: self._post(lambda s=s: self._on_status(s)),
            on_label=lambda l: self._post(lambda l=l: self._on_label(l)),
            on_log=lambda m: self._post(lambda m=m: self._append_log(m)),
            on_say=lambda t: self._post(lambda t=t: self._on_say(t)),
            on_draw_update=lambda: self._post(self._on_draw_update),
            on_answer=lambda t: self._post(lambda t=t: self.answer_card.show(t)),
            on_confirm=lambda cid, sm, cd, r: self._post(
                lambda cid=cid, sm=sm, cd=cd, r=r: self.confirm_pill.show(sm, cd, r)
            ),
            on_live_state=lambda d: self._post(lambda d=d: self._on_live_state(d)),
            on_live_transcript=lambda role, text, final: self._post(
                lambda r=role, t=text, f=final: self._on_transcript(r, t, f)
            ),
            on_task=lambda d: self._post(lambda d=d: self._on_task(d)),
            on_error=lambda code, msg: self._post(lambda c=code, m=msg: self._on_error(c, m)),
        )
        return BrainSessionClient(self.cfg, cbs, keys=self.keys)

    def _post(self, fn: Callable[[], None]) -> None:
        self._ui_q.put(fn)

    def _build_ui(self) -> None:
        outer = tk.Frame(self.root, bg=BG, padx=16, pady=14)
        outer.pack(fill="both", expand=True)

        # Header
        hdr = tk.Frame(outer, bg=BG)
        hdr.pack(fill="x", pady=(0, 12))

        left = tk.Frame(hdr, bg=BG)
        left.pack(side="left", fill="x", expand=True)

        title_row = tk.Frame(left, bg=BG)
        title_row.pack(fill="x")
        self._dot_cv = tk.Canvas(title_row, width=10, height=10, bg=BG, highlightthickness=0, bd=0)
        self._dot_id = self._dot_cv.create_oval(1, 1, 9, 9, fill=AMBER, outline="")
        self._dot_cv.pack(side="left", padx=(0, 8))
        tk.Label(title_row, text="Freefall", bg=BG, fg=FG, font=FONT_TITLE).pack(side="left")

        self._status_lbl = tk.Label(left, text="Starting brain...", bg=BG, fg=FG_DIM, font=FONT_XS, anchor="w")
        self._status_lbl.pack(fill="x", pady=(2, 0))

        right = tk.Frame(hdr, bg=BG)
        right.pack(side="right")

        self._live_btn = tk.Button(
            right,
            text="● Live",
            command=self._toggle_live,
            bg=SURFACE_2,
            fg=FG_DIM,
            activebackground=BORDER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=10,
            pady=4,
            font=FONT_XS,
            cursor="hand2",
        )
        self._live_btn.pack(side="left", padx=(0, 6))

        gear_btn = tk.Button(
            right,
            text="Settings",
            command=self._open_settings,
            bg=SURFACE_2,
            fg=FG,
            activebackground=BORDER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=10,
            pady=4,
            font=FONT_XS,
            cursor="hand2",
        )
        gear_btn.pack(side="left", padx=(0, 6))
        _bind_hover(gear_btn, SURFACE_2, BORDER)

        hide_btn = tk.Button(
            right,
            text="Hide",
            command=self._hide,
            bg=SURFACE_2,
            fg=FG_DIM,
            activebackground=BORDER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=8,
            pady=4,
            font=FONT_XS,
            cursor="hand2",
        )
        hide_btn.pack(side="left")
        _bind_hover(hide_btn, SURFACE_2, BORDER)

        # Actionable alert banner (hidden by default)
        self._banner = tk.Frame(outer, bg=BANNER_BG, highlightbackground=AMBER, highlightthickness=1, padx=10, pady=8)
        self._banner_lbl = tk.Label(
            self._banner, text="", bg=BANNER_BG, fg=BANNER_FG, font=FONT_SM, wraplength=275, justify="left", anchor="w"
        )
        self._banner_lbl.pack(side="left", fill="x", expand=True)
        self._banner_fix_btn = tk.Button(
            self._banner,
            text="Fix in Settings",
            command=self._open_settings,
            bg=AMBER,
            fg="#111827",
            activebackground="#D97706",
            activeforeground="#111827",
            relief="flat",
            bd=0,
            padx=9,
            pady=3,
            font=FONT_XS,
            cursor="hand2",
        )
        self._banner_fix_btn.pack(side="left", padx=(8, 4))
        tk.Button(
            self._banner,
            text="✕",
            command=self._dismiss_banner,
            bg=BANNER_BG,
            fg=BANNER_FG,
            activebackground=WARN_BG,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=4,
            pady=2,
            font=FONT_XS,
            cursor="hand2",
        ).pack(side="right")

        # First-run privacy note (one line, dismissed for good once accepted)
        self._privacy = tk.Frame(outer, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=6)
        tk.Label(
            self._privacy,
            text="Privacy: screenshots and your voice go only to the AI provider you pick. Keys stay encrypted on this PC.",
            bg=SURFACE, fg=FG_DIM, font=FONT_XS, wraplength=330, justify="left",
        ).pack(side="left")
        tk.Button(
            self._privacy, text="Got it", command=self._accept_privacy, bg=SURFACE_2, fg=FG, relief="flat",
            bd=0, padx=8, pady=2, font=FONT_XS, cursor="hand2",
        ).pack(side="right")
        if not self.cfg.privacy_ack:
            self._privacy.pack(fill="x", pady=(0, 8))

        # Segmented Mode Control
        self._seg_track = tk.Frame(outer, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=3, pady=3)
        self._seg_track.pack(fill="x", pady=(0, 4))
        for key, title, _desc in MODE_META:
            btn = tk.Button(
                self._seg_track,
                text=title,
                command=lambda k=key: self._set_mode(k),
                bg=SURFACE,
                fg=FG_DIM,
                activebackground=SURFACE_2,
                activeforeground=FG,
                relief="flat",
                bd=0,
                padx=8,
                pady=5,
                font=FONT_SM,
                cursor="hand2",
            )
            btn.pack(side="left", fill="x", expand=True, padx=1)
            self._mode_btns[key] = btn

        self._mode_hint_lbl = tk.Label(outer, text="", bg=BG, fg=FG_MUTED, font=FONT_XS, anchor="w")
        self._mode_hint_lbl.pack(fill="x", pady=(0, 10))
        self._refresh_mode_buttons()

        # Hero Ask Card
        ask_card = tk.Frame(outer, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=10, pady=10)
        ask_card.pack(fill="x", pady=(0, 10))

        self._ask_text = tk.Text(
            ask_card,
            bg=SURFACE,
            fg=FG_MUTED,
            insertbackground=FG,
            font=FONT_UI,
            height=2,
            width=46,
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=2,
            pady=2,
        )
        self._ask_text.insert("1.0", "Ask Freefall to guide, explain, or automate...")
        self._ask_text.pack(fill="x")
        self._ask_text.bind("<FocusIn>", self._on_ask_focus_in)
        self._ask_text.bind("<FocusOut>", self._on_ask_focus_out)
        self._ask_text.bind("<Return>", self._on_ask_return)

        bar = tk.Frame(ask_card, bg=SURFACE)
        bar.pack(fill="x", pady=(8, 0))

        self._ptt_btn = tk.Button(
            bar,
            text=f"Hold Mic ({self._hotkey_label()})",
            bg=SURFACE_2,
            fg=FG,
            activebackground=ERR_STRONG,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=10,
            pady=5,
            font=FONT_XS,
            cursor="hand2",
        )
        self._ptt_btn.pack(side="left")
        self._ptt_btn.bind("<ButtonPress-1>", lambda _e: self._start_talk(from_mouse=True))
        self._ptt_btn.bind("<ButtonRelease-1>", lambda _e: self._end_talk(from_mouse=True))

        self._clear_btn = tk.Button(
            bar,
            text="Clear Draw",
            command=self._clear_drawings,
            bg=SURFACE_2,
            fg=FG_DIM,
            activebackground=BORDER,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=9,
            pady=5,
            font=FONT_XS,
            cursor="hand2",
        )
        self._clear_btn.pack(side="left", padx=(6, 0))

        send_btn = tk.Button(
            bar,
            text="Send ↵",
            command=self._submit_text,
            bg=ACCENT,
            fg=ON_ACCENT,
            activebackground=ACCENT_HOVER,
            activeforeground=ON_ACCENT,
            relief="flat",
            bd=0,
            padx=12,
            pady=5,
            font=FONT_BOLD,
            cursor="hand2",
        )
        send_btn.pack(side="right")
        _bind_hover(send_btn, ACCENT, ACCENT_HOVER)

        stop_btn = tk.Button(
            bar,
            text="Stop",
            command=self._stop_active,
            bg=SURFACE_2,
            fg=RED,
            activebackground=ERR_BG,
            activeforeground=ERR_FG,
            relief="flat",
            bd=0,
            padx=9,
            pady=5,
            font=FONT_XS,
            cursor="hand2",
        )
        stop_btn.pack(side="right", padx=(0, 6))
        _bind_hover(stop_btn, SURFACE_2, ERR_BG)

        # Quick actions + notes
        chips = tk.Frame(outer, bg=BG)
        chips.pack(fill="x", pady=(0, 8))
        for label, prompt in QUICK_CHIPS:
            tk.Button(
                chips, text=label, command=lambda t=prompt: self._quick(t), bg=SURFACE_2, fg=FG,
                activebackground=BORDER, activeforeground=FG, relief="flat", bd=0, padx=9, pady=4,
                font=FONT_XS, cursor="hand2",
            ).pack(side="left", padx=(0, 6))
        self._note_btn = tk.Button(
            chips, text="\u25cf Capture note", command=self._toggle_note, bg=SURFACE_2, fg=FG,
            activebackground=BORDER, activeforeground=FG, relief="flat", bd=0, padx=9, pady=4,
            font=FONT_XS, cursor="hand2",
        )
        self._note_btn.pack(side="left", padx=(0, 6))
        tk.Button(
            chips, text="Memory & Notes", command=lambda: open_memory_notes(self), bg=SURFACE_2, fg=FG_DIM,
            activebackground=BORDER, activeforeground=FG, relief="flat", bd=0, padx=9, pady=4,
            font=FONT_XS, cursor="hand2",
        ).pack(side="right")

        # Activity Card (Current / Last Reply + Recent list)
        self._activity_card = tk.Frame(
            outer, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10
        )
        self._activity_card.pack(fill="x", pady=(0, 10))

        act_hdr = tk.Frame(self._activity_card, bg=SURFACE)
        act_hdr.pack(fill="x")
        tk.Label(act_hdr, text="ACTIVITY", bg=SURFACE, fg=FG_MUTED, font=FONT_XS).pack(side="left")
        self._task_badge = tk.Label(act_hdr, text="Idle", bg=SURFACE_2, fg=FG_DIM, font=FONT_XS, padx=7, pady=1)
        self._task_badge.pack(side="right")

        self._task_title_lbl = tk.Label(
            self._activity_card,
            text="Ready when you are.",
            bg=SURFACE,
            fg=FG,
            font=FONT_BOLD,
            wraplength=390,
            justify="left",
            anchor="w",
        )
        self._task_title_lbl.pack(fill="x", pady=(6, 2))

        self._reply_lbl = tk.Label(
            self._activity_card,
            text="Type an instruction above, or hold Ctrl+Alt+Space to speak.",
            bg=SURFACE,
            fg=FG_DIM,
            font=FONT_SM,
            wraplength=390,
            justify="left",
            anchor="w",
        )
        self._reply_lbl.pack(fill="x")

        self._recent_box = tk.Frame(self._activity_card, bg=SURFACE)
        self._recent_box.pack(fill="x", pady=(6, 0))

        # Collapsible Logs Drawer Footer
        footer = tk.Frame(outer, bg=BG)
        footer.pack(fill="x")
        self._logs_btn = tk.Button(
            footer,
            text="▸ Logs (0)",
            command=self._toggle_logs,
            bg=BG,
            fg=FG_DIM,
            activebackground=SURFACE,
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=2,
            pady=2,
            font=FONT_XS,
            cursor="hand2",
        )
        self._logs_btn.pack(side="left")
        tk.Label(footer, text="Esc×2 Stop · Minimizes to Tray", bg=BG, fg=FG_MUTED, font=FONT_XS).pack(side="right")

        self._log_drawer = tk.Frame(outer, bg=LOG_BG, highlightbackground=BORDER, highlightthickness=1)
        self._log_box = tk.Text(
            self._log_drawer,
            bg=LOG_BG,
            fg=FG_DIM,
            font=FONT_MONO,
            height=7,
            width=52,
            wrap="word",
            bd=0,
            highlightthickness=0,
            padx=8,
            pady=6,
            state="disabled",
        )
        self._log_box.pack(fill="both", expand=True)

    def _position_window(self) -> None:
        self.root.update_idletasks()
        w = max(448, self.root.winfo_reqwidth())
        h = self.root.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        self.root.geometry(f"{w}x{h}+{max(12, sw - w - 20)}+{max(20, sh - h - 64)}")

    def _refresh_mode_buttons(self) -> None:
        cur = self.cfg.mode
        for key, _title, desc in MODE_META:
            btn = self._mode_btns.get(key)
            if btn is None:
                continue
            if key == cur:
                fill = ACCENT if key in ("guide", "drive") else SURFACE_2
                btn.configure(bg=fill, fg=FG, font=FONT_BOLD)
                self._mode_hint_lbl.configure(text=desc)
            else:
                btn.configure(bg=SURFACE, fg=FG_DIM, font=FONT_SM)

    def _on_ask_focus_in(self, _evt=None) -> None:
        if self._placeholder_on:
            self._placeholder_on = False
            self._ask_text.delete("1.0", "end")
            self._ask_text.configure(fg=FG)

    def _on_ask_focus_out(self, _evt=None) -> None:
        if not self._ask_text.get("1.0", "end").strip():
            self._placeholder_on = True
            self._ask_text.insert("1.0", "Ask Freefall to guide, explain, or automate...")
            self._ask_text.configure(fg=FG_MUTED)

    def _on_ask_return(self, evt) -> str | None:
        if evt.state & 0x0001:  # Shift+Return inserts newline
            return None
        self._submit_text()
        return "break"

    def _submit_text(self) -> None:
        if self._placeholder_on:
            return
        text = self._ask_text.get("1.0", "end").strip()
        if not text:
            return
        self._ask_text.delete("1.0", "end")
        self._active_task = text
        self._active_state = "running"
        self._render_activity()
        self._append_log(f"You: {text}")
        self.client.send_text(text)

    def _set_mode(self, mode: str) -> None:
        if mode == self.cfg.mode:
            return
        if mode == "drive" and not self.cfg.drive_consent:
            ok = messagebox.askyesno(
                "Enable Drive Mode?",
                "Drive mode lets Freefall move your mouse and press keys (with confirmations for Send/Delete/Pay).\n\n"
                "Remember: press Esc twice at any time for an instant Emergency Stop.\n\nEnable Drive mode?",
                parent=self.root,
            )
            if not ok:
                return
            self.cfg.drive_consent = True
        self.cfg.mode = mode
        self._refresh_mode_buttons()
        self._append_log(f"Mode -> {mode}")
        self.client.reconnect(self.cfg, self.keys)
        self.overlay_win.model = self.client.overlay

    def _toggle_live(self) -> None:
        target = not self._live_on
        self.client.set_live(target)

    def _stop_active(self) -> None:
        self.speaker.stop()
        self._end_talk()
        if self._live_on:
            self.client.set_live(False)
        self.client.stop_task()
        self._active_state = "stopped"
        self._render_activity()

    def _clear_drawings(self) -> None:
        ids = self.overlay_win.model.clear()
        self.overlay_win.redraw()
        self.answer_card.dismiss()
        if ids:
            self.client.emit_draw_cleared(ids)

    def _start_talk(self, from_mouse: bool = False) -> None:
        if self._ptt_active:
            return
        self._ptt_active = True
        self._ptt_mouse = from_mouse
        if self.mic.start():
            self._ptt_btn.configure(text="● Listening... (Release to send)", bg=RED, fg="#FFFFFF")
        else:
            self._ptt_active = False
            self._ptt_mouse = False
            self._show_banner("No microphone device could be opened on this PC.", show_fix=False)

    def _end_talk(self, from_mouse: bool = False) -> None:
        if from_mouse and not self._ptt_mouse:
            return
        if not self._ptt_active:
            return
        self._ptt_active = False
        self._ptt_mouse = False
        for chunk in self.mic.drain():
            self.client.send_audio_chunk(chunk)
        self.mic.stop()
        self._ptt_btn.configure(text=f"Hold Mic ({self._hotkey_label()})", bg=SURFACE_2, fg=FG)
        if not self.client.end_audio():
            self._append_log("[voice] No audio captured (mic quiet or device idle)")

    def _on_status(self, status: str) -> None:
        self._status_text = status
        low = status.lower()
        col = GREEN if "connected" in low else (RED if "error" in low or "closed" in low else AMBER)
        self._dot_cv.itemconfigure(self._dot_id, fill=col)
        label = status if not self._provider_label else f"{status} · {self._provider_label}"
        self._status_lbl.configure(text=label[:72])
        self._tray.set_tooltip(f"Freefall ({self.cfg.mode}) — {status}")

    def _on_label(self, label: str) -> None:
        self._provider_label = label
        self._on_status(self._status_text)

    def _on_say(self, text: str) -> None:
        self._last_reply = text
        self._render_activity()
        self._append_log(f"Freefall: {text}")
        if self.cfg.speak_replies:
            self.speaker.speak(text)

    def _on_draw_update(self) -> None:
        self.overlay_win.redraw()
        has_items = bool(self.overlay_win.model.items)
        self._clear_btn.configure(fg=FG if has_items else FG_DIM)

    def _on_live_state(self, data: dict[str, Any]) -> None:
        self._live_on = bool(data.get("on"))
        if self._live_on:
            self._live_btn.configure(text="● Live On", bg=LIVE_BG, fg=LIVE_FG)
        else:
            self._live_btn.configure(text="● Live", bg=SURFACE_2, fg=FG_DIM)

    def _on_transcript(self, role: str, text: str, final: bool) -> None:
        if final and text.strip():
            self._append_log(f"[{role}] {text.strip()}")
            if role == "assistant":
                self._last_reply = text.strip()
                self._render_activity()

    def _on_task(self, data: dict[str, Any]) -> None:
        state = str(data.get("state", "running"))
        title = str(data.get("title") or self._active_task or "Task")
        self._active_task = title
        self._active_state = state
        if state in ("done", "error", "cancelled"):
            self._history.appendleft((state, title, self._last_reply))
            if state == "done":
                self._remember_turn(title, self._last_reply)
        self._render_activity()

    def _remember_turn(self, title: str, reply: str) -> None:
        """Keep a short rolling summary of recent tasks and send it as memory.set."""
        from ..memory import RollingSummary

        self._turns.append(f"{title[:80]} -> {reply[:120]}" if reply else title[:80])
        try:
            self.memory.update_summary(RollingSummary.compact(list(self._turns), 600))
            self.client.set_memory(self.memory.render_for_prompt())
        except Exception as exc:
            self._append_log(f"[memory] {exc}")

    def _on_error(self, code: str, message: str) -> None:
        self._append_log(f"[error:{code}] {message}")
        low = message.lower()
        if code in ("audio", "missing_key", "auth") or "api key" in low or "missing" in low:
            self._show_banner(message, show_fix=True)
        else:
            self._show_banner(f"{code}: {message}" if code else message, show_fix=False)

    def _show_banner(self, text: str, *, show_fix: bool = True) -> None:
        self._banner_lbl.configure(text=text)
        if show_fix:
            self._banner_fix_btn.pack(side="left", padx=(8, 4))
        else:
            self._banner_fix_btn.pack_forget()
        self._banner.pack(fill="x", pady=(0, 10), before=self._seg_track)
        self._position_window()

    def _dismiss_banner(self) -> None:
        self._banner.pack_forget()
        self._position_window()

    def _render_activity(self) -> None:
        state_colors = {
            "running": (ACCENT_SOFT, ACCENT_TEXT, "Running"),
            "done": (OK_BG, OK_FG, "Done"),
            "stopped": (WARN_BG, WARN_FG, "Stopped"),
            "cancelled": (WARN_BG, WARN_FG, "Cancelled"),
            "error": (ERR_BG, ERR_FG, "Error"),
        }
        bg, fg, label = state_colors.get(self._active_state, (SURFACE_2, FG_DIM, "Idle"))
        self._task_badge.configure(bg=bg, fg=fg, text=label)
        self._task_title_lbl.configure(text=self._active_task or "Ready when you are.")
        self._reply_lbl.configure(
            text=self._last_reply or "Type an instruction above, or hold Ctrl+Alt+Space to speak."
        )
        for child in self._recent_box.winfo_children():
            child.destroy()
        for st, title, _rep in list(self._history)[:3]:
            row = tk.Frame(self._recent_box, bg=SURFACE)
            row.pack(fill="x", pady=1)
            dot_c = GREEN if st == "done" else (RED if st == "error" else AMBER)
            tk.Label(row, text="●", bg=SURFACE, fg=dot_c, font=FONT_XS).pack(side="left", padx=(0, 6))
            tk.Label(row, text=title[:54], bg=SURFACE, fg=FG_DIM, font=FONT_XS, anchor="w").pack(side="left")

    def _append_log(self, msg: str) -> None:
        self._logs.append(msg)
        if self._logs_open:
            self._sync_log_box()
        self._logs_btn.configure(text=f"{'▾' if self._logs_open else '▸'} Logs ({len(self._logs)})")

    def _sync_log_box(self) -> None:
        self._log_box.configure(state="normal")
        self._log_box.delete("1.0", "end")
        self._log_box.insert("1.0", "\n".join(self._logs))
        self._log_box.see("end")
        self._log_box.configure(state="disabled")

    def _toggle_logs(self) -> None:
        self._logs_open = not self._logs_open
        if self._logs_open:
            self._sync_log_box()
            self._log_drawer.pack(fill="x", pady=(6, 0))
        else:
            self._log_drawer.pack_forget()
        self._logs_btn.configure(text=f"{'▾' if self._logs_open else '▸'} Logs ({len(self._logs)})")
        self._position_window()

    def _toggle_visible(self) -> None:
        if self.root.state() == "withdrawn":
            self.root.deiconify()
            self.root.lift()
            _style_win11(self.root, BG)
        else:
            self._hide()

    def _hide(self) -> None:
        self.root.withdraw()

    def _open_settings(self) -> None:
        dlg = tk.Toplevel(self.root)
        dlg.title("Freefall Settings")
        dlg.configure(bg=BG)
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()
        _style_win11(dlg, BG)

        body = tk.Frame(dlg, bg=BG, padx=18, pady=14)
        body.pack(fill="both", expand=True)

        tk.Label(body, text="API Keys (Windows DPAPI Encrypted)", bg=BG, fg=FG, font=FONT_BOLD).pack(anchor="w")
        tk.Label(
            body,
            text="Stored encrypted for your Windows user only. One key is enough to start.",
            bg=BG,
            fg=FG_MUTED,
            font=FONT_XS,
        ).pack(anchor="w", pady=(2, 8))

        key_vars: dict[str, tk.StringVar] = {}
        keys_card = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        keys_card.pack(fill="x", pady=(0, 10))
        for i, (env_name, label) in enumerate(KEY_FIELDS):
            cell = tk.Frame(keys_card, bg=SURFACE)
            cell.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 10 if i % 2 == 0 else 0), pady=3)
            keys_card.columnconfigure(i % 2, weight=1)
            top_r = tk.Frame(cell, bg=SURFACE)
            top_r.pack(fill="x")
            tk.Label(top_r, text=label, bg=SURFACE, fg=FG_DIM, font=FONT_XS).pack(side="left")
            if self.keys.get(env_name):
                tk.Label(top_r, text="Saved", bg=OK_BG, fg=OK_FG, font=FONT_XS, padx=6).pack(side="right")
            var = tk.StringVar(value=self.keys.get(env_name, ""))
            key_vars[env_name] = var
            tk.Entry(
                cell,
                textvariable=var,
                show="\u2022",
                bg=SURFACE_2,
                fg=FG,
                insertbackground=FG,
                relief="flat",
                bd=5,
                width=26,
                font=FONT_MONO,
            ).pack(fill="x", pady=(2, 0))

        # ---- local servers (live status)
        loc_hdr = tk.Frame(body, bg=BG)
        loc_hdr.pack(fill="x")
        tk.Label(loc_hdr, text="Local models", bg=BG, fg=FG, font=FONT_BOLD).pack(side="left")
        loc_card = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        loc_card.pack(fill="x", pady=(6, 10))
        probe_rows: dict[str, tuple[tk.Label, tk.Label]] = {}
        for name in ("Ollama", "whisper.cpp"):
            row = tk.Frame(loc_card, bg=SURFACE)
            row.pack(fill="x", pady=2)
            badge = tk.Label(row, text="checking", bg=SURFACE_2, fg=FG_DIM, font=FONT_XS, padx=7, pady=1)
            badge.pack(side="left")
            info = tk.Label(row, text=name, bg=SURFACE, fg=FG_DIM, font=FONT_XS)
            info.pack(side="left", padx=8)
            probe_rows[name] = (badge, info)

        prov_var = tk.StringVar(value=self.cfg.provider)
        stt_var = tk.StringVar(value=self.cfg.stt)
        dec_var = tk.StringVar(value=self.cfg.decider)
        live_var = tk.StringVar(value=self.cfg.live_provider)
        lang_var = tk.StringVar(value=self.cfg.stt_language)
        url_var = tk.StringVar(value=self.cfg.stt_base_url)
        ptt_var = tk.StringVar(value=self.cfg.hotkey)
        box_var = tk.StringVar(value=self.cfg.open_box_hotkey)
        speak_var = tk.BooleanVar(value=self.cfg.speak_replies)
        conf_var = tk.BooleanVar(value=self.cfg.confirmations)

        tk.Label(body, text="Models & Behavior", bg=BG, fg=FG, font=FONT_BOLD).pack(anchor="w", pady=(2, 6))
        opts = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=8)
        opts.pack(fill="x", pady=(0, 10))
        combos: dict[str, ttk.Combobox] = {}
        fields = (
            ("provider", "Model (empty = automatic)", prov_var, PROVIDER_HINTS),
            ("stt", "Voice to text (empty = automatic)", stt_var, STT_HINTS),
            ("decider", "Safety checker (empty = default)", dec_var, DECIDER_HINTS),
            ("live", "Live model (empty = default)", live_var, ["gemini-live", "openai-realtime"]),
        )
        for i, (key, lbl, var, hints) in enumerate(fields):
            cell = tk.Frame(opts, bg=SURFACE)
            cell.grid(row=i // 2, column=i % 2, sticky="ew", padx=(0, 10 if i % 2 == 0 else 0), pady=3)
            opts.columnconfigure(i % 2, weight=1)
            tk.Label(cell, text=lbl, bg=SURFACE, fg=FG_DIM, font=FONT_XS).pack(anchor="w")
            cb = ttk.Combobox(cell, textvariable=var, values=hints, width=28, font=FONT_SM)
            cb.pack(fill="x", pady=(2, 0))
            combos[key] = cb
        extra = (
            ("Voice language (e.g. en, hi; empty = auto)", lang_var),
            ("Custom voice endpoint URL (for openai-compatible)", url_var),
            ("Push-to-talk keys (hold)", ptt_var),
            ("Show / hide window keys", box_var),
        )
        for j, (lbl, var) in enumerate(extra, start=len(fields)):
            cell = tk.Frame(opts, bg=SURFACE)
            cell.grid(row=j // 2, column=j % 2, sticky="ew", padx=(0, 10 if j % 2 == 0 else 0), pady=3)
            tk.Label(cell, text=lbl, bg=SURFACE, fg=FG_DIM, font=FONT_XS).pack(anchor="w")
            tk.Entry(
                cell, textvariable=var, bg=SURFACE_2, fg=FG, insertbackground=FG, relief="flat", bd=5, font=FONT_SM
            ).pack(fill="x", pady=(2, 0))

        chk_row = tk.Frame(opts, bg=SURFACE)
        chk_row.grid(row=6, column=0, columnspan=2, sticky="w", pady=(8, 0))
        for text, var in (("Speak replies aloud", speak_var), ("Confirm risky actions", conf_var)):
            tk.Checkbutton(
                chk_row,
                text=text,
                variable=var,
                bg=SURFACE,
                fg=FG,
                selectcolor=SURFACE_2,
                activebackground=SURFACE,
                activeforeground=FG,
                font=FONT_SM,
            ).pack(side="left", padx=(0, 14))

        def apply_probes(found: list[app_settings.Probe]) -> None:
            if not dlg.winfo_exists():
                return
            for pr in found:
                badge, info = probe_rows[pr.name]
                badge.configure(
                    text=pr.badge,
                    bg=OK_BG if pr.up else WARN_BG,
                    fg=OK_FG if pr.up else WARN_FG,
                )
                info.configure(text=f"{pr.name}: " + (", ".join(pr.models[:3]) if pr.models else pr.url))
                if pr.name == "Ollama" and pr.models:
                    combos["provider"].configure(values=[f"ollama:{m}" for m in pr.models] + PROVIDER_HINTS)
                if pr.name == "whisper.cpp" and pr.up:
                    combos["stt"].configure(values=["whisper-local"] + STT_HINTS)

        def refresh_probes() -> None:
            def work() -> None:
                found = app_settings.probe_local()
                self._post(lambda: apply_probes(found))

            threading.Thread(target=work, daemon=True).start()

        tk.Button(
            loc_hdr, text="Refresh", command=refresh_probes, bg=SURFACE_2, fg=FG_DIM, relief="flat", bd=0,
            padx=8, pady=2, font=FONT_XS, cursor="hand2",
        ).pack(side="right")
        refresh_probes()

        self._appearance_card(body)

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x")

        def save_and_apply() -> None:
            new_keys = {k: v.get().strip() for k, v in key_vars.items() if v.get().strip()}
            self.keystore.save(new_keys)
            self.keys = new_keys
            for name, value in new_keys.items():
                os.environ[name] = value
            self.cfg.provider = prov_var.get().strip()
            self.cfg.stt = stt_var.get().strip()
            self.cfg.decider = dec_var.get().strip()
            self.cfg.live_provider = live_var.get().strip()
            self.cfg.stt_language = lang_var.get().strip()
            self.cfg.stt_base_url = url_var.get().strip()
            from .audio_win import parse_hotkey

            for var, attr, default in ((ptt_var, "hotkey", "ctrl+alt+space"), (box_var, "open_box_hotkey", "ctrl+shift+space")):
                chord = var.get().strip().lower()
                setattr(self.cfg, attr, chord if parse_hotkey(chord) else default)
            self.cfg.speak_replies = bool(speak_var.get())
            self.cfg.confirmations = bool(conf_var.get())
            app_settings.save(app_settings.collect(self.cfg))
            self._ptt_btn.configure(text=f"Hold Mic ({self._hotkey_label()})")
            dlg.destroy()
            self._dismiss_banner()
            self._append_log("Saved settings; restarting the brain...")
            self.client.reconnect(self.cfg, self.keys)
            self.overlay_win.model = self.client.overlay

        tk.Button(
            btns, text="Cancel", command=dlg.destroy, bg=SURFACE_2, fg=FG_DIM, relief="flat", bd=0,
            padx=14, pady=6, font=FONT_SM, cursor="hand2",
        ).pack(side="right", padx=(8, 0))
        tk.Button(
            btns, text="Save & Reconnect", command=save_and_apply, bg=ACCENT, fg=ON_ACCENT,
            activebackground=ACCENT_HOVER, activeforeground=ON_ACCENT, relief="flat", bd=0,
            padx=16, pady=6, font=FONT_BOLD, cursor="hand2",
        ).pack(side="right")

    # ---- appearance: light / dark / system and the accent colour -------------------------------
    def set_theme(self, mode: str | None = None, accent: str | None = None) -> None:
        """Switch theme or accent now: rebind the palette, recolour what is on screen, remember it."""
        if mode in theme.MODES:
            self.cfg.theme = mode
        if accent is not None:
            self.cfg.accent = theme.valid_accent(accent)
        old, new = dict(PAL), theme.build(self.cfg.theme, self.cfg.accent)
        _set_palette(new)
        mapping = theme.colour_map(old, new)
        theme.retint(self.root, mapping)
        self._style_ttk()
        for w in [self.root, *[c for c in self.root.winfo_children() if isinstance(c, tk.Toplevel)]]:
            try:
                _style_win11(w, str(w.cget("bg")))
            except Exception:
                pass
        app_settings.save(app_settings.collect(self.cfg))

    def _style_ttk(self) -> None:
        """ttk boxes (dropdowns, tabs) ignore bg=; give them the palette through a style."""
        try:
            st = ttk.Style(self.root)
            st.theme_use("clam")
            st.configure("TCombobox", fieldbackground=SURFACE_2, background=SURFACE_2, foreground=FG,
                         bordercolor=BORDER, lightcolor=SURFACE_2, darkcolor=SURFACE_2, arrowcolor=FG_DIM,
                         insertcolor=FG)
            st.map("TCombobox", fieldbackground=[("readonly", SURFACE_2)], foreground=[("readonly", FG)])
            st.configure("TNotebook", background=BG, bordercolor=BORDER)
            st.configure("TNotebook.Tab", background=SURFACE, foreground=FG_DIM, padding=(12, 5))
            st.map("TNotebook.Tab", background=[("selected", SURFACE_2)], foreground=[("selected", FG)])
            self.root.option_add("*TCombobox*Listbox.background", SURFACE_2)
            self.root.option_add("*TCombobox*Listbox.foreground", FG)
            self.root.option_add("*TCombobox*Listbox.selectBackground", ACCENT)
            self.root.option_add("*TCombobox*Listbox.selectForeground", ON_ACCENT)
        except tk.TclError:
            pass

    def _poll_theme(self) -> None:
        """Follow the Windows light/dark setting while the theme is "system"."""
        try:
            if self.cfg.theme == "system" and theme.build("system")["DARK"] != PAL.get("DARK"):
                self.set_theme()
            self.root.after(4000, self._poll_theme)
        except tk.TclError:
            pass  # the window is gone

    def _appearance_card(self, parent: tk.Misc) -> None:
        tk.Label(parent, text="Appearance", bg=BG, fg=FG, font=FONT_BOLD).pack(anchor="w", pady=(2, 6))
        card = tk.Frame(parent, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        card.pack(fill="x", pady=(0, 10))
        row = tk.Frame(card, bg=SURFACE)
        row.pack(fill="x")
        tk.Label(row, text="Theme", bg=SURFACE, fg=FG_DIM, font=FONT_SM, width=8, anchor="w").pack(side="left")
        mode_btns: dict[str, tk.Button] = {}
        sw_row = tk.Frame(card, bg=SURFACE)
        swatches: dict[str, tk.Label] = {}

        def paint() -> None:
            for k, b in mode_btns.items():
                on = k == self.cfg.theme
                b.configure(bg=ACCENT if on else SURFACE_2, fg=ON_ACCENT if on else FG_DIM)
            cur = theme.valid_accent(self.cfg.accent)
            for k, sw in swatches.items():
                sw.configure(highlightbackground=FG if k == cur else SURFACE, highlightthickness=2)

        def pick_mode(m: str) -> None:
            self.set_theme(mode=m)
            paint()

        for m, label in (("system", "System"), ("light", "Light"), ("dark", "Dark")):
            b = tk.Button(row, text=label, command=lambda m=m: pick_mode(m), relief="flat", bd=0, padx=14, pady=4,
                          font=FONT_SM, cursor="hand2")
            b.pack(side="left", padx=(0, 4))
            mode_btns[m] = b
        sw_row.pack(fill="x", pady=(10, 0))
        tk.Label(sw_row, text="Colour", bg=SURFACE, fg=FG_DIM, font=FONT_SM, width=8, anchor="w").pack(side="left")

        def pick_accent(a: str) -> None:
            self.set_theme(accent=a)
            paint()

        for name, hex_ in theme.ACCENTS.items():
            sw = tk.Label(sw_row, width=3, height=1, bg=hex_, cursor="hand2", highlightthickness=2)
            sw.pack(side="left", padx=(0, 8))
            sw.bind("<Button-1>", lambda _e, n=name: pick_accent(n))
            swatches[name] = sw

        def custom() -> None:
            from tkinter import colorchooser

            _rgb, hex_ = colorchooser.askcolor(color=PAL.get("ACCENT"), parent=card, title="Pick a colour")
            if hex_:
                pick_accent(hex_)

        tk.Button(sw_row, text="Custom...", command=custom, bg=SURFACE_2, fg=FG_DIM, relief="flat", bd=0,
                  padx=10, pady=3, font=FONT_XS, cursor="hand2").pack(side="left")
        paint()

    def _accept_privacy(self) -> None:
        self.cfg.privacy_ack = True
        self._privacy.pack_forget()
        app_settings.save(app_settings.collect(self.cfg))
        self._position_window()

    def _quick(self, prompt: str) -> None:
        self._active_task, self._active_state, self._last_reply = prompt[:60], "running", ""
        self._render_activity()
        self.client.send_text(prompt)

    def _save_answer_note(self, text: str) -> str | None:
        first = text.strip().splitlines()[0][:60] if text.strip() else "Answer"
        try:
            return str(self.notes.save_text_note(first, text))
        except Exception as exc:
            self._append_log(f"[notes] {exc}")
            return None

    def _toggle_note(self) -> None:
        """Start or finish a long voice note (no push-to-talk time limit)."""
        if self._recorder and self._recorder.recording:
            self._note_btn.configure(text="Saving...", state="disabled")
            self.mic.stop()
            rec = self._recorder

            def finish() -> None:
                path = rec.stop()
                self._post(lambda: self._note_saved(path))

            threading.Thread(target=finish, daemon=True).start()
            return
        if self._ptt_active:
            return
        try:
            transcribe = make_transcriber(self.cfg.stt, self.cfg.stt_language)
        except Exception as exc:
            self._show_banner(f"Voice notes need a speech key: {exc}", show_fix=True)
            return
        self._recorder = NoteRecorder(self.notes, transcribe, on_error=lambda m: self._post(lambda: self._append_log(m)))
        self._recorder.start("Voice note")
        if not self.mic.start():
            self._recorder = None
            self._show_banner("Microphone is not available.", show_fix=False)
            return
        self._note_btn.configure(text="\u25a0 Stop note", bg=ERR_STRONG)
        self._append_log("[note] recording; click Stop note to save")

    def _note_saved(self, path) -> None:
        self._note_btn.configure(text="\u25cf Capture note", bg=SURFACE_2, state="normal")
        self._append_log(f"[note] saved {path}" if path else "[note] nothing recorded")
        self._recorder = None

    def _hotkey_label(self) -> str:
        return "+".join(p.capitalize() for p in self.cfg.hotkey.split("+"))

    def _pump(self) -> None:
        if self._quit_flag:
            return
        while True:
            try:
                fn = self._ui_q.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as exc:
                self._append_log(f"[ui] {exc}")

        down = hotkey_down(self.cfg.hotkey)
        if down and not self._ptt_active and not (self._recorder and self._recorder.recording):
            self._start_talk(from_mouse=False)
        elif self._ptt_active and not self._ptt_mouse and not down:
            self._end_talk(from_mouse=False)

        box_down = hotkey_down(self.cfg.open_box_hotkey)
        if box_down and not self._open_was_down:
            self._toggle_visible()
        self._open_was_down = box_down

        esc_down = sys.platform == "win32" and bool(ctypes.windll.user32.GetAsyncKeyState(0x1B) & 0x8000)
        if esc_down and not self._esc_was_down and self.overlay_win.model.items and self.confirm_pill.win is None:
            self._clear_drawings()  # one Esc wipes the drawings; Esc x2 still stops the agent
        self._esc_was_down = esc_down

        if self._recorder and self._recorder.recording:
            for chunk in self.mic.drain():
                self._recorder.feed(chunk)

        if self._ptt_active:
            for chunk in self.mic.drain():
                self.client.send_audio_chunk(chunk)

        if self.overlay_win.model.prune_expired():
            self.overlay_win.redraw()

        self.root.after(40, self._pump)

    def _first_run(self) -> None:
        """No key anywhere: say so up front and open Settings instead of failing on the first task."""
        have = any(os.environ.get(n) for _env, _l in KEY_FIELDS for n in (_env,)) or bool(self.keys)
        if not have and not self.cfg.provider.startswith(("ollama", "lmstudio", "vllm")):
            self._show_banner("Welcome! Add one API key (or pick a local model) to get started.", show_fix=True)

    def run(self) -> int:
        self._tray.start()
        self.client.set_memory(self.memory.render_for_prompt())
        self.client.start()
        self.root.after(600, self._first_run)
        self.root.after(40, self._pump)
        try:
            self.root.mainloop()
        finally:
            self.quit()
        return 0

    def quit(self) -> None:
        if self._quit_flag:
            return
        self._quit_flag = True
        self.mic.stop()
        if self._recorder and self._recorder.recording:
            self._recorder.stop()  # keep what was said so far
        self.speaker.stop()
        self.confirm_pill.dismiss(notify=False)
        self.answer_card.dismiss()
        self._tray.stop()
        self.client.stop()
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass


def main(brain_url: str | None = None, auto_serve: bool = True, minimized: bool = False) -> int:
    """Launch the Windows Freefall desktop app."""
    cfg = WinAppConfig(
        brain_url=brain_url or WinAppConfig.brain_url,
        auto_serve=auto_serve,
    )
    return FreefallDesktopApp(cfg, minimized=minimized).run()
