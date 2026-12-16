"""The brain (`freefall serve`), the client (`freefall-linux ui`), settings, keys and shortcuts.

Nothing is captured before the first request. Events always arrive on the window's thread.
"""

import hashlib
import hmac
import json
import os
import queue
import secrets
import select
import socket
import subprocess
import threading
import time
from pathlib import Path

import gi

gi.require_version("Secret", "1")
from gi.repository import Gio, GLib, Secret  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BRAIN = ROOT / ".venv/bin/freefall"
CLIENT = ROOT / "clients/target/release/freefall-linux"
FOLDER = Path(GLib.get_user_config_dir()) / "freefall-linux"
STT = "whisper:small"
APP_ID = "ai.freefall.linux"  # the Rust client hides `ai.freefall.*` windows from the capture
ICON = ROOT / "clients/linux/packaging/freefall.svg"
KEYS = Secret.Schema.new(APP_ID, Secret.SchemaFlags.NONE, {"provider": Secret.SchemaAttributeType.STRING})


class Provider:
    def __init__(self, vendor, name, model, note, key=None, cli=None, to=None):
        self.vendor, self.name, self.model, self.note = vendor, name, model, note
        self.key, self.cli, self.to = key, cli, to or name  # to: who receives the screen


PROVIDERS = [
    Provider("claude-code", "Claude Code", "sonnet", "Uses your Claude Code sign-in. No key.", cli="claude", to="Anthropic"),
    Provider("chatgpt", "Codex", "", "Uses your Codex sign-in (ChatGPT plan). No key.", cli="codex", to="OpenAI"),
    Provider("openrouter", "OpenRouter", "google/gemini-3.1-flash-lite", "Key from openrouter.ai/keys", "OPENROUTER_API_KEY"),
    Provider("openai", "OpenAI", "gpt-6-luna", "Key from platform.openai.com/api-keys", "OPENAI_API_KEY"),
    Provider("anthropic", "Anthropic", "claude-haiku-5-5", "Key from platform.claude.com", "ANTHROPIC_API_KEY"),
    Provider("gemini", "Gemini", "gemini-3.1-flash-lite", "Key from aistudio.google.com", "GEMINI_API_KEY", to="Google"),
    Provider("openai-compatible", "Local model", "local", "A server on this computer that speaks the OpenAI API."),
    Provider("fake", "Demo", "demo", "A fixed script, no key and no network: dry run only."),
]  # fmt: skip
BY_VENDOR = {p.vendor: p for p in PROVIDERS}
STAYS = {"fake", "openai-compatible"}  # nothing leaves the computer

DEFAULTS = {
    "provider": "fake",
    "models": {},
    "url": "http://127.0.0.1:8080/v1",
    "mode": "dry-run",
    "app": "",
    "onboarded": False,
    "agreed": [],  # who the user agreed to send the screen to
    "drive": False,
    "countdown": 10,
    "buddy": True,
    "follow": True,
    "shortcut": "Ctrl+Space",
    "mic": "",
    "language": "",
    "speak": False,
    "rate": 0,
}


def read_json(name, default):
    try:
        return json.loads((FOLDER / name).read_text())
    except (OSError, ValueError):
        return default


def write_json(name, data):
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = FOLDER / (name + ".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    tmp.replace(FOLDER / name)


def load_config():
    old = read_json("app.json", {})
    cfg = DEFAULTS | {k: v for k, v in old.items() if k in DEFAULTS}
    if cfg["provider"] not in BY_VENDOR:  # unknown values fall back to safe ones
        cfg["provider"] = "fake"
    if cfg["mode"] not in ("dry-run", "background", "drive", "guide") or cfg["mode"] == "drive" and not cfg["drive"]:
        cfg["mode"] = "dry-run"
    return cfg


def installed_apps():
    return {a.get_display_name(): a.get_id() for a in Gio.AppInfo.get_all() if a.should_show() and a.get_id()}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def owner_proof(token):
    """nonce, our proof and the brain's expected answer (src/freefall/server/__init__.py)."""
    nonce = secrets.token_hex(16)
    sign = lambda who: hmac.new(token.encode(), f"freefall owner {who}\n{nonce}".encode(), hashlib.sha256).hexdigest()  # noqa: E731
    return f"{nonce} {sign('app')} {sign('brain')}"


def has_cli(p):
    """Is the agent's command in the usual folders or on PATH?"""
    home = Path.home()
    folders = [home / ".local/bin", home / ".opencode/bin", home / ".grok/bin", home / ".npm-global/bin"]
    folders += sorted(home.glob(".nvm/versions/node/*/bin")) + [
        Path(d) for d in os.environ.get("PATH", "").split(":") if d
    ]
    return any(os.access(f / p.cli, os.X_OK) for f in folders)


def saved_key(p):
    return Secret.password_lookup_sync(KEYS, {"provider": p.vendor}, None)


def save_key(p, value):
    if value:
        Secret.password_store_sync(
            KEYS, {"provider": p.vendor}, Secret.COLLECTION_DEFAULT, f"Freefall: {p.name}", value, None
        )
    else:
        Secret.password_clear_sync(KEYS, {"provider": p.vendor}, None)


class Session:
    def __init__(self, on_event):
        self.on_event = on_event
        self.brain = self.client = None
        self.brain_for = None
        self.port, self.token = 0, ""
        self.ready = False
        self.queue = []
        self.last_note = ""

    def send(self, cfg, **msg):
        if self.client is None and not self._start(cfg):
            return
        if self.ready:
            self._write(msg)
        else:
            self.queue.append(msg)

    def _write(self, msg):
        try:
            self.client.stdin.write(json.dumps(msg) + "\n")
            self.client.stdin.flush()
        except OSError:
            pass  # the client is gone: _client_gone reports it

    def _start(self, cfg):
        p = BY_VENDOR[cfg["provider"]]
        env = os.environ | {"FREEFALL_EXIT_WITH_APP": "1"}  # the brain exits when its input closes
        if p.key:
            key = saved_key(p)
            if key:
                env[p.key] = key
            elif not env.get(p.key):
                self.on_event(
                    {"ev": "error", "message": f"The key is missing for {p.name}. Add it in Settings > Models."}
                )
                return False
        if p.cli and not has_cli(p):
            self.on_event({"ev": "error", "message": f"{p.name} is not installed (command {p.cli})."})
            return False
        if p.vendor == "openai-compatible":
            env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = cfg["url"]
        model = cfg["models"].get(p.vendor) or p.model
        cmd = [BRAIN, "serve", "--provider", f"{p.vendor}:{model}", "--stt", STT]
        if cfg["language"]:
            cmd += ["--stt-language", cfg["language"]]
        if not p.key:
            cmd += ["--decider", "local"]  # no API key: safety is decided here, by rules
        self.ready = False
        wanted = ([*cmd], cfg["url"])
        if self.brain and self.brain.poll() is None and self.brain_for == wanted:
            return self._start_client(cfg)
        self._stop_brain()
        self.port, self.token = free_port(), secrets.token_hex(32)
        env["FREEFALL_OWNER_TOKEN"] = self.token  # this brain serves only this app
        cmd[2:2] = ["--port", str(self.port)]
        self.brain = subprocess.Popen(
            cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        self.brain_for = wanted
        self.last_note = ""
        self.client = False  # on its way: send() only queues
        threading.Thread(target=self._read_brain, args=(self.brain, dict(cfg)), daemon=True).start()
        self.on_event({"ev": "starting"})
        return True

    def _read_brain(self, brain, cfg):
        for line in brain.stdout:
            if line.startswith("brain listening"):
                GLib.idle_add(
                    lambda: self.brain is brain and self.client is False and self._start_client(cfg) and False
                )
            elif line.strip() and not self.last_note.startswith("error:"):
                self.last_note = line.strip()
        brain.wait()
        GLib.idle_add(self._brain_gone, brain)

    def _brain_gone(self, brain):
        if self.brain is brain:
            self.brain = None
            self.stop()
            self.on_event({"ev": "error", "message": f"The brain stopped. {self.last_note}"})
            self.on_event({"ev": "ended"})

    def _start_client(self, cfg):
        mode = "dry-run" if cfg["provider"] == "fake" and cfg["mode"] != "guide" else cfg["mode"]
        cmd = [CLIENT, "ui", "--brain", f"ws://127.0.0.1:{self.port}/v1/session", "--mode", mode]
        if mode == "drive":
            cmd.append("--drive-consent")
        if mode == "background":
            cmd += ["--private", cfg["app"]]
        env = os.environ | {"FREEFALL_OWNER_PROOF": owner_proof(self.token)}
        pipe = subprocess.PIPE
        self.client = subprocess.Popen(cmd, env=env, stdin=pipe, stdout=pipe, stderr=pipe, text=True)
        threading.Thread(target=self._read_client, args=(self.client,), daemon=True).start()
        return True

    def _read_client(self, client):
        for line in client.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            GLib.idle_add(self._client_event, client, event)
        error = client.stderr.read().strip()
        client.wait()
        GLib.idle_add(self._client_gone, client, error)

    def _client_event(self, client, event):
        if self.client is not client:
            return
        if event["ev"] == "ready":
            self.ready = True
            self._write({"apps": installed_apps()})
            for msg in self.queue:
                self._write(msg)
            self.queue = []
        self.on_event(event)

    def _client_gone(self, client, error):
        if self.client is client:
            self.stop()
            if error:
                self.on_event({"ev": "error", "message": error.removeprefix("error: ")})
            self.on_event({"ev": "ended"})

    def stop(self):
        """End the session; the client releases keys and buttons when its input closes."""
        client, self.client, self.ready, self.queue = self.client, None, False, []
        if client and client.poll() is None:
            try:
                client.stdin.close()
            except OSError:
                pass
            # Busy in a long action: SIGTERM would not release the keys, so wait a moment.
            GLib.timeout_add(3000, lambda: client.poll() is None and client.kill() and False)

    def _stop_brain(self):
        brain, self.brain = self.brain, None
        if brain and brain.poll() is None:
            brain.terminate()
            try:
                brain.wait(3)
            except subprocess.TimeoutExpired:
                brain.kill()
                brain.wait()

    def close(self):
        client = self.client
        self.stop()
        if client:
            try:
                client.wait(2)
            except subprocess.TimeoutExpired:
                client.kill()
        self._stop_brain()


class Hotkeys(threading.Thread):
    """The hold-to-talk shortcut from any app and, while a question is open, Esc to cancel it."""

    CHOICES = {
        "Ctrl+Space": ("Control", "space"),
        "Super+Space": ("Mod4", "space"),
        "F9": ("", "F9"),
        "F10": ("", "F10"),
    }

    def __init__(self, on_talk, on_answer):
        super().__init__(daemon=True)
        self.on_talk, self.on_answer = on_talk, on_answer
        self.jobs, (self.wake_r, self.wake_w) = queue.Queue(), os.pipe()
        self.start()

    def use(self, shortcut, on_result=None):
        self._job("talk", shortcut, on_result)

    def answers(self, on):
        self._job("answers", on, None)

    def _job(self, *job):
        self.jobs.put(job)
        os.write(self.wake_w, b"x")

    def run(self):
        from Xlib import XK, X, display, error

        d = display.Display()
        root = d.screen().root
        masks = {"Control": X.ControlMask, "Mod4": X.Mod4Mask, "": 0}
        locks = (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)  # Caps and Num Lock do not change the shortcut
        talk, answer, held = None, {}, False

        def grab(code, mask):
            bad = error.CatchError(error.BadAccess)
            for lock in locks:
                root.grab_key(code, mask | lock, False, X.GrabModeAsync, X.GrabModeAsync, onerror=bad)
            d.sync()
            return bad.get_error() is None

        def ungrab(code, mask):
            for lock in locks:
                root.ungrab_key(code, mask | lock)
            d.sync()

        def key(name):
            return d.keysym_to_keycode(XK.string_to_keysym(name))

        while True:
            if not d.pending_events():
                select.select([d.fileno(), self.wake_r], [], [])
            while not self.jobs.empty():
                os.read(self.wake_r, 1)
                kind, value, done = self.jobs.get()
                if kind == "talk":
                    if talk:
                        ungrab(*talk)
                    mod, name = self.CHOICES.get(value, self.CHOICES["Ctrl+Space"])
                    talk = (key(name), masks[mod])
                    ok = grab(*talk)
                    if done:
                        GLib.idle_add(done, ok)
                else:
                    for code in answer:
                        ungrab(code, 0)
                    answer = {key("Escape"): False} if value else {}
                    for code in answer:
                        grab(code, 0)
            while d.pending_events():
                e = d.next_event()
                if e.type == X.KeyPress and talk and e.detail == talk[0] and not held:
                    held = True
                    GLib.idle_add(self.on_talk, True)
                elif e.type == X.KeyPress and e.detail in answer:
                    GLib.idle_add(self.on_answer, answer[e.detail])
                elif e.type == X.KeyRelease and held and e.detail == talk[0]:
                    # Auto-repeat sends release and press together: check that it is still down.
                    time.sleep(0.03)
                    keys = d.query_keymap()
                    if not keys[e.detail // 8] & 1 << e.detail % 8:
                        held = False
                        GLib.idle_add(self.on_talk, False)
