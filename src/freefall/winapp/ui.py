"""Modern dark Windows Desktop App UI (tray, composer, confirmations, overlay, voice, settings)."""

from __future__ import annotations

import ctypes
import queue
import sys
import tkinter as tk
from collections import deque
from tkinter import messagebox
from typing import Any, Callable

from .._win32 import ensure_dpi_aware
from .audio_win import MicRecorder, SpeechSpeaker, hotkey_down
from .overlay import DrawOverlayWindow
from .secrets import KeyStore
from .session_client import AppCallbacks, BrainSessionClient, WinAppConfig
from .tray import TrayIcon

# Palette — Obsidian & Cobalt dark Fluent style
BG = "#0E1117"
SURFACE = "#161B22"
SURFACE_2 = "#1F2631"
BORDER = "#2A3240"
FG = "#F3F4F6"
FG_DIM = "#9BA3B4"
FG_MUTED = "#6B7280"
ACCENT = "#3B82F6"
ACCENT_HOVER = "#2563EB"
GREEN = "#22C55E"
AMBER = "#F59E0B"
RED = "#EF4444"
PURPLE = "#A855F7"

FONT_UI = ("Segoe UI", 10)
FONT_SM = ("Segoe UI", 9)
FONT_XS = ("Segoe UI", 8)
FONT_BOLD = ("Segoe UI", 10, "bold")
FONT_TITLE = ("Segoe UI", 12, "bold")
FONT_MONO = ("Consolas", 9)

MODE_META: list[tuple[str, str, str]] = [
    ("dry-run", "Dry-run", "Previews planned actions safely without touching mouse or keyboard."),
    ("background", "Background", "Acts silently while you keep working."),
    ("guide", "Guide", "Draws boxes, arrows, and Answer Cards on screen without clicking."),
    ("drive", "Drive", "Controls mouse and keyboard with safety confirmations enabled."),
]

KEY_FIELDS: list[tuple[str, str]] = [
    ("OPENAI_API_KEY", "OpenAI API Key (Voice STT & GPT models)"),
    ("OPENROUTER_API_KEY", "OpenRouter API Key (Gemini / Claude / GPT routing)"),
    ("ANTHROPIC_API_KEY", "Anthropic API Key"),
    ("GEMINI_API_KEY", "Google Gemini API Key (Planner & Live)"),
    ("DEEPGRAM_API_KEY", "Deepgram API Key (Streaming STT)"),
]


def _style_win11(win: tk.Misc, bg_hex: str = BG) -> None:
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

        r, g, b = int(bg_hex[1:3], 16), int(bg_hex[3:5], 16), int(bg_hex[5:7], 16)
        colorref = (b << 16) | (g << 8) | r
        set_attr(20, 1)  # DWMWA_USE_IMMERSIVE_DARK_MODE
        set_attr(33, 2)  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
        set_attr(35, colorref)  # DWMWA_CAPTION_COLOR
        set_attr(34, 0x0040322A)  # DWMWA_BORDER_COLOR
    except Exception:
        pass


def _bind_hover(widget: tk.Widget, normal_bg: str, hover_bg: str) -> None:
    widget.bind("<Enter>", lambda _e: widget.configure(bg=hover_bg), add="+")
    widget.bind("<Leave>", lambda _e: widget.configure(bg=normal_bg), add="+")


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
        tk.Label(top, text="CONFIRM ACTION", bg="#3B290B", fg=AMBER, font=FONT_XS, padx=7, pady=2).pack(side="left")
        cd_lbl = tk.Label(top, text="", bg=SURFACE, fg=FG_DIM, font=FONT_SM)
        cd_lbl.pack(side="right")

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
            activebackground="#2D3748",
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=FONT_SM,
            cursor="hand2",
        )
        deny_btn.pack(side="right", padx=(8, 0))
        _bind_hover(deny_btn, SURFACE_2, "#2D3748")

        allow_btn = tk.Button(
            btns,
            text="Allow",
            command=lambda: self._respond(True),
            bg="#16A34A",
            fg="#FFFFFF",
            activebackground="#15803D",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=18,
            pady=6,
            font=FONT_BOLD,
            cursor="hand2",
        )
        allow_btn.pack(side="right")
        _bind_hover(allow_btn, "#16A34A", "#15803D")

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

        remaining = max(1, int(round(countdown_s)))

        def tick() -> None:
            nonlocal remaining
            if self.win is None:
                return
            cd_lbl.configure(text=f"Auto-denies in {remaining}s")
            if remaining <= 0:
                self._respond(False)
                return
            remaining -= 1
            self._timer_id = self.root.after(1000, tick)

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

    def __init__(self, root: tk.Tk):
        self.root = root
        self.win: tk.Toplevel | None = None
        self._text = ""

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
            hdr, text="FREEFALL ANSWER", bg="#16294A", fg="#93C5FD", font=FONT_XS, padx=7, pady=2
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
        body.insert("1.0", cleaned)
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
        self.minimized = minimized
        self.keystore = KeyStore()
        try:
            self.keys = self.keystore.load()
        except Exception:
            self.keys = {}

        try:
            ensure_dpi_aware()
        except RuntimeError:
            pass

        self.root = tk.Tk()
        self.root.title("Freefall")
        self.root.configure(bg=BG)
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
        self.overlay_win = DrawOverlayWindow(self.root, self._make_overlay_model())
        self.confirm_pill = ConfirmationPill(self.root)
        self.answer_card = AnswerCardWindow(self.root)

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
        self._banner = tk.Frame(outer, bg="#2A1D12", highlightbackground=AMBER, highlightthickness=1, padx=10, pady=8)
        self._banner_lbl = tk.Label(
            self._banner, text="", bg="#2A1D12", fg="#FDE68A", font=FONT_SM, wraplength=275, justify="left", anchor="w"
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
            bg="#2A1D12",
            fg="#FDE68A",
            activebackground="#3B290B",
            activeforeground=FG,
            relief="flat",
            bd=0,
            padx=4,
            pady=2,
            font=FONT_XS,
            cursor="hand2",
        ).pack(side="right")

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
            text="Hold Mic (Ctrl+Alt+Space)",
            bg=SURFACE_2,
            fg=FG,
            activebackground="#7F1D1D",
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
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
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
            activebackground="#450A0A",
            activeforeground="#FCA5A5",
            relief="flat",
            bd=0,
            padx=9,
            pady=5,
            font=FONT_XS,
            cursor="hand2",
        )
        stop_btn.pack(side="right", padx=(0, 6))
        _bind_hover(stop_btn, SURFACE_2, "#3F1D24")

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

        self._log_drawer = tk.Frame(outer, bg="#0A0D12", highlightbackground=BORDER, highlightthickness=1)
        self._log_box = tk.Text(
            self._log_drawer,
            bg="#0A0D12",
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
        self._ptt_btn.configure(text="Hold Mic (Ctrl+Alt+Space)", bg=SURFACE_2, fg=FG)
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
            self._live_btn.configure(text="● Live On", bg="#581C87", fg="#F3E8FF")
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
        self._render_activity()

    def _on_error(self, code: str, message: str) -> None:
        self._append_log(f"[error:{code}] {message}")
        low = message.lower()
        if code == "audio" or "api key" in low or "missing" in low:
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
            "running": ("#1E3A5F", "#93C5FD", "Running"),
            "done": ("#143322", "#86EFAC", "Done"),
            "stopped": ("#3A2410", "#FCD34D", "Stopped"),
            "cancelled": ("#3A2410", "#FCD34D", "Cancelled"),
            "error": ("#451A1A", "#FCA5A5", "Error"),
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

        body = tk.Frame(dlg, bg=BG, padx=18, pady=16)
        body.pack(fill="both", expand=True)

        tk.Label(body, text="API Keys (Windows DPAPI Encrypted)", bg=BG, fg=FG, font=FONT_BOLD).pack(anchor="w")
        tk.Label(
            body,
            text="Stored encrypted for your Windows user only — never saved in plaintext.",
            bg=BG,
            fg=FG_MUTED,
            font=FONT_XS,
        ).pack(anchor="w", pady=(2, 10))

        key_vars: dict[str, tk.StringVar] = {}
        keys_card = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        keys_card.pack(fill="x", pady=(0, 12))
        for env_name, label in KEY_FIELDS:
            row = tk.Frame(keys_card, bg=SURFACE)
            row.pack(fill="x", pady=4)
            top_r = tk.Frame(row, bg=SURFACE)
            top_r.pack(fill="x")
            tk.Label(top_r, text=label, bg=SURFACE, fg=FG_DIM, font=FONT_XS).pack(side="left")
            if self.keys.get(env_name):
                tk.Label(top_r, text="Saved", bg="#143322", fg="#86EFAC", font=FONT_XS, padx=6).pack(side="right")
            var = tk.StringVar(value=self.keys.get(env_name, ""))
            key_vars[env_name] = var
            ent = tk.Entry(
                row,
                textvariable=var,
                show="•",
                bg=SURFACE_2,
                fg=FG,
                insertbackground=FG,
                relief="flat",
                bd=6,
                width=48,
                font=FONT_MONO,
            )
            ent.pack(fill="x", pady=(3, 0))

        tk.Label(body, text="Model & Behavior", bg=BG, fg=FG, font=FONT_BOLD).pack(anchor="w", pady=(2, 8))
        opts_card = tk.Frame(body, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1, padx=12, pady=10)
        opts_card.pack(fill="x", pady=(0, 14))

        prov_var = tk.StringVar(value=self.cfg.provider)
        stt_var = tk.StringVar(value=self.cfg.stt)
        dec_var = tk.StringVar(value=self.cfg.decider)
        speak_var = tk.BooleanVar(value=self.cfg.speak_replies)
        conf_var = tk.BooleanVar(value=self.cfg.confirmations)

        for lbl, var, hint in (
            ("Provider override", prov_var, "e.g. openrouter:google/gemini-3.1-flash-lite"),
            ("Voice STT backend", stt_var, "e.g. openai, deepgram, or local"),
            ("Decider", dec_var, "e.g. local or off"),
        ):
            r = tk.Frame(opts_card, bg=SURFACE)
            r.pack(fill="x", pady=4)
            tk.Label(r, text=f"{lbl} ({hint})", bg=SURFACE, fg=FG_DIM, font=FONT_XS).pack(anchor="w")
            tk.Entry(
                r,
                textvariable=var,
                bg=SURFACE_2,
                fg=FG,
                insertbackground=FG,
                relief="flat",
                bd=5,
                width=48,
                font=FONT_SM,
            ).pack(fill="x", pady=(2, 0))

        chk_row = tk.Frame(opts_card, bg=SURFACE)
        chk_row.pack(fill="x", pady=(6, 0))
        tk.Checkbutton(
            chk_row,
            text="Speak replies aloud",
            variable=speak_var,
            bg=SURFACE,
            fg=FG,
            selectcolor=SURFACE_2,
            activebackground=SURFACE,
            activeforeground=FG,
            font=FONT_SM,
        ).pack(side="left", padx=(0, 14))
        tk.Checkbutton(
            chk_row,
            text="Confirm risky actions",
            variable=conf_var,
            bg=SURFACE,
            fg=FG,
            selectcolor=SURFACE_2,
            activebackground=SURFACE,
            activeforeground=FG,
            font=FONT_SM,
        ).pack(side="left")

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x")

        def save_and_apply() -> None:
            new_keys = {k: v.get().strip() for k, v in key_vars.items() if v.get().strip()}
            self.keystore.save(new_keys)
            self.keys = new_keys
            self.cfg.provider = prov_var.get().strip()
            self.cfg.stt = stt_var.get().strip()
            self.cfg.decider = dec_var.get().strip()
            self.cfg.speak_replies = bool(speak_var.get())
            self.cfg.confirmations = bool(conf_var.get())
            dlg.destroy()
            self._dismiss_banner()
            self._append_log("Saved encrypted settings; reconnecting...")
            self.client.reconnect(self.cfg, self.keys)
            self.overlay_win.model = self.client.overlay

        tk.Button(
            btns,
            text="Cancel",
            command=dlg.destroy,
            bg=SURFACE_2,
            fg=FG_DIM,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=FONT_SM,
            cursor="hand2",
        ).pack(side="right", padx=(8, 0))
        tk.Button(
            btns,
            text="Save & Reconnect",
            command=save_and_apply,
            bg=ACCENT,
            fg="#FFFFFF",
            activebackground=ACCENT_HOVER,
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            padx=16,
            pady=6,
            font=FONT_BOLD,
            cursor="hand2",
        ).pack(side="right")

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

        if hotkey_down() and not self._ptt_active:
            self._start_talk(from_mouse=False)
        elif self._ptt_active and not self._ptt_mouse and not hotkey_down():
            self._end_talk(from_mouse=False)

        if self._ptt_active:
            for chunk in self.mic.drain():
                self.client.send_audio_chunk(chunk)

        if self.overlay_win.model.prune_expired():
            self.overlay_win.redraw()

        self.root.after(40, self._pump)

    def run(self) -> int:
        self._tray.start()
        self.client.start()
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
