#!/usr/bin/python3
"""Freefall for Linux: the panel, the tray icon, Settings, History, onboarding and the buddy.

A GTK 3 version of the Mac app (app/Sources/FreefallApp); GTK 3 because it can still
place windows on X11. The brain and the screen control are Freefall's own.
`freefall_gtk.py --talk` turns the microphone on and off; `--quit` ends the app.
"""

import subprocess
import sys
import threading
import time
from array import array

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import AyatanaAppIndicator3, Gdk, Gio, GLib, Gtk  # noqa: E402

import theme as T  # noqa: E402
import windows  # noqa: E402
from buddy import Buddy, draw_drop, quoted  # noqa: E402
from session import APP_ID, BY_VENDOR, ICON, STAYS, Hotkeys, Session, load_config, read_json, write_json  # noqa: E402

MODES = {
    "dry-run": ("Dry run", "Shows what it would do. Nothing is clicked."),
    "background": ("Background", "Acts only in the app you pick. Your pointer stays put."),
    "drive": ("Drive", "Uses your real mouse and keyboard. Move them to take over."),
    "guide": ("Guide", "Explains, points and draws. You do the clicking; it never acts."),
}
BUDDY = {
    "Thinking": ("thinking", "Thinking"),
    "Working": ("working", "Working"),
    "Transcribing": ("thinking", "Transcribing"),
}
BUDDY |= {"Paused": ("waiting", "Paused"), "Waiting for you": ("waiting", "Waiting for you")}


def words(line, done=True):
    """A command in words: `click 712 116` becomes "Clicked"."""
    verb = (line.split(None, 1) or [""])[0].lower()
    said = quoted(line)
    rest = line[len(verb) :].strip()
    if verb in ("point", "arrow", "circle", "highlight"):
        return f"Pointed at “{said}”" if said else "Pointed"
    table = {
        "type": ("Typed", "Type"), "click": ("Clicked", "Click"), "double": ("Double-clicked", "Double-click"),
        "rightclick": ("Right-clicked", "Right-click"), "press": ("Pressed", "Press"),
        "scroll": ("Scrolled", "Scroll"), "drag": ("Dragged", "Drag"), "move": ("Moved the pointer", "Move the pointer"),
        "open": ("Opened", "Open"), "wait": ("Waited", "Wait"), "focus": ("Focused the field", "Focus the field"),
        "inspect": ("Looked closer", "Look closer"), "say": ("Said", "Say"), "clear": ("Cleared the drawings", "Clear the drawings"),
    }  # fmt: skip
    if verb not in table:
        return line
    out = table[verb][0 if done else 1]
    if verb in ("type", "open", "say"):
        return f"{out} “{said or rest}”"
    if verb == "press" and not rest.startswith("#"):
        return f"{out} {rest}"
    return out


def question(summary):
    """`type "hi" (reason)` becomes: Type “hi” (reason)."""
    line, gap, why = summary.partition(" (the focused")
    return words(line, done=False) + gap + why


def duration(s):
    return f"{s:.1f} s" if s < 60 else f"{int(s) // 60} min {int(s) % 60} s"


def ago(when):
    s = time.time() - when
    if s < 3600:
        return f"{max(1, int(s / 60))} min"
    return f"{int(s / 3600)} h" if s < 86400 else time.strftime("%b %d", time.localtime(when))


def glyph(status):
    """A step's 16 px dot: done, active, waiting, failed."""

    def draw(cr):
        cr.set_line_width(1.5)
        if status == "done":
            cr.set_source_rgba(*T.rgba("soft"))
            cr.arc(8, 8, 8, 0, 7)
            cr.fill()
            cr.set_source_rgba(*T.rgba("canopy"))
            cr.move_to(4.8, 8.2)
            cr.line_to(7.1, 10.5)
            cr.line_to(11.2, 5.6)
        elif status == "failed":
            cr.set_source_rgba(*T.rgba("cutaway", 0.16))
            cr.arc(8, 8, 8, 0, 7)
            cr.fill()
            cr.set_source_rgba(*T.rgba("cutaway"))
            cr.move_to(5.5, 5.5)
            cr.line_to(10.5, 10.5)
            cr.move_to(10.5, 5.5)
            cr.line_to(5.5, 10.5)
        else:
            cr.set_source_rgba(*T.rgba("hold" if status == "waiting" else "canopy"))
            cr.set_line_width(2)
            a = time.monotonic() * 5 if status == "active" else 0
            cr.arc(8, 8, 6.2, a, a + (4.6 if status == "active" else 7))
        cr.stroke()

    return T.canvas(16, 16, draw)


class State:
    """Everything the app knows and does; the panel and windows only show it and ask."""

    def __init__(self, app):
        self.app = app
        self.cfg = load_config()
        self.tasks = read_json("history.json", [])
        self.task = None  # the current task, also self.tasks[0]
        self.answer = self.problem = None
        self.status = "off"
        self.waiting = None
        self.mic = None
        self.busy = self.denied = False
        self.notice = ""
        self.session = Session(self.on_event)
        self.buddy = Buddy(lambda: self.stop())
        self.buddy.visible, self.buddy.follow = self.cfg["buddy"], self.cfg["follow"]
        self.hotkeys = Hotkeys(self.talk, self.buddy.reply)
        self.hotkeys.use(self.cfg["shortcut"], self.shortcut_taken)
        self.speaker = None

    def changed(self):
        self.app.panel.refresh()

    def shortcut_taken(self, ok):
        self.notice = (
            "" if ok else f"Another app already uses {self.cfg['shortcut']}. Change it in Settings > Shortcuts."
        )
        self.changed()

    @property
    def provider(self):
        return BY_VENDOR[self.cfg["provider"]]

    def model(self):
        return self.cfg["models"].get(self.provider.vendor, self.provider.model)

    def put(self, restart=False, **values):
        self.cfg.update(values)
        write_json("app.json", self.cfg)
        self.buddy.visible, self.buddy.follow = self.cfg["buddy"], self.cfg["follow"]
        if restart and self.session.client is not None:
            self.stop()  # the next session starts with what changed
        self.changed()

    # ---------------------------------------------------------------- requests

    def agreed(self):
        return self.provider.vendor in STAYS or self.provider.to in self.cfg["agreed"]

    def can_ask(self):
        self.problem = None
        if not self.agreed():
            self.app.show_onboarding("share")
            return False
        if self.cfg["mode"] == "background" and not self.cfg["app"]:
            self.problem = "Pick the app it may act in."
            self.app.panel.open()
        self.changed()
        return self.problem is None

    def ask(self, text):
        if text.strip() and self.can_ask():
            self.answer = None
            self.busy = True
            self.buddy.set("thinking", "Thinking")
            self.send(text=text.strip())

    def driving(self):
        return self.cfg["mode"] == "drive" and self.provider.vendor != "fake"

    def send(self, **msg):
        """In Drive the panel hides first, so focus returns to the user's app."""
        self.changed()
        if not (self.driving() and self.app.panel.get_visible()):
            self.session.send(self.cfg, **msg)
            return
        self.app.panel.hide()
        session = self.session.client  # a stop in the meantime cancels the send
        GLib.timeout_add(
            400, lambda: self.session.client is session and self.busy and self.session.send(self.cfg, **msg) and False
        )

    def talk(self, on):
        if on and not self.mic:
            if not self.can_ask():
                return
            self.hush()
            cmd = ["parecord", "--raw", "--format=s16le", "--rate=24000", "--channels=1", "--latency-msec=50"]
            if self.cfg["mic"]:
                cmd.append("--device=" + self.cfg["mic"])
            try:
                self.mic = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            except OSError:
                self.fail("parecord was not found, so the microphone cannot record.")
                return
            threading.Thread(target=self._read_mic, args=(self.mic,), daemon=True).start()
            self.buddy.set("listening", "Listening")
        elif not on and self.mic:
            self.mic.terminate()  # _read_mic sends the rest and the end of speech
        self.changed()

    def _read_mic(self, mic):
        while chunk := mic.stdout.read(4800):  # 0.1 s
            chunk = chunk[: len(chunk) // 2 * 2]
            GLib.idle_add(self._heard, mic, chunk)
        mic.wait()
        GLib.idle_add(self._mic_done, mic)

    def _heard(self, mic, chunk):
        if self.mic is mic:
            samples = array("h", chunk)
            self.buddy.level = min(1, (sum(v * v for v in samples) / max(1, len(samples))) ** 0.5 / 5000)
            self.session.send(self.cfg, audio=chunk.hex())

    def _mic_done(self, mic):
        if self.mic is mic:
            self.mic = None
            self.busy = True
            self.buddy.set("thinking", "Transcribing")
            self.send(audio_end=True)

    def stop(self):
        mic, self.mic = self.mic, None
        if mic:
            mic.terminate()
        self.hush()
        self.session.stop()
        self.waiting = None
        self.buddy.drop_question()
        self.hotkeys.answers(False)
        self._finish("stopped")
        self.busy = False
        self.buddy.set("idle")
        self.changed()

    def hush(self):
        if self.speaker and self.speaker.poll() is None:
            self.speaker.terminate()
            subprocess.Popen(["spd-say", "-C"])

    def speak(self, text):
        self.hush()
        cmd = [
            "spd-say",
            "-w",
            "-l",
            (self.cfg["language"] or "pt-BR").split("-")[0],
            "-r",
            str(self.cfg["rate"]),
            "--",
            text,
        ]
        try:
            self.speaker = subprocess.Popen(cmd)
        except OSError:
            self.notice = "spd-say was not found, so replies cannot be spoken."

    def fail(self, message):
        self.problem = message
        self.buddy.set("error", message.split(".")[0][:60])
        if not self.cfg["buddy"]:
            self.app.panel.open()
        self.changed()

    # ---------------------------------------------------------------- events

    def on_event(self, e):
        kind = e["ev"]
        if kind == "starting":
            self.status = "starting"
        elif kind == "ready":
            self.status = "ready"
        elif kind == "label":
            if e["text"] == "Listening":  # the brain is idle: also covers speech that made no request
                if not self.task and self.session.ready and not self.mic:
                    self.busy = False
                    if self.buddy.state not in ("done", "error"):
                        self.buddy.set("idle")
            elif e["text"] in BUDDY and not self.waiting:
                self.buddy.set(*BUDDY[e["text"]])
        elif kind == "say":
            self.answer = e["text"]
            if self.cfg["buddy"]:
                self.buddy.say(e["text"])
            else:
                self.app.panel.open()
            if self.cfg["speak"]:
                self.speak(e["text"])
        elif kind == "error":
            if not self.task:
                self.busy = False
            if self.denied:
                self.denied = False  # it stopped because the user said no: that is not a problem
            else:
                self.fail(e["message"])
        elif kind == "act":
            self._acting(e)
        elif kind == "command":
            self._acted(e)
        elif kind == "task":
            self._task(e)
        elif kind == "confirm":
            self._confirm(e)
        elif kind == "stopped":
            self.stop()
            self.buddy.say("Stopped with Esc twice.")
        elif kind == "ended":
            self.status = "off"
            problem = self.buddy.state == "error"
            self._finish("stopped")
            self.busy, self.waiting = False, None
            self.buddy.drop_question()
            self.hotkeys.answers(False)
            if not problem:
                self.buddy.set("idle")
        self.changed()

    def _steps(self):
        return self.task["steps"] if self.task else []

    def _acting(self, e):
        line = e["line"]
        verb = line.split(None, 1)[0].lower() if line.strip() else ""
        if verb in ("circle", "arrow", "highlight", "clear"):
            self.buddy.draw_line(line, e["region"], e["frame"])
        if e["at"]:
            self.buddy.fly(*e["at"], e["fly"])
        if verb == "point" and e["at"] and quoted(line):
            self.buddy.tag(*e["at"], quoted(line), e["fly"])
        if self.task and verb not in ("done", "note", "task", "say"):
            # The step that asked for confirmation becomes the running step.
            if not (self._steps() and self._steps()[-1]["status"] in ("waiting", "active")):
                self._steps().append({})
            step = self._steps()[-1]
            step.update(line=line, text=words(line, done=False), status="active", at=time.time(), s=0)

    def _acted(self, e):
        step = next(
            (s for s in reversed(self._steps()) if s.get("line") == e["line"] and s["status"] == "active"), None
        )
        if step:
            text = words(e["line"]) if e["ok"] else f"{words(e['line'], done=False)}: {e['error']}"
            step.update(text=text, status="done" if e["ok"] else "failed", s=round(time.time() - step["at"], 2))

    def _task(self, e):
        if e["state"] in ("active", "queued"):
            self.busy = True
            if not self.task or self.task["id"] != e["id"]:
                self._finish("stopped")
                now = time.time()
                self.task = {"id": e["id"], "title": e["title"], "state": "active", "started": now, "ended": None}
                self.task |= {"mode": self.cfg["mode"], "steps": []}
                self.tasks.insert(0, self.task)
            self.task["title"] = e["title"]
        elif self.task and self.task["id"] == e["id"]:
            ok = e["state"] == "done"
            self._finish("done" if ok else "stopped")
            self.busy = False
            self.buddy.set("done", "Ready") if ok else self.buddy.set("idle")

    def _finish(self, state):
        task, self.task = self.task, None
        if task:
            for s in task["steps"]:
                if s["status"] in ("active", "waiting"):
                    s["status"] = "failed"
            task.update(state=state, ended=time.time())
            del self.tasks[200:]
            write_json("history.json", self.tasks)

    def _confirm(self, e):
        client = self.session.client
        seconds = min(e["countdown"], self.cfg["countdown"]) if e["countdown"] > 0 else self.cfg["countdown"]
        self.waiting = e["id"]
        if self.task:
            self.task["steps"].append(
                {"line": "", "text": question(e["summary"]), "status": "waiting", "at": time.time(), "s": 0}
            )

        def answered(ok):
            self.waiting = None
            self.denied = not ok
            self.hotkeys.answers(False)
            if self.session.client is client:  # otherwise the session that asked is gone
                self.send(confirm=e["id"], ok=ok)

        self.buddy.ask(question(e["summary"]), seconds, answered)
        self.hotkeys.answers(True)


class Panel(Gtk.Window):
    """The 360 px panel that drops from the menu bar on a Mac."""

    def __init__(self, app):
        super().__init__(title="Freefall", decorated=False, resizable=False, skip_taskbar_hint=False)
        self.app = app
        self.set_icon_from_file(str(ICON))
        self.set_visual(self.get_screen().get_rgba_visual() or self.get_screen().get_system_visual())
        self.set_app_paintable(True)
        self.set_keep_above(True)
        self.get_style_context().add_class("clear")
        self.connect("delete-event", lambda *_: self.hide() or True)
        self.connect("key-press-event", self._key)
        self.connect("size-allocate", self._shape)

        self.state_dot = T.canvas(6, 6, self._draw_dot)
        self.state_text = T.text("", "caption ink2")
        gear = T.button(T.icon("emblem-system-symbolic"), "gear", lambda: app.show("settings"), "Settings")
        header = T.hbox(
            T.canvas(18, 18, lambda cr: (cr.scale(0.6, 0.6), draw_drop(cr, glow=False))), T.text("Freefall", "headline")
        )
        header.pack_end(gear, False, False, 0)
        header.pack_end(T.hbox(self.state_dot, self.state_text, gap=5), False, False, 0)
        grip = Gtk.EventBox(visible_window=False)
        grip.add(header)
        grip.connect(
            "button-press-event", lambda _w, e: self.begin_move_drag(e.button, int(e.x_root), int(e.y_root), e.time)
        )

        self.mic = T.button(T.icon("audio-input-microphone-symbolic", 13), "mic", self._toggle_mic, "Talk")
        self.entry = Gtk.Entry(has_frame=False)
        self.entry.get_accessible().set_name("Ask Freefall")
        ghost = T.text("Ask Freefall", "ghost")  # GTK's own vanishes on focus; the original's does not
        self.entry.connect("changed", lambda e: ghost.set_visible(not e.get_text()))
        line = Gtk.Overlay()
        line.add(self.entry)
        line.add_overlay(ghost)
        line.set_overlay_pass_through(ghost, True)
        self.entry.connect("activate", self._submit)
        self.field = T.hbox(self.mic, line, expand=line, css="ask")
        self.entry.connect("focus-in-event", lambda *_: T.mark(self.field, "focus", True))
        self.entry.connect("focus-out-event", lambda *_: T.mark(self.field, "focus", False))

        self.top, self.card, self.recent = T.vbox(gap=12), T.vbox(gap=12), T.vbox(gap=6)
        self.hint = T.hbox(gap=6)
        self.segments = {m: T.button(MODES[m][0], "", lambda m=m: self._mode(m)) for m in MODES}
        track = T.hbox(gap=0, css="track")
        track.set_homogeneous(True)
        for b in self.segments.values():
            track.pack_start(b, True, True, 0)
        self.note = T.text("", "callout ink2", wrap=True, width=44)
        self.target = Gtk.ComboBoxText()
        self.target.connect("changed", self._target)
        self.target_row = T.hbox(T.text("App", "label"), self.target, expand=self.target)
        footer = T.hbox(
            T.button("History", "link", lambda: app.show("history")),
            T.button("Settings", "link", lambda: app.show("settings")),
            gap=14,
        )
        footer.pack_end(T.button("Quit", "link", app.quit), False, False, 0)
        modes = T.vbox(track, self.note, self.target_row, gap=7)
        body = T.vbox(
            T.vbox(grip, self.top, self.field, self.hint, gap=12), modes, self.card, T.rule(), self.recent, T.rule(), footer,
            gap=12, css="panel",
        )  # fmt: skip
        body.set_size_request(360, -1)
        self.add(body)
        body.show_all()
        self.ticking = False
        self.filling = False
        self.refresh_targets()

    # ---------------------------------------------------------------- open and close

    def open(self, at_pointer=True):
        self.refresh_targets()
        self.refresh()
        if not self.get_visible():
            display = Gdk.Display.get_default()
            _, x, y = display.get_default_seat().get_pointer().get_position()
            area = display.get_monitor_at_point(x, y).get_workarea()
            self.move(area.x + area.width - 360 - 44, area.y)
            self.show()
        self.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)
        self.entry.grab_focus()

    def _shape(self, _w, area):
        """The shadow around the panel does not catch clicks."""
        import cairo

        if self.get_window():
            rect = cairo.RectangleInt(22, 8, area.width - 44, area.height - 38)
            self.get_window().input_shape_combine_region(cairo.Region(rect), 0, 0)

    def _key(self, _w, e):
        if e.keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        return False

    def _submit(self, *_):
        text = self.entry.get_text()
        if text.strip():
            self.entry.set_text("")
            self.app.state.ask(text)

    def _toggle_mic(self):
        self.app.state.talk(not self.app.state.mic)

    def _mode(self, mode):
        state = self.app.state
        if mode == "drive" and not state.cfg["drive"]:
            self.app.show("settings", "safety")
        elif mode != state.cfg["mode"]:
            state.put(restart=True, mode=mode)

    def _target(self, box):
        if not self.filling:
            self.app.state.put(restart=True, app=box.get_active_id() or "")

    def refresh_targets(self):
        state = self.app.state
        windows.fill_apps(self, self.target, state.cfg["app"] if state else "")

    # ---------------------------------------------------------------- drawing

    def status(self):
        s = self.app.state
        if s.waiting:
            return "Waiting for you", "hold"
        if s.mic:
            return "Listening", "canopy"
        if s.status == "starting":
            return "Starting", "hold"
        if s.busy:
            return s.buddy.label or "Working", "canopy"
        return ("Ready", "landed") if s.problem is None else ("Problem", "cutaway")

    def _draw_dot(self, cr):
        cr.set_source_rgba(*T.rgba(self.status()[1]))
        cr.arc(3, 3, 3, 0, 7)
        cr.fill()

    def sending(self):
        s = self.app.state
        stays = "; your voice stays on this computer"
        if s.provider.vendor in STAYS:
            return "Your screen, voice and text stay on this computer"
        what = f"only {s.cfg['app'] or 'the chosen app'}" if s.cfg["mode"] == "background" else "your screen"
        return f"{'Sending' if s.busy else 'When you ask, sends'} {what} to {s.provider.to}{stays}"

    def refresh(self):
        s = self.app.state
        if s is None or not self.entry:
            return
        self.state_text.set_text(self.status()[0])
        self.state_dot.queue_draw()
        T.mark(self.mic, "on", bool(s.mic))
        self._fill_top(s)
        self._fill_hint(s)
        for m, b in self.segments.items():
            T.mark(b, "on", m == s.cfg["mode"])
            T.mark(b, "off", m == "drive" and not s.cfg["drive"])
        demo = s.provider.vendor == "fake" and s.cfg["mode"] != "guide"
        self.note.set_text(
            "The demo always dry-runs: it plans and clicks nothing." if demo else MODES[s.cfg["mode"]][1]
        )
        self.target_row.set_visible(s.cfg["mode"] == "background")
        self._fill_card(s)
        self._fill_recent(s)
        if s.task and not self.ticking:
            self.ticking = True
            GLib.timeout_add(250, self._tick)

    def _tick(self):
        s = self.app.state
        self.ticking = bool(s.task)
        if s.task and self.get_visible():
            self._fill_card(s)
        return self.ticking

    def _fill_top(self, s):
        T.clear(self.top)
        if s.problem:
            note = T.text(s.problem, "callout ink2", wrap=True, select=True, width=36)
            warn = T.icon("dialog-warning-symbolic", 11)
            warn.get_style_context().add_class("cutaway")
            warn.set_valign(Gtk.Align.START)
            self.top.add(T.hbox(warn, note, T.button("OK", "link", self._dismiss_problem), expand=note))
        if s.provider.vendor == "fake":
            note = T.text(
                "Pick a model to do real work: Claude Code, Codex or a provider with your key.",
                "callout",
                wrap=True,
                width=38,
            )
            go = T.button("Pick a model", "primary", lambda: self.app.show("settings", "models"))
            go.set_halign(Gtk.Align.START)
            self.top.add(T.vbox(note, go, css="card offer"))
        else:
            self.top.add(T.hbox(T.dot("canopy"), T.text(self.sending(), "callout ink2", wrap=True, width=44), gap=6))
        if s.notice:
            self.top.add(T.text(s.notice, "caption hold", wrap=True, width=44))
        self.top.show_all()

    def _dismiss_problem(self):
        self.app.state.problem = None
        self.refresh()

    def _fill_hint(self, s):
        T.clear(self.hint)
        key = T.text(s.cfg["shortcut"], "kbd")
        T.add(self.hint, T.text("Hold", "caption ink2"), key, T.text("to talk from any app", "caption ink2"))
        self.hint.show_all()

    def _fill_card(self, s):
        T.clear(self.card)
        if s.answer:
            title = T.hbox(T.text("Answer", "caption ink3"))
            title.pack_end(T.button("Dismiss", "link", self._dismiss_answer), False, False, 0)
            body = T.text(s.answer, "", wrap=True, select=True, width=40)
            self.copy = T.button("Copy", "secondary", self._copy)
            self.card.add(T.vbox(title, body, T.hbox(self.copy), css="card"))
        if s.task:
            t = s.task
            clock = int(time.time() - t["started"])
            square = T.canvas(
                7, 7, lambda cr: (cr.set_source_rgba(*T.rgba("cutaway")), cr.rectangle(0, 0, 7, 7), cr.fill())
            )
            stop = T.button(T.hbox(square, T.text("Stop", "label"), gap=4), "stop", s.stop)
            title = T.text(t["title"], "headline", cut=True)
            head = T.hbox(title, T.text(f"{clock // 60}:{clock % 60:02d}", "mono ink2"), stop, expand=title)
            rows = T.vbox(gap=0)
            steps = t["steps"][-8:]
            for i, step in enumerate(steps):
                rows.add(self._step(s, step, first=i == 0, last=i == len(steps) - 1))
            self.card.add(T.vbox(T.text("Now", "caption ink3"), T.vbox(head, rows, css="card"), gap=8))
        self.card.show_all()
        self.card.set_visible(bool(s.answer or s.task))

    def _step(self, s, step, first, last):
        status = step["status"]
        now = status in ("active", "waiting")
        label = T.text(step["text"], "headline" if now else "", cut=True)
        row = T.hbox(glyph(status), label, expand=label)
        if status == "waiting" and s.buddy.confirm:
            row.pack_end(T.text(f"em {int(s.buddy.confirm['left']) + 1} s", "mono hold"), False, False, 0)
        elif step["s"]:
            row.pack_end(T.text(duration(step["s"]), "mono ink3"), False, False, 0)
        row.set_size_request(-1, 24)

        def line(_w, cr):  # the line that joins the dots
            h = row.get_allocated_height()
            cr.set_source_rgba(*T.rgba("hairlineStrong"))
            if not first:
                cr.rectangle(7.5, 0, 1, h / 2 - 8)
            if not last:
                cr.rectangle(7.5, h / 2 + 8, 1, h / 2 - 8)
            cr.fill()
            return False

        row.connect("draw", line)
        return row

    def _dismiss_answer(self):
        self.app.state.answer = None
        self.refresh()

    def _copy(self):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.app.state.answer, -1)
        self.copy.get_child().set_text("Copied")

    def _fill_recent(self, s):
        T.clear(self.recent)
        title = T.hbox(T.text("Recent", "caption ink3"))
        title.pack_end(T.button("See all", "link", lambda: self.app.show("history")), False, False, 0)
        self.recent.add(title)
        past = [t for t in s.tasks if t is not s.task][:3]
        if not past:
            self.recent.add(T.text("Nothing yet. Ask for something above.", "callout ink2"))
        for t in past:
            label = T.text(t["title"], "", cut=True)
            when = T.text(ago(t["started"]), "caption ink3")
            took = T.text(duration((t["ended"] or t["started"]) - t["started"]), "mono ink3")
            row = T.hbox(glyph("done" if t["state"] == "done" else "failed"), label, took, when, expand=label)
            row.set_size_request(-1, 26)
            self.recent.add(row)
        self.recent.show_all()


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.state = self.panel = None
        self.open_windows = {}

    def do_startup(self):
        Gtk.Application.do_startup(self)
        T.start()
        self.panel = Panel(self)
        self.add_window(self.panel)
        self.state = State(self)
        T._listeners.append(self._repaint)
        self.hold()
        menu = Gtk.Menu()
        self.tray = AyatanaAppIndicator3.Indicator.new(
            "freefall", str(ICON), AyatanaAppIndicator3.IndicatorCategory.APPLICATION_STATUS
        )
        for name, action in (
            ("Open Freefall", self.panel.open),
            ("Stop everything", self.state.stop),
            ("History", lambda: self.show("history")),
            ("Settings", lambda: self.show("settings")),
            ("Quit", self.quit),
        ):
            item = Gtk.MenuItem(label=name)
            item.connect("activate", lambda _i, a=action: a())
            menu.append(item)
        menu.show_all()
        self.tray.set_menu(menu)
        self.tray.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)

    def _repaint(self):
        for w in [self.panel, *self.open_windows.values()]:
            w.queue_draw()

    def do_command_line(self, line):
        args = line.get_arguments()
        if "--quit" in args:
            self.quit()
        elif "--talk" in args:
            self.state.talk(not self.state.mic)
        elif not self.state.cfg["onboarded"]:
            self.show_onboarding()
        else:
            self.panel.open()
        return 0

    def show(self, name, *args):
        """One window of each kind; asking again brings it to the front."""
        if name in self.open_windows:
            w = self.open_windows[name]
            if args:
                w.go(*args)
        else:
            w = self.open_windows[name] = windows.KINDS[name](self, *args)
            self.add_window(w)
            w.connect("destroy", lambda *_: self.open_windows.pop(name, None))
            w.show_all()
            w.settle()
        w.present_with_time(Gtk.get_current_event_time() or Gdk.CURRENT_TIME)

    def show_onboarding(self, *step):
        self.show("onboarding", *step)

    def quit(self):
        if self.state.mic:
            self.state.mic.terminate()
        self.state.hush()
        self.state._finish("stopped")
        self.state.session.close()
        Gtk.Application.quit(self)


if __name__ == "__main__":
    GLib.set_prgname(APP_ID)
    Gdk.set_program_class(APP_ID)
    sys.exit(App().run(sys.argv))
