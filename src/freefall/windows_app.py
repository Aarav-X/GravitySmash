"""Windows desktop entry point. The Tk event loop stays on the main thread."""

from __future__ import annotations

import asyncio
import ctypes
import os
import queue
import re
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from PIL import Image, ImageTk

from . import __version__, windows_i18n as i18n, windows_profiles
from ._win32 import ensure_dpi_aware
from .commands import describe_command
from .redact import redact
from .windows_session import (
    DEMO,
    DEMO_TASK,
    LOCAL,
    PROVIDERS,
    DesktopRun,
    connection,
    explain_error,
    prepare,
    recipient,
    runs_dir,
    session_key,
    suggested_url,
)

ICON = Path(__file__).with_name("freefall.ico")
FONT = "Microsoft YaHei UI"
INK, MUTED, LINE = "#182532", "#536579", "#d5dfe6"
PAPER, BG, BLUE, PALE = "#ffffff", "#f4f7fa", "#135ac4", "#eaf2ff"
DEMO_LABEL = "Offline demo"


class Window:
    def __init__(self, root: tk.Tk, *, language: str | None = None):
        self.root = root
        self.language = language or i18n.language()
        self.static_text = {}
        root.iconbitmap(default=str(ICON))
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.current: DesktopRun | None = None
        self.closing = False
        self.events: queue.Queue = queue.Queue()
        self.service = tk.StringVar(value=self.tr(DEMO_LABEL))
        self.address = tk.StringVar()
        self.model = tk.StringVar()
        self.key = tk.StringVar()
        self.live = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="Ready")
        self.draft = ""
        self.vendor = None
        self.switching = False
        self.lists = {}
        self.result = ""
        profile_error = False
        try:
            self.profiles = windows_profiles.load()
        except (ValueError, OSError):
            self.profiles = {}
            profile_error = True
        self.saved = set(self.profiles)
        if self.profiles:
            last = next(reversed(self.profiles))
            self.service.set(self.tr(next(name for name, vendor in PROVIDERS.items() if vendor == last)))

        scale = max(1.0, root.winfo_fpixels("1i") / 96)
        self.px = lambda n: round(n * scale)
        self.compact = root.winfo_screenheight() < self.px(820)
        width = min(self.px(752), root.winfo_screenwidth() - 40)
        height = min(self.px(724), root.winfo_screenheight() - 85)
        min_height = self.px(585 if self.compact else 670)
        root.minsize(min(self.px(680), width), min(min_height, height))
        root.geometry(
            f"{width}x{height}+{max(0, (root.winfo_screenwidth() - width) // 2)}+{max(0, (root.winfo_screenheight() - height) // 2 - 20)}"
        )
        root.option_add("*Font", f"{{{FONT}}} 10")
        root.option_add("*TCombobox*Listbox.font", f"{{{FONT}}} 10")
        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(2, weight=1)
        gutter = self.px(24)

        header = tk.Frame(root, bg=PAPER, padx=gutter, pady=self.px(8 if self.compact else 15))
        header.grid(row=0, sticky="ew")
        with Image.open(ICON) as icon:
            self.logo = ImageTk.PhotoImage(icon.resize((self.px(40), self.px(40)), Image.Resampling.LANCZOS))
        tk.Label(header, image=self.logo, bg=PAPER).pack(side="left")
        self.label(header, "Freefall", 17, bold=True).pack(side="left", padx=(self.px(9), self.px(12)))
        self.label(header, "Windows screen assistant", 10, MUTED).pack(side="left", pady=(self.px(5), 0))
        self.badge = tk.Label(
            header, textvariable=self.status, bg="#e4f5ef", fg="#13644c", padx=self.px(12), pady=self.px(5)
        )
        self.language_box = ttk.Combobox(
            header, values=list(i18n.LANGUAGES.values()), state="readonly", width=8, font=(FONT, 9)
        )
        self.language_box.set(i18n.LANGUAGES[self.language])
        self.language_box.pack(side="right", ipady=self.px(3))
        self.language_box.bind("<<ComboboxSelected>>", self.change_language)
        self.badge.pack(side="right", padx=self.px(12))

        form = self.card(1)
        form.grid_columnconfigure(0, weight=2, uniform="connection")
        form.grid_columnconfigure(1, weight=3, uniform="connection")
        gap = (0, self.px(14))
        field_pad = self.px(4 if self.compact else 6)
        self.label(form, "Protocol", bold=True).grid(row=0, column=0, sticky="w")
        self.address_label = self.label(form, "Base URL", bold=True)
        self.address_label.grid(row=0, column=1, sticky="w")
        self.combo = ttk.Combobox(
            form,
            state="readonly",
            textvariable=self.service,
            values=[DEMO_LABEL, *PROVIDERS],
            width=10,
            font=(FONT, 10),
        )
        self.combo.grid(row=1, column=0, sticky="ew", padx=gap, pady=field_pad, ipady=self.px(4))
        self.combo.bind("<<ComboboxSelected>>", self.select_service)
        self.address_entry = self.entry(form, self.address)
        self.address_entry.grid(row=1, column=1, sticky="ew", pady=field_pad, ipady=self.px(6))
        self.key_label = self.label(form, "API key", bold=True)
        self.key_label.grid(row=2, column=0, sticky="w", pady=(field_pad, 0))
        self.model_label = self.label(form, "Model ID (select or type)", bold=True)
        self.model_label.grid(row=2, column=1, sticky="w", pady=(field_pad, 0))
        self.key_entry = self.entry(form, self.key, show="●", exportselection=False)
        self.key_entry.grid(row=3, column=0, sticky="ew", padx=gap, pady=field_pad, ipady=self.px(6))
        self.model_entry = ttk.Combobox(
            form, textvariable=self.model, font=(FONT, 10), width=15, height=12, postcommand=self.filter_models
        )
        self.model_entry.grid(row=3, column=1, sticky="ew", pady=field_pad, ipady=self.px(4))
        tools = tk.Frame(form, bg=PAPER)
        tools.grid(row=4, columnspan=2, sticky="ew", pady=(field_pad, 0))
        self.model_button = self.button(tools, "Fetch models", lambda: self.check_connection(models=True))
        tools.grid_columnconfigure(2, weight=1)
        self.model_button.grid(row=0, column=0)
        self.test_button = self.button(tools, "Test connection", self.check_connection)
        self.test_button.grid(row=0, column=1, padx=self.px(8))
        cost = self.label(tools, "Text test may incur a fee", 9, MUTED)
        cost.grid(row=0, column=2, sticky="ew", padx=self.px(3))
        cost.bind("<Configure>", lambda e: cost.configure(wraplength=max(60, e.width - 4)))
        self.save_button = self.button(tools, "Save profile", self.save_profile)
        self.save_button.grid(row=0, column=4)
        self.forget_button = self.button(tools, "Forget", self.forget_profile)
        self.forget_button.grid(row=0, column=3, padx=self.px(6))
        for button in (self.model_button, self.test_button, self.save_button, self.forget_button):
            button.configure(padx=self.px(10))
        self.fields = (self.key_label, self.key_entry, self.model_label, self.model_entry, tools)

        self.label(form, "Task", bold=True).grid(row=5, columnspan=2, sticky="w", pady=(self.px(10), field_pad))
        self.task = tk.Text(
            form,
            height=2 if self.compact else 3,
            width=40,
            wrap="word",
            font=(FONT, 11),
            relief="flat",
            bg=BG,
            fg=INK,
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=BLUE,
            padx=self.px(10),
            pady=self.px(8),
            undo=True,
        )
        self.task.grid(row=6, columnspan=2, sticky="ew")
        self.note = self.label(form, "", 9, MUTED)
        self.note.grid(row=7, columnspan=2, sticky="ew", pady=(field_pad, self.px(9)))
        self.note.bind("<Configure>", lambda e: self.note.configure(wraplength=max(200, e.width - 4)))
        actions = tk.Frame(form, bg=PAPER)
        actions.grid(row=8, columnspan=2, sticky="ew")
        self.check = tk.Checkbutton(
            actions,
            text="Allow mouse and keyboard control",
            variable=self.live,
            command=self.update_mode,
            bg=PAPER,
            activebackground=PAPER,
            fg=INK,
            padx=self.px(4),
        )
        self.check.pack(side="left")
        self.static_text[self.check] = "Allow mouse and keyboard control"
        self.start_button = self.button(actions, "", self.start, primary=True)
        self.start_button.pack(side="right")
        self.stop_button = self.button(actions, "Stop", self.stop)
        self.stop_button.pack(side="right", padx=self.px(10))
        self.stop_button.configure(state="disabled")

        results = self.card(2)
        results.grid_columnconfigure(0, weight=1)
        results.grid_rowconfigure(1, weight=1)
        self.label(results, "Activity", bold=True).grid(row=0, column=0, sticky="w")
        folder = tk.Button(
            results,
            text="Open logs",
            command=self.open_logs,
            bg=PAPER,
            fg=BLUE,
            activebackground=PALE,
            font=(FONT, 9),
            bd=0,
            cursor="hand2",
        )
        folder.grid(row=0, column=0, columnspan=2, sticky="e")
        self.static_text[folder] = "Open logs"
        self.log = tk.Text(
            results,
            bg=PAPER,
            fg=MUTED,
            height=3,
            width=45,
            relief="flat",
            wrap="word",
            state="disabled",
            spacing3=self.px(4),
            font=(FONT, 10),
            padx=0,
            pady=self.px(6),
        )
        self.log.grid(row=1, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(results, orient="vertical", command=self.log.yview)
        scroll.grid(row=1, column=1, sticky="ns", pady=(self.px(6), 0))
        self.log.configure(yscrollcommand=scroll.set)
        self.log.tag_configure("good", foreground="#13644c")
        self.log.tag_configure("error", foreground="#b23729")

        footer = tk.Frame(root, bg=BG, padx=gutter, pady=self.px(10))
        footer.grid(row=3, sticky="ew")
        self.label(footer, "Press Esc twice to stop a task", 9, MUTED).pack(side="left")
        self.label(footer, f"Freefall  {__version__}", 9, MUTED).pack(side="right")
        self.address.trace_add("write", self.address_changed)
        self.model.trace_add("write", self.selection_changed)
        self.key.trace_add("write", self.key_changed)
        self.localize()
        self.select_service()
        if profile_error:
            self.write(
                "Cannot open saved profiles. Check your Windows account or enter the settings manually.", "error"
            )
        elif self.vendor:
            self.write("Loaded your saved profile. No connection or data transfer has been made.", "good")
        root.after(40, self.poll)

    def card(self, row):
        frame = tk.Frame(
            self.root,
            bg=PAPER,
            padx=self.px(18),
            pady=self.px(9 if self.compact else 14),
            highlightthickness=1,
            highlightbackground=LINE,
        )
        frame.grid(row=row, sticky="nsew", padx=self.px(24), pady=(self.px(9 if self.compact else 14), 0))
        return frame

    def tr(self, message, **fields):
        return i18n.translate(self.language, message, **fields)

    def localize(self):
        self.root.title("Freefall  ·  " + self.tr("Windows screen assistant"))
        for widget, text in self.static_text.items():
            widget.configure(text=self.tr(text))
        self.services = {self.tr(name): vendor for name, vendor in PROVIDERS.items()}
        self.combo.configure(values=[self.tr(DEMO_LABEL), *self.services])

    def change_language(self, _event=None):
        if self.current:
            return
        self.language = next(code for code, name in i18n.LANGUAGES.items() if name == self.language_box.get())
        self.localize()
        self.service.set(
            next((name for name, vendor in self.services.items() if vendor == self.vendor), self.tr(DEMO_LABEL))
        )
        self.select_service()
        try:
            i18n.save_language(self.language)
        except OSError:
            self.write("Could not save the language preference.", "error")

    def label(self, parent, text, size=10, color=INK, bold=False):
        widget = tk.Label(
            parent,
            text=text,
            font=(FONT, size, "bold" if bold else "normal"),
            bg=parent["bg"],
            fg=color,
            anchor="w",
            justify="left",
            bd=0,
            padx=0,
            pady=0,
        )
        self.static_text[widget] = text
        return widget

    @staticmethod
    def entry(parent, variable, **kwargs):
        return tk.Entry(
            parent,
            textvariable=variable,
            font=(FONT, 10),
            width=20,
            relief="flat",
            fg=INK,
            bg=PAPER,
            highlightthickness=1,
            highlightbackground=LINE,
            highlightcolor=BLUE,
            disabledbackground=BG,
            disabledforeground=MUTED,
            **kwargs,
        )

    def button(self, parent, text, command, primary=False):
        widget = tk.Button(
            parent,
            text=text,
            command=command,
            bd=0,
            font=(FONT, 10, "bold"),
            cursor="hand2",
            bg=BLUE if primary else BG,
            fg=PAPER if primary else INK,
            padx=self.px(14),
            pady=self.px(7),
            activebackground="#104797" if primary else LINE,
            activeforeground=PAPER if primary else INK,
            disabledforeground="#95a5b9",
        )
        self.static_text[widget] = text
        return widget

    def set_status(self, text, kind="good"):
        colors = {"good": ("#e4f5ef", "#13644c"), "busy": (PALE, BLUE), "error": ("#fff0eb", "#b23729")}
        bg, fg = colors[kind]
        self.status.set(self.tr(text))
        self.badge.configure(bg=bg, fg=fg)

    def select_service(self, _event=None):
        if self.current:
            return
        if self.vendor:
            self.profiles[self.vendor] = (self.address.get(), self.model.get(), self.key.get())
            self.draft = self.task.get("1.0", "end-1c")
        self.switching = True
        self.vendor = vendor = self.services.get(self.service.get())
        self.live.set(False)
        self.task.configure(state="normal")
        self.task.delete("1.0", "end")
        self.task.insert("1.0", self.draft if vendor else self.tr(DEMO_TASK))
        self.task.edit_reset()
        self.set_status("Ready")
        for widget in self.fields:
            widget.grid() if vendor else widget.grid_remove()
        self.address_label.configure(text=self.tr("Base URL" if vendor else "Mode"))
        if vendor:
            self.write("Enter your URL and key, then fetch models or type a vision model ID.", clear=True)
            self.write(
                "Testing never captures your screen. Save profile encrypts your settings with your Windows account."
            )
            if vendor in self.profiles:
                address, model, key = self.profiles[vendor]
            else:
                try:
                    address = suggested_url(vendor)
                except (ValueError, OSError) as exc:
                    address = ""
                    self.write(explain_error(exc, "", self.tr), "error")
                model = key = ""
            self.key_label.configure(text=self.tr("API key (optional)" if vendor in LOCAL else "API key"))
        else:
            address, model, key = self.tr("Local simulation · No setup required"), "", ""
            self.write("Run the demo to check screen capture and task planning.", clear=True)
            self.write("To use your own model, select a protocol such as OpenAI, Claude or Gemini.")
        self.address.set(address)
        self.model.set(model)
        self.key.set(key)
        self.model_entry.configure(values=self.lists.get(vendor, ()))
        self.switching = False
        self.set_busy(False)
        self.update_mode()

    def selection_changed(self, *_):
        if not self.switching and not self.current:
            self.set_status("Ready")
            self.live.set(False)
            self.update_mode()

    def key_changed(self, *_):
        if not self.switching:
            self.lists.pop(self.vendor, None)
            self.model_entry.configure(values=())
            self.selection_changed()

    def address_changed(self, *_):
        if not self.switching:
            # Never carry an old credential into a freshly edited destination.
            had_key = bool(self.key.get())
            self.key.set("")
            self.model.set("")
            if had_key:
                self.write("The endpoint changed. Enter a key for the new URL.")

    def save_profile(self):
        if self.current or not self.vendor:
            return
        key = self.key.get().strip()
        try:
            cfg = connection(self.spec(), self.address.get(), has_key=bool(key))
            with session_key(cfg, key):
                windows_profiles.update(self.vendor, (cfg.base_url(self.vendor), self.model.get().strip(), key))
        except (ValueError, OSError) as exc:
            self.write(self.tr("Could not save the profile. {error}", error=explain_error(exc, key, self.tr)), "error")
            return
        self.saved.add(self.vendor)
        self.set_busy(False)
        self.write("Profile encrypted for your Windows account. It will load on startup with live control off.", "good")

    def forget_profile(self):
        if self.current or self.vendor not in self.saved:
            return
        try:
            windows_profiles.update(self.vendor, None)
        except (ValueError, OSError):
            self.write("Could not remove the profile. Check file permissions.", "error")
            return
        self.saved.discard(self.vendor)
        self.profiles.pop(self.vendor, None)
        self.key.set("")
        self.set_busy(False)
        self.write("Removed this protocol’s saved profile and cleared the key.", "good")

    def update_mode(self):
        if not self.vendor:
            note = "Captures the screen locally and simulates actions. No network, key or actual input is needed."
            title = "Run demo"
        else:
            note = (
                "Live mode sends your task and screenshots to the model and allows mouse and keyboard control."
                if self.live.get()
                else "Preview sends your task and screenshots to the model without controlling your computer."
            )
            title = "Run live" if self.live.get() else "Preview task"
        self.note.configure(text=self.tr(note))
        self.start_button.configure(text=self.tr(title), bg="#ae382c" if self.live.get() else BLUE)

    def set_busy(self, busy):
        editing = not busy and self.vendor is not None
        self.combo.configure(state="disabled" if busy else "readonly")
        self.language_box.configure(state="disabled" if busy else "readonly")
        for widget in (
            self.model_entry,
            self.address_entry,
            self.task,
            self.key_entry,
            self.check,
            self.model_button,
            self.test_button,
            self.save_button,
            self.forget_button,
        ):
            widget.configure(state="normal" if editing else "disabled")
        if self.vendor in self.saved:
            self.forget_button.grid()
        else:
            self.forget_button.grid_remove()
        self.stop_button.configure(state="normal" if busy else "disabled")
        self.start_button.configure(state="disabled" if busy else "normal")

    def spec(self):
        return f"{self.vendor}:{self.model.get().strip()}" if self.vendor else DEMO

    def filter_models(self):
        """Type part of a name to narrow a large catalog. An exact selection shows all options."""
        names = self.lists.get(self.vendor, ())
        query = self.model.get().strip().casefold()
        if query and self.model.get() not in names:
            names = [name for name in names if query in name.casefold()] or names
        self.model_entry.configure(values=names)

    def check_connection(self, models=False):
        if self.current or self.closing or not self.vendor:
            return
        # A test before choosing a model only checks the list endpoint. Never
        # silently spend tokens on whichever model happened to be listed first.
        listing = models or not self.model.get().strip()
        key = self.key.get().strip()
        try:
            cfg = connection(self.spec(), self.address.get(), has_key=bool(key), listing=listing)
        except (ValueError, OSError) as exc:
            self.set_status("Check settings", "error")
            self.write(explain_error(exc, key, self.tr), "error", clear=True)
            return
        self.current = DesktopRun()
        self.set_busy(True)
        self.set_status("Fetching models" if listing else "Testing", "busy")
        action = "Requesting the model list" if listing else "Sending a text-only test"
        self.write(f"{self.tr(action)}  ·  {recipient(cfg)}", clear=True)
        threading.Thread(
            target=self.check_worker, args=(self.current, cfg, key, listing), name="freefall-check"
        ).start()

    def check_worker(self, run, cfg, key, listing):
        try:
            result = asyncio.run(run.check(cfg, key, models=listing))
        except Exception as exc:
            result = explain_error(exc, key, self.tr)
        self.events.put(("checked", (listing, result)))

    def finish_check(self, listing, result):
        stopped = self.current.stop.stopped
        self.current = None
        self.set_busy(False)
        if stopped or result is None:
            self.set_status("Stopped")
            self.write("Request stopped.")
        elif isinstance(result, str):
            self.set_status("Fetch failed" if listing else "Test failed", "error")
            self.write(result, "error")
            if listing:
                self.write("Some compatible services have no list endpoint. Type a model ID and try Test connection.")
        elif listing:
            self.lists[self.vendor] = result
            self.model_entry.configure(values=result)
            if self.model.get() not in result:
                self.model.set(result[0])
            self.set_status(self.tr("Models found · {count}", count=len(result)))
            self.write("Model list received. Select a vision model and test the connection.", "good")
        else:
            self.set_status("Connected")
            self.write(
                self.tr("{model} returned text in {ms} ms. No screenshot was sent.", model=self.model.get(), ms=result),
                "good",
            )
            self.write("Enter a task and select Preview task. Screen tasks also require image input.")
            self.task.focus_set()

    def write(self, text, style="", clear=False):
        self.log.configure(state="normal")
        if clear:
            self.log.delete("1.0", "end")
        self.log.insert("end", self.tr(text) + "\n", style)
        self.log.see("end")
        self.log.configure(state="disabled")

    def open_logs(self):
        try:
            runs_dir().mkdir(parents=True, exist_ok=True)
            os.startfile(runs_dir())
        except OSError as exc:
            self.write(self.tr("Cannot open the log folder. {error}", error=exc), "error")

    def start(self):
        if self.current or self.closing:
            return
        vendor = self.vendor
        provider = self.spec()
        text = self.task.get("1.0", "end-1c")
        key = self.key.get().strip()
        live = self.live.get()
        try:
            args, cfg = prepare(provider, text, live=live, has_key=bool(key), address=self.address.get())
            if vendor:
                # The planner localizes its replies while command verbs remain machine-readable.
                cfg.stt_language = self.language
                with session_key(cfg, key):
                    if key and (key in provider or key in text or key in self.address.get()):
                        raise ValueError("Enter the API key only in the key field.")
                action = (
                    "The model can control your mouse and keyboard. Press Esc twice to stop."
                    if live
                    else "Preview only. No mouse or keyboard input will be sent."
                )
                if not messagebox.askyesno(
                    self.tr("Allow live control?" if live else "Share screenshots?"),
                    self.tr(
                        "Your task and full screenshots of the current display will go to\n{host}\nusing {model}.\n\n{action}\nHide sensitive content before continuing. Proceed?",
                        host=recipient(cfg),
                        model=provider,
                        action=self.tr(action),
                    ),
                    parent=self.root,
                    default="no",
                    icon="warning" if live else "question",
                ):
                    return
        except (OSError, ValueError) as exc:
            self.set_status("Check settings", "error")
            self.write(explain_error(exc, key, self.tr), "error", clear=True)
            return
        self.current = DesktopRun()
        self.result = ""
        self.set_busy(True)
        self.set_status("Running" if live else "Previewing", "busy")
        self.write("Starting local engine…", clear=True)
        if vendor:
            self.root.iconify()
        threading.Thread(target=self.worker, args=(self.current, args, cfg, key), name="freefall-desktop").start()

    def worker(self, run, args, cfg, key):
        # Tk is never called from this thread, including when waiting for an approval.
        async def confirm(cmd, verdict):
            answer = asyncio.get_running_loop().create_future()
            self.events.put(("confirm", (answer, describe_command(cmd), verdict.reason)))
            try:
                async with asyncio.timeout(60):
                    return await answer and not run.stop.stopped
            except TimeoutError:
                return False

        def output(line):
            self.events.put(("line", redact(line.replace(key, "[redacted]") if key else line)))

        code = 1
        try:
            code = asyncio.run(run.run(args, cfg, key, output, confirm))
        except (Exception, SystemExit) as exc:
            self.events.put(("error", explain_error(exc, key, self.tr)))
        finally:
            self.events.put(("end", (code, run.stop.reason)))

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get_nowait()
            if kind == "checked":
                if self.closing:
                    self.root.destroy()
                    return
                self.finish_check(*value)
            elif kind == "confirm":
                future, command, reason = value
                if future.done() or self.closing or not self.current or self.current.stop.stopped:
                    continue
                run = self.current
                run.prompt_open.set()
                try:
                    approved = messagebox.askyesno(
                        self.tr("Allow this action?"),
                        f"{command}\n\n{reason}",
                        parent=self.root,
                        default="no",
                        icon="warning",
                    )
                finally:
                    run.prompt_open.clear()
                loop = future.get_loop()
                if not future.done():
                    try:
                        loop.call_soon_threadsafe(self.answer, future, approved)
                    except RuntimeError:
                        pass  # Cancelled or timed out while the modal dialog was open.
            elif kind == "end":
                code, reason = value
                self.current = None
                if self.closing:
                    self.root.destroy()
                    return
                self.root.deiconify()
                self.set_busy(False)
                self.live.set(False)
                self.update_mode()
                if reason:
                    self.set_status("Stopped")
                    self.write(self.tr("Task stopped. {reason}", reason=self.tr(reason)))
                elif code:
                    self.set_status("Run failed", "error")
                    self.write("Task incomplete. See the details above.", "error")
                elif self.result == "asked":
                    self.set_status("Needs input", "busy")
                elif self.result == "max_turns":
                    self.set_status("Turn limit reached", "busy")
                elif self.result == "unverified":
                    self.set_status("Unverified", "busy")
                else:
                    self.set_status("Completed" if self.result == "done" else "Finished")
                    self.write(
                        "Run finished." if self.vendor else "Demo complete. No input was sent to your computer.",
                        "good",
                    )
            elif kind == "error":
                self.write(value, "error")
            elif kind == "line":
                self.show_line(value)
        self.root.after(40, self.poll)

    def show_line(self, line):
        """Keep model replies and failures intact. Hide CLI timing noise in the activity pane."""
        if line.startswith("result: "):
            self.result = line.split()[1]
            if self.vendor or self.result != "done":
                detail = line.removeprefix("result: ")
                self.write(self.tr("Result · {text}", text=detail))
        elif match := re.match(r"capture: .+ display (\S+) (\d+x\d+)", line):
            self.write(self.tr("Capturing display {display} · {size}", display=match[1], size=match[2]))
        elif match := re.match(r"cmd (\S+)  (.+)", line):
            verb, _, args = match[2].partition(" ")
            if not self.vendor:
                if verb == "move":
                    self.write(self.tr("Simulated moving to {point}", point=args))
                elif verb == "click":
                    self.write(self.tr("Simulated clicking at {point}", point=args))
                elif verb == "type":
                    self.write(self.tr("Simulated typing {text}", text=args))
            elif verb not in ("say", "done"):
                label = "Step {step} · {command}" if self.live.get() else "Preview step {step} · {command}"
                self.write(self.tr(label, step=match[1], command=match[2]))
        elif line.startswith("say: ") and self.vendor:
            self.write(self.tr("Model reply · {text}", text=line.removeprefix("say: ")))
        elif line.startswith(
            (
                "warning:",
                "capture unavailable:",
                "refusing ",
                "  why:",
                "error:",
                "KILL SWITCH:",
                "provider error:",
                "  DENIED ",
                "  REFUSED ",
                "  SKIPPED ",
                "rejected:",
            )
        ):
            self.write(line.strip(), "error")

    @staticmethod
    def answer(future, approved):
        if not future.done():
            future.set_result(approved)

    def stop(self):
        if self.current:
            self.current.stop.trigger("Stopped by user")
            self.stop_button.configure(state="disabled")
            self.set_status("Stopping", "busy")

    def close(self):
        self.closing = True
        if self.current:
            self.stop()
        else:
            self.root.destroy()


def main():
    if sys.platform != "win32":
        raise SystemExit("The Windows desktop app requires Windows.")
    try:
        ensure_dpi_aware()
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Freefall.Desktop")
        root = tk.Tk()
        Window(root)
        root.mainloop()
    except Exception as exc:
        # pythonw.exe has no stderr. Always explain a startup failure to the user.
        title = i18n.translate(i18n.language(), "Freefall could not start.")
        ctypes.windll.user32.MessageBoxW(None, f"{title}\n{redact(str(exc))}", "Freefall", 0x10)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
