"""Settings, History and onboarding (SettingsView, HistoryView, OnboardingView)."""

import subprocess
import threading
import time
from pathlib import Path

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

import theme as T  # noqa: E402
from buddy import draw_drop  # noqa: E402
from session import APP_ID, BRAIN, ICON, PROVIDERS, ROOT, STAYS, STT, Hotkeys, has_cli, save_key, saved_key, write_json  # noqa: E402

LANGUAGES = [("pt-BR", "Portuguese (Brazil)"), ("en-US", "English"), ("es-ES", "Spanish"), ("", "Detect")]
AUTOSTART = Path(GLib.get_user_config_dir()) / f"autostart/{APP_ID}.desktop"


def open_apps():
    """Apps with an open window, by class name, which is how the client looks for them."""
    from Xlib import X, display, error

    d = display.Display()
    names = set()
    try:
        ids = d.screen().root.get_full_property(d.intern_atom("_NET_CLIENT_LIST"), X.AnyPropertyType)
        for i in ids.value if ids else []:
            try:
                name = d.create_resource_object("window", i).get_wm_class()
            except error.XError:
                continue  # it just closed
            if name and not name[0].startswith("ai.freefall."):
                names.add(name[1])
    finally:
        d.close()
    return sorted(names, key=str.lower)


def fill_apps(owner, box, current):
    owner.filling = True
    box.remove_all()
    names = open_apps()
    box.append("", "Pick an open app")
    for n in names if not current or current in names else [*names, current]:
        box.append(n, n)
    box.set_active_id(current)
    owner.filling = False


def combo(options, current, changed):
    box = Gtk.ComboBoxText(valign=Gtk.Align.CENTER)
    for value, name in options:
        box.append(value, name)
    box.set_active_id(current)
    box.connect("changed", lambda b: changed(b.get_active_id() or ""))
    return box


def switch(on, changed):
    s = Gtk.Switch(active=on, valign=Gtk.Align.CENTER)
    s.connect("notify::active", lambda s, _p: changed(s.get_active()))
    return s


def field(value, changed, hint="", secret=False, width=26):
    """A field that saves on Enter or when it loses focus, if it changed."""
    e = Gtk.Entry(text=value, placeholder_text=hint, width_chars=width, visibility=not secret, valign=Gtk.Align.CENTER)
    e.get_style_context().add_class("field")
    if not secret:
        e.get_style_context().add_class("mono")
    last = [value]

    def done(*_):
        if e.get_text().strip() != last[0]:
            last[0] = e.get_text().strip()
            changed(last[0])
        return False

    e.connect("activate", done)
    if not secret:
        e.connect("focus-out-event", done)
    return e


def status_line(ok, yes, no):
    return T.hbox(T.dot("landed" if ok else "cutaway", 7), T.text(yes if ok else no, "callout ink2"), gap=6)


def speech_model(action, done):
    """Run `freefall speech-model` off the window's thread; `done(installed, output)`."""

    def work():
        r = subprocess.run([BRAIN, "speech-model", action, STT], capture_output=True, text=True)
        out = (r.stdout + r.stderr).strip()
        GLib.idle_add(done, r.returncode == 0 and "missing" not in r.stdout, out[-200:])

    threading.Thread(target=work, daemon=True).start()


class Plain(Gtk.Window):
    def __init__(self, title, w, h, css="plain"):
        super().__init__(title=title, default_width=w, default_height=h, resizable=False)
        self.set_icon_from_file(str(ICON))
        self.set_size_request(w, h)
        self.get_style_context().add_class(css)
        self.set_position(Gtk.WindowPosition.CENTER)
        bar = Gtk.HeaderBar(title=title, show_close_button=True)
        self.set_titlebar(bar)
        self.connect("key-press-event", lambda _w, e: e.keyval == Gdk.KEY_Escape and (self.destroy() or True))

    def settle(self):
        pass


# ---------------------------------------------------------------- settings


class Settings(Plain):
    PANES = {
        "general": ("General", "emblem-system-symbolic", "#8E8E93"),
        "voice": ("Voice", "audio-input-microphone-symbolic", "canopy"),
        "models": ("Models", "computer-symbolic", "sky"),
        "safety": ("Safety", "security-high-symbolic", "hold"),
        "shortcuts": ("Shortcuts", "input-keyboard-symbolic", "#8E8E93"),
        "privacy": ("Privacy", "changes-prevent-symbolic", "landed"),
        "about": ("About", "help-about-symbolic", "#8E8E93"),
    }

    def __init__(self, app, pane="general"):
        super().__init__("Settings", 700, 520)
        self.app, self.state = app, app.state
        side = T.vbox(gap=2, css="sidebar")
        side.set_size_request(170, -1)
        self.tabs = {}
        for key, (name, icon, color) in self.PANES.items():
            tile = T.hbox(css="tile")
            image = T.icon(icon, 11)
            tile.pack_start(image, True, True, 0)
            css = Gtk.CssProvider()
            css.load_from_data(
                f".tile {{ background: {T.COLORS[color][T.dark()] if color in T.COLORS else color}; }}".encode()
            )
            tile.get_style_context().add_provider(css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
            tile.set_valign(Gtk.Align.CENTER)
            self.tabs[key] = T.button(T.hbox(tile, T.text(name)), "", lambda k=key: self.go(k))
            side.add(self.tabs[key])
        self.page = T.vbox(gap=16)
        self.page.set_property("margin", 20)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scroll.add(self.page)
        self.add(T.hbox(side, scroll, gap=0, expand=scroll))
        self.filling = False
        self.go(pane)

    def go(self, pane):
        self.pane = pane
        for key, b in self.tabs.items():
            T.mark(b, "on", key == pane)
        T.clear(self.page)
        getattr(self, pane)()
        self.page.show_all()

    def section(self, title, *rows):
        form = T.vbox(gap=0, css="form")
        for i, row in enumerate(rows):
            T.mark(row, "more", i > 0)
            form.add(row)
        self.page.add(T.vbox(T.text(title, "label ink2"), form, gap=6))

    def row(self, title, widget=None, note=""):
        words = T.vbox(T.text(title, wrap=True, width=30), gap=2)
        words.set_valign(Gtk.Align.CENTER)
        if note:
            words.add(T.text(note, "callout ink2", wrap=True, width=34))
        r = T.hbox(words, expand=words, gap=12, css="formrow")
        if widget:
            r.pack_end(widget, False, False, 0)
        return r

    def note(self, words):
        return T.hbox(T.text(words, "callout ink2", wrap=True, width=60), css="formrow")

    def put(self, key, restart=False):
        return lambda value: self.state.put(restart=restart, **{key: value})

    def general(self):
        c = self.state.cfg
        self.section(
            "Behavior",
            self.row("Show the buddy", switch(c["buddy"], self.put("buddy"))),
            self.row("Follow my pointer when idle", switch(c["follow"], self.put("follow"))),
        )
        self.section("Startup", self.row("Open Freefall when I log in", switch(AUTOSTART.exists(), self._autostart)))
        self.safety()
        again = T.button("Show again", "secondary", lambda: self.app.show_onboarding("welcome"))
        self.section("Setup", self.row("Onboarding", again))

    def _autostart(self, on):
        if on:
            AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
            program = ROOT / "app-linux/freefall_gtk.py"
            AUTOSTART.write_text(f'[Desktop Entry]\nType=Application\nName=Freefall\nExec="{program}"\nIcon={ICON}\n')
        else:
            AUTOSTART.unlink(missing_ok=True)

    def safety(self):
        c = self.state.cfg
        wait = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 10, 1)
        wait.set_value(c["countdown"])
        wait.set_draw_value(False)
        wait.set_size_request(120, -1)
        shown = T.text(f"{c['countdown']} s", "mono ink2")

        def moved(s):
            shown.set_text(f"{int(s.get_value())} s")
            self.state.put(countdown=int(s.get_value()))

        wait.connect("value-changed", moved)
        self.section(
            "Safety",
            self.row(
                "Ask before sending, deleting, paying or typing passwords",
                T.text("Always", "ink2"),
                "Everything else runs without asking.",
            ),
            self.row(
                "Countdown",
                T.hbox(wait, shown),
                "How long the question waits. Unless you choose Now, Freefall does not do it.",
            ),
            self.row(
                "Allow Drive mode",
                switch(c["drive"], self._drive),
                "Uses your real mouse and keyboard on the whole screen. Press Esc twice to stop.",
            ),
            self.row("Stop", T.text("Esc twice, always on", "ink2")),
        )

    def _drive(self, on):
        self.state.put(
            restart=not on, drive=on, **({} if on or self.state.cfg["mode"] != "drive" else {"mode": "dry-run"})
        )

    def voice(self):
        c = self.state.cfg
        try:
            out = subprocess.run(
                ["pactl", "-f", "json", "list", "sources"], capture_output=True, text=True, timeout=3
            ).stdout
            import json

            mics = [(s["name"], s["description"]) for s in json.loads(out) if not s["name"].endswith(".monitor")]
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            mics = []
        box = combo([("", "System default"), *mics], c["mic"], self.put("mic"))
        for cell in box.get_cells():
            cell.set_property("ellipsize", Pango.EllipsizeMode.END)
            cell.set_property("max-width-chars", 26)
        self.section(
            "Voice",
            self.row("Microphone", box),
            self.note("The microphone opens only while you hold the shortcut or leave the talk button on."),
        )
        state = T.hbox(T.text("Checking", "callout ink2"))

        def shown(ok, out):
            if state.get_parent() is None:
                return
            T.clear(state)
            if ok:
                state.add(status_line(True, "Installed", ""))
            else:
                state.add(T.button("Download (about 250 MB)", "secondary", fetch))
            state.show_all()

        def fetched(_ok, out):
            self.state.session.brain_for = None
            speech_model("status", shown)

        def fetch():
            T.clear(state)
            state.add(T.text("Downloading", "callout ink2"))
            state.show_all()
            speech_model("install", fetched)

        speech_model("status", shown)
        self.section(
            "Speech to text",
            self.row(
                "Your voice stays on this computer",
                state,
                "Whisper turns your speech into text here, on the CPU. The text of the request goes to the chosen model.",
            ),
            self.row("Language", combo(LANGUAGES, c["language"], self.put("language", True))),
        )
        rate = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -50, 60, 10)
        rate.set_value(c["rate"])
        rate.set_draw_value(False)
        rate.set_size_request(120, -1)
        rate.connect("value-changed", lambda s: self.state.put(rate=int(s.get_value())))
        self.section(
            "Spoken replies",
            self.row(
                "Speak replies",
                switch(c["speak"], self.put("speak")),
                "Off by default. Replies always appear as text; this also reads them aloud.",
            ),
            self.row("Speed", T.hbox(T.text("Slow", "caption ink3"), rate, T.text("Fast", "caption ink3"))),
            self.row(
                "Test", T.button("Hear a sample", "secondary", lambda: self.state.speak("Hi! This is how I sound."))
            ),
            self.note("Spoken by the system voice: nothing leaves the computer."),
        )

    def models(self):
        state, p = self.state, self.state.provider

        def pick(vendor):
            state.put(restart=True, provider=vendor)
            self.go("models")

        def model(value):
            state.put(restart=True, models=state.cfg["models"] | {p.vendor: value})

        options = [(q.vendor, q.name if not q.cli or has_cli(q) else f"{q.name} (not installed)") for q in PROVIDERS]
        rows = [self.row("Provider", combo(options, p.vendor, pick), p.note)]
        if p.vendor != "fake":
            hint = "the app's default" if p.cli else "model name"
            rows.append(self.row("Model", field(state.model(), model, hint), "It must accept images."))
        if p.vendor == "openai-compatible":
            rows.append(self.row("Address", field(state.cfg["url"], self.put("url", True))))
        if p.cli:
            rows.append(self.row("Command", status_line(has_cli(p), f"{p.cli} installed", f"{p.cli} not found")))
        self.section("Planner", *rows)
        if p.cli:
            words = "Freefall runs the official app with the sign-in it already has and never reads its credentials. "
            words += "The app only writes command lines; Freefall checks and runs them. Each step counts toward its usage limit."
            self.section("How it works", self.note(words))
        if p.key:
            self._key_section(p)

    def _key_section(self, p):
        saved = bool(saved_key(p))

        def keep(value):
            try:
                save_key(p, value)
            except GLib.Error as err:
                self.state.fail(f"The keyring refused the key. {err.message}")
                return
            self.state.session.brain_for = None  # the brain reads the key only when it starts
            self.state.put(restart=True)
            self.go("models")

        entry = field("", keep, "Paste the key", secret=True, width=22)
        rows = [self.row("Key", T.hbox(entry, T.button("Save", "primary", lambda: entry.emit("activate"))), p.note)]
        if saved:
            rows.insert(0, self.row("Saved in the keyring", T.button("Delete", "secondary", lambda: keep(""))))
        self.section(
            "API key",
            *rows,
            self.note("The key stays in the system keyring and goes only to the brain running on this computer."),
        )

    def shortcuts(self):
        c = self.state.cfg

        def pick(value):
            self.state.put(shortcut=value)
            self.state.hotkeys.use(value, self.state.shortcut_taken)

        def caps(*names):
            return T.hbox(*(T.text(n, "kbd") for n in names), gap=4)

        self.section(
            "Keys",
            self.row(
                "Talk (hold)",
                combo([(k, k) for k in Hotkeys.CHOICES], c["shortcut"], pick),
                "While Freefall is open, other apps do not receive this key.",
            ),
            self.row("Stop everything", caps("Esc", "Esc")),
            self.row("Cancel a question", caps("Esc")),
            self.note(
                "Esc twice always stops everything and cannot be changed. Approving takes a click on Now: no key can do it."
            ),
        )

    def privacy(self):
        s = self.state
        self.target = Gtk.ComboBoxText(valign=Gtk.Align.CENTER)
        fill_apps(self, self.target, s.cfg["app"])
        self.target.connect("changed", lambda b: self.filling or s.put(restart=True, app=b.get_active_id() or ""))
        self.section(
            "What leaves the computer",
            self.row("Now", T.text(self.app.panel.sending(), "callout ink2", wrap=True, width=34)),
            self.note(
                "Dry run, Drive and Guide send the whole main screen, only during a request. Background sends only the chosen app; the rest is black."
            ),
            self.row("Background app", self.target),
        )
        self.section(
            "What the model sees",
            self.note(
                "Freefall's panel, buddy and pills are removed from the screenshot. Guide drawings stay, so the model can check where it drew."
            ),
        )

        def wipe():
            s.tasks[:] = [s.task] if s.task else []
            write_json("history.json", s.tasks)
            s.changed()
            self.go("privacy")

        self.section(
            "History",
            self.row(f"{len(s.tasks)} tasks saved on this computer", T.button("Delete history", "secondary", wipe)),
        )

    def about(self):
        mark = T.canvas(56, 56, lambda cr: (cr.scale(2, 2), draw_drop(cr, glow=False)))
        words = T.vbox(
            T.text("Freefall", "title"),
            T.text("Open source (MIT). Linux preview.", "callout ink2", wrap=True, width=44),
            gap=3,
        )
        words.set_valign(Gtk.Align.CENTER)
        link = T.button("Freefall on GitHub", "secondary", self._site)
        self.section("About", T.hbox(mark, words, gap=14, css="formrow"), self.row("Source", link))

    def _site(self):
        Gtk.show_uri_on_window(self, "https://github.com/walidboulanouar/freefall", Gdk.CURRENT_TIME)


# ---------------------------------------------------------------- history


class History(Plain):
    def __init__(self, app):
        super().__init__("History", 780, 520)
        from freefall_gtk import MODES, ago, duration, glyph

        self.MODES, self.ago, self.duration, self.glyph = MODES, ago, duration, glyph
        self.app = app
        self.search = Gtk.SearchEntry(placeholder_text="Search tasks")
        self.search.get_style_context().add_class("field")
        self.search.connect("search-changed", lambda *_: self.list())
        self.rows, self.detail = T.vbox(gap=2), T.vbox(gap=12)
        self.detail.set_property("margin", 20)
        left = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        left.add(self.rows)
        side = T.vbox(self.search, left, expand=left, css="sidebar")
        side.set_size_request(290, -1)
        right = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        right.add(self.detail)
        self.add(T.hbox(side, right, gap=0, expand=right))
        self.picked = app.state.tasks[0] if app.state.tasks else None
        self.list()

    def list(self):
        T.clear(self.rows)
        query = self.search.get_text().lower()
        found = [t for t in self.app.state.tasks if query in t["title"].lower()]
        if not found:
            self.rows.add(T.text("No task matches" if query else "No tasks yet", "ink2"))
        for t in found:
            title = T.text(t["title"], cut=True)
            words = T.vbox(
                title, T.text(time.strftime("%b %d %H:%M", time.localtime(t["started"])), "caption ink3"), gap=0
            )
            took = T.text(self.duration((t["ended"] or time.time()) - t["started"]), "mono ink3")
            row = T.button(
                T.hbox(self.glyph("done" if t["state"] == "done" else "failed"), words, took, expand=words),
                "historyrow",
                lambda t=t: self.pick(t),
            )
            T.mark(row, "on", t is self.picked)
            self.rows.add(row)
        self.rows.show_all()
        self.show_task()

    def pick(self, task):
        self.picked = task
        self.list()

    def show_task(self):
        T.clear(self.detail)
        t = self.picked
        if not t:
            return
        total = (t["ended"] or time.time()) - t["started"]
        when = time.strftime("%Y-%m-%d at %H:%M", time.localtime(t["started"]))
        meta = f"{when} · {self.MODES[t['mode']][0]} · {self.duration(total)} · {len(t['steps'])} steps"
        self.detail.add(T.vbox(T.text(t["title"], "title", wrap=True, width=40), T.text(meta, "caption ink2"), gap=3))
        longest = max([s["s"] for s in t["steps"]] + [0.1])
        for i, s in enumerate(t["steps"]):
            words = T.vbox(
                T.text(s["line"] or s["text"], "mono", cut=True), T.text(s["text"], "caption ink3", cut=True), gap=1
            )
            words.set_size_request(190, -1)
            share, ok = s["s"] / longest, s["status"] == "done"

            def bar(_w, cr, share=share, ok=ok):
                cr.set_source_rgba(*T.rgba("canopy" if ok else "cutaway"))
                cr.rectangle(0, 0, max(1.5, 130 * share), 10)
                cr.fill()

            area = Gtk.DrawingArea(valign=Gtk.Align.CENTER)
            area.set_size_request(130, 10)
            area.connect("draw", bar)
            self.detail.add(
                T.hbox(T.text(str(i + 1), "mono ink3"), words, area, T.text(self.duration(s["s"]), "mono"), gap=10)
            )
        self.detail.add(
            T.hbox(
                T.button("Repeat as a dry run", "secondary", self.replay), T.button("Copy log", "secondary", self.copy)
            )
        )
        self.detail.show_all()

    def replay(self):
        self.app.state.put(restart=True, mode="dry-run")
        self.app.panel.open()
        self.app.state.ask(self.picked["title"])

    def copy(self):
        t = self.picked
        lines = [t["title"]] + [f"{s['line'] or s['text']}\t{s['status']}\t{s['s']} s" for s in t["steps"]]
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text("\n".join(lines), -1)


# ---------------------------------------------------------------- onboarding


class Onboarding(Plain):
    STEPS = ["welcome", "model", "share", "voice", "modes", "first"]
    NAMES = ["", "Model", "What is sent", "Voice", "Modes", "First try"]
    COPY = {
        "model": ("Pick your model", "It plans each step. Each option says who receives your data."),
        "share": ("What is sent, and to whom", "Nothing leaves the computer before you agree."),
        "voice": ("Talk to it", "Replies appear as text on screen. Hearing them is optional."),
        "modes": ("How it works with you", "Dry run is the default. You can stop at any time."),
        "first": ("A safe try", "A practice app, right here. Nothing on your computer is touched."),
    }

    def __init__(self, app, step="welcome"):
        super().__init__("Freefall", 720, 700, "ob")
        self.get_titlebar().hide()
        self.set_titlebar(None)
        self.app, self.state = app, app.state
        self.connect("destroy", lambda *_: setattr(self.state.buddy, "visible", self.state.cfg["buddy"]))
        self.stack = Gtk.Stack(transition_duration=350)
        self.add(self.stack)
        self.step = step
        self.filling = False
        self.page(None)

    def go(self, step):
        before, self.step = self.STEPS.index(self.step), step
        self.page(self.STEPS.index(step) >= before)

    def page(self, forward):
        old = self.stack.get_visible_child()
        new = self.welcome() if self.step == "welcome" else self.frame()
        new.show_all()
        self.stack.add(new)
        kinds = Gtk.StackTransitionType
        kind = kinds.NONE if forward is None else kinds.SLIDE_LEFT if forward else kinds.SLIDE_RIGHT
        self.stack.set_transition_type(kind)
        self.stack.set_visible_child(new)
        if old:
            GLib.timeout_add(400, lambda: old.destroy() and False)

    def next(self):
        if self.step == "share":
            s = self.state
            if s.provider.vendor not in STAYS and s.provider.to not in s.cfg["agreed"]:
                s.put(agreed=[*s.cfg["agreed"], s.provider.to])
        if self.step == "first":
            self.state.put(onboarded=True)
            self.app.panel.open()
            self.destroy()
        else:
            self.go(self.STEPS[self.STEPS.index(self.step) + 1])

    def welcome(self):
        body = T.vbox(gap=0, css="sky")
        mark = T.canvas(112, 112, lambda cr: (cr.scale(4, 4), draw_drop(cr, glow=False)))
        go = T.button("Get started", "act", self.next)
        go.set_halign(Gtk.Align.CENTER)
        lead = T.text("Say what you want done.\nFreefall sees your screen and does it.", "lead")
        lead.set_justify(Gtk.Justification.CENTER)
        for w, gap in ((mark, 130), (T.text("Freefall", "big"), 20), (lead, 10), (go, 28)):
            w.set_halign(Gtk.Align.CENTER)
            w.set_margin_top(gap)
            body.add(w)
        foot = T.text("Five short steps. You can change everything later in Settings.", "callb")
        foot.set_halign(Gtk.Align.CENTER)
        foot.set_margin_bottom(26)
        body.pack_end(foot, False, False, 0)
        return body

    def frame(self):
        at = self.STEPS.index(self.step)
        bars = T.hbox(gap=5)
        for i in range(1, len(self.STEPS)):
            bar = T.hbox(css="bar" + (" on" if i <= at else ""))
            bar.set_size_request(28 if i == at else 14, 5)
            bar.set_valign(Gtk.Align.CENTER)
            bars.add(bar)
        progress = T.hbox(bars, T.text(f"{at} of {len(self.STEPS) - 1}  ·  {self.NAMES[at]}", "callb ink2"), gap=12)
        title, sub = self.COPY[self.step]
        content = T.vbox(T.text(title, "h1", wrap=True, width=34), T.text(sub, "sub", wrap=True, width=60), gap=6)
        self.body = T.vbox(gap=14)
        self.body.set_margin_top(10)
        getattr(self, self.step)()
        content.add(self.body)
        content.set_border_width(0)
        back = T.button("‹ Back", "quiet", lambda: self.go(self.STEPS[at - 1]))
        self.forward = T.button({"share": "I agree", "first": "Finish"}.get(self.step, "Continue"), "act", self.next)
        foot = T.hbox(back)
        foot.pack_end(self.forward, False, False, 0)
        page = T.vbox(progress, content, expand=content, gap=14)
        page.pack_end(foot, False, False, 0)
        for side, m in (("start", 40), ("end", 40), ("top", 18), ("bottom", 14)):
            getattr(page, "set_margin_" + side)(m)
        return page

    def again(self):
        """Rebuild this step's content in place, without animation."""
        T.clear(self.body)
        getattr(self, self.step)()
        self.body.show_all()

    def choice(self, icon, title, line, foot, on, action, enabled=True):
        head = T.hbox(gap=10)
        tile = T.hbox(css="icon")
        tile.pack_start(T.icon(icon, 15), True, True, 0)
        T.add(head, tile, T.text(title, "t3"))
        if on:
            head.pack_end(T.text("✓ Chosen", "accent"), False, False, 0)
        card = T.vbox(
            head, T.text(line, "call", wrap=True, width=38), T.text(foot, "callb", wrap=True, width=38), gap=5
        )
        b = T.button(card, "obcard" + (" on" if on else ""), action)
        b.set_valign(Gtk.Align.FILL)
        b.set_sensitive(enabled)
        return b

    def seg(self, options, current, changed):
        box = T.hbox(gap=4)
        for value, name in options:
            box.add(T.button(name, "seg" + (" on" if value == current else ""), lambda v=value: changed(v)))
        return box

    def grid(self, *cards):
        g = Gtk.Grid(row_spacing=10, column_spacing=12, column_homogeneous=True)
        for i, c in enumerate(cards):
            c.set_hexpand(True)
            g.attach(c, i % 2, i // 2, 1, 1)
        self.body.add(g)

    def model(self):
        s, now = self.state, self.state.provider

        def pick(vendor):
            s.put(restart=True, provider=vendor)
            self.again()

        harness = [p for p in PROVIDERS if p.cli]
        keyed = [p for p in PROVIDERS if p.key]
        cards = []
        for p in harness:
            ok = has_cli(p)
            line = p.note if ok else f"Not installed on this computer (command {p.cli})."
            cards.append(
                self.choice(
                    "utilities-terminal-symbolic",
                    p.name,
                    line,
                    f"Your screen goes to: {p.to}",
                    p is now,
                    lambda v=p.vendor: pick(v),
                    ok,
                )
            )
        other = now if now in keyed else keyed[0]
        cards.append(
            self.choice(
                "dialog-password-symbolic",
                "API key",
                "OpenRouter, OpenAI, Anthropic or Gemini, with your own key.",
                f"Your screen goes to: {other.to}",
                now in keyed,
                lambda: pick(other.vendor),
            )
        )
        local = next(p for p in PROVIDERS if p.vendor == "openai-compatible")
        cards.append(
            self.choice(
                "computer-symbolic",
                "Local model",
                local.note,
                "Data stays on this computer",
                now is local,
                lambda: pick(local.vendor),
            )
        )
        demo = next(p for p in PROVIDERS if p.vendor == "fake")
        cards.append(
            self.choice(
                "media-playback-start-symbolic",
                "Just looking",
                demo.note,
                "Data stays on this computer",
                now is demo,
                lambda: pick("fake"),
            )
        )
        self.grid(*cards)
        row = T.hbox(gap=10)
        if now in keyed:
            row.add(self.seg([(p.vendor, p.name) for p in keyed], now.vendor, pick))
        if now.vendor != "fake":
            row.add(T.text("Model", "callb ink2"))
            keep = lambda v: s.put(restart=True, models=s.cfg["models"] | {now.vendor: v})  # noqa: E731
            row.add(field(s.model(), keep, "the app's default" if now.cli else "model name"))
        self.body.add(row)
        if now in keyed and not saved_key(now):
            self.body.add(
                T.button(
                    "The key is missing: open Settings > Models", "quiet", lambda: self.app.show("settings", "models")
                )
            )

    def share(self):
        p = self.state.provider
        if p.vendor in STAYS:
            words = "With this choice, your screen, your voice and app text stay on this computer."
        else:
            words = (
                f"When you ask for something, Freefall sends screenshots of your main screen and the text of your request to {p.to}. "
                "Everything visible goes along: close what you do not want to show first. "
                "Your voice is turned into text here and never leaves the computer."
            )
        stripe = T.hbox(css="stripe")
        body = T.text(words, "t3", wrap=True, width=58)
        self.body.add(T.hbox(stripe, body, gap=14, expand=body, css="obcard"))
        hint = (
            "To send a single app, use Background: the rest of the screen goes black. You can change this at any time."
        )
        self.body.add(T.text(hint, "call", wrap=True, width=70))

    def voice(self):
        s = self.state
        keys = T.hbox(T.text("Hold", "t3"), gap=10)
        for i, k in enumerate(s.cfg["shortcut"].split("+")):
            if i:
                keys.add(T.text("+", "t3"))
            keys.add(T.text(k, "key"))
        keys.add(T.text("to talk, from any app.", "t3"))
        for w in keys.get_children():
            w.set_valign(Gtk.Align.CENTER)
        self.body.add(keys)
        tag = T.hbox(T.text("Checking", "callb"), css="tag")
        row = T.hbox(T.text("Speech to text", "body"), tag, gap=12)

        def shown(ok, _out):
            if tag.get_parent() is None:
                return
            T.mark(tag, "ok", ok)
            tag.get_children()[0].set_text("✓ On this computer" if ok else "Download it in Settings > Voice")

        speech_model("status", shown)
        self.body.add(T.vbox(row, T.text("Whisper runs on this computer's CPU. No audio is sent.", "call")))
        words = T.vbox(
            T.text("Also speak replies", "body"),
            T.text("Off by default. Replies always appear as text on screen.", "call"),
            gap=2,
        )
        self.body.add(T.hbox(words, switch(s.cfg["speak"], lambda on: s.put(speak=on)), expand=words, css="obcard"))
        self.body.add(T.hbox(T.button("Hear a sample", "sec", lambda: s.speak("Hi! This is how I sound."))))

    def modes(self):
        s = self.state

        def pick(mode):
            s.put(restart=True, mode=mode)
            self.again()

        mode = s.cfg["mode"]
        self.grid(
            self.choice(
                "view-reveal-symbolic",
                "Dry run",
                "Shows what it would do without clicking anything.",
                "Default",
                mode == "dry-run",
                lambda: pick("dry-run"),
            ),
            self.choice(
                "help-faq-symbolic",
                "Guide",
                "Explains, points and draws. You do the clicking.",
                "Never acts",
                mode == "guide",
                lambda: pick("guide"),
            ),
            self.choice(
                "window-restore-symbolic",
                "Background",
                "Acts in one app only. Your pointer stays put.",
                "The rest of the screen goes black",
                mode == "background",
                lambda: pick("background"),
            ),
            self.choice(
                "input-mouse-symbolic",
                "Drive",
                "Uses your real mouse and keyboard.",
                "Turn it on in Settings > Safety",
                mode == "drive",
                lambda: pick("drive"),
                s.cfg["drive"],
            ),
        )
        if mode == "background":
            box = Gtk.ComboBoxText()
            fill_apps(self, box, s.cfg["app"])
            box.connect("changed", lambda b: self.filling or s.put(restart=True, app=b.get_active_id() or ""))
            self.body.add(T.hbox(T.text("App", "callb ink2"), box))
        esc = T.hbox(
            T.text("Esc", "key"), T.text("Esc", "key"), T.text("Twice to stop everything, at any time.", "body"), gap=10
        )
        self.body.add(esc)
        self.body.add(
            T.text(
                "It asks only before sending, deleting, buying, paying or typing passwords.",
                "body",
                wrap=True,
                width=60,
            )
        )

    def first(self):
        self.query = T.text("Search", "ink3")
        box = T.hbox(T.icon("edit-find-symbolic", 13), self.query, css="box")
        self.go_button = T.hbox(T.text("Search", "body"), css="go")
        self.result = T.text("No search yet", "mono")
        self.search_box = box
        app = T.vbox(T.text("Contacts", "t3"), T.hbox(box, self.go_button, expand=box), self.result, gap=12, css="try")
        app.set_property("margin", 46)
        self.body.add(T.vbox(app, css="sky"))
        self.play = T.button("Show me", "act", self.demo)
        self.body.add(
            T.hbox(self.play, T.text("The buddy flies, types and clicks only inside this frame.", "call"), gap=12)
        )

    def demo(self):
        """The original app's script: fly to the field, type, fly to the button, show the result."""
        self.play.set_sensitive(False)
        buddy, shown = self.state.buddy, self.state.buddy.visible
        buddy.visible = True
        buddy.set("working", "Working")

        def fly(widget):
            x, y = widget.translate_coordinates(
                self, widget.get_allocated_width() // 2, widget.get_allocated_height() // 2
            )
            _, ox, oy = self.get_window().get_origin()
            buddy.fly((ox + x) * buddy.scale, (oy + y) * buddy.scale, 0.9)

        def end():
            buddy.visible = shown
            self.play.set_sensitive(True)
            self.play.get_child().set_text("Show me again")

        steps = [
            (0, lambda: (self.query.set_text("Search"), self.result.set_text("No search yet"), fly(self.search_box))),
            (1000, lambda: self.query.set_text("M")),
            (1120, lambda: self.query.set_text("Ma")),
            (1240, lambda: self.query.set_text("Mar")),
            (1360, lambda: self.query.set_text("Marta")),
            (1700, lambda: fly(self.go_button)),
            (2700, lambda: (self.result.set_text("1 result: Marta Lima, ext. 214"), buddy.set("done", "Ready"), buddy.say("Found Marta: extension 214."))),
            (6800, end),
        ]  # fmt: skip
        for at, action in steps:
            GLib.timeout_add(at, lambda a=action: self.get_visible() and a() and False)


KINDS = {"settings": Settings, "history": History, "onboarding": Onboarding}
