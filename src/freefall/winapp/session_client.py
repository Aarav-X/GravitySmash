"""Async WebSocket client & local brain process manager for the Windows Desktop App."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from websockets.asyncio.client import connect

from ..act.executor import Executor
from ..act.quartz import DryRunBackend
from ..capture.backends import MSSBackend
from ..capture.displays import pick_display
from ..capture.gate import ChangeGate, encode_jpeg
from ..clock import SessionClock
from ..commands import GUIDE_VERBS, Command, parse_line
from ..config import _is_loopback

APP_KEYS_ENV = "FREEFALL_APP_KEYS"
from ..safety.killswitch import KillSwitch
from ..server.session import HEADER
from .overlay import OverlayModel

DEFAULT_WS_URL = "ws://127.0.0.1:8765/v1/session"


@dataclass
class WinAppConfig:
    brain_url: str = DEFAULT_WS_URL
    auto_serve: bool = True
    mode: str = "dry-run"
    provider: str = ""
    decider: str = ""
    live_provider: str = ""
    stt: str = ""
    stt_language: str = ""
    fps: float = 2.0
    max_edge: int = 1280
    jpeg_quality: int = 80
    hotkey: str = "ctrl+alt+space"  # push to talk (held)
    open_box_hotkey: str = "ctrl+shift+space"  # show or hide the Freefall window
    stt_base_url: str = ""  # custom OpenAI-compatible speech endpoint (stt = openai-compatible:<model>)
    privacy_ack: bool = False  # the first-run privacy note was accepted
    speak_replies: bool = True
    confirmations: bool = True
    theme: str = "system"  # system | light | dark
    accent: str = "teal"  # a preset name or #rrggbb
    drive_consent: bool = False
    capabilities: tuple[str, ...] = ("draw", "draw.visible", "live", "voice.out")
    modes: tuple[str, ...] = ("dry-run", "background", "drive", "guide")


@dataclass
class AppCallbacks:
    on_status: Callable[[str], None] = lambda _s: None
    on_label: Callable[[str], None] = lambda _l: None
    on_log: Callable[[str], None] = lambda _m: None
    on_say: Callable[[str], None] = lambda _t: None
    on_draw_update: Callable[[], None] = lambda: None
    on_answer: Callable[[str], None] = lambda _t: None
    on_confirm: Callable[[str, str, float, Callable[[bool], None]], None] = lambda _cid, _s, _t, cb: cb(False)
    on_live_state: Callable[[dict[str, Any]], None] = lambda _d: None
    on_live_transcript: Callable[[str, str, bool], None] = lambda _r, _t, _f: None
    on_task: Callable[[dict[str, Any]], None] = lambda _d: None
    on_step: Callable[[str, str, float], None] = lambda _line, _state, _secs: None  # state: now | done | error
    on_error: Callable[[str, str], None] = lambda _c, _m: None


def _port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _cursor_point() -> dict[str, int]:
    if sys.platform != "win32":
        return {"x": 0, "y": 0}
    import ctypes
    from ctypes import wintypes

    pt = wintypes.POINT()
    if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return {"x": int(pt.x), "y": int(pt.y)}
    return {"x": 0, "y": 0}


class BrainProcessManager:
    """Starts and cleanly terminates a local `freefall serve` subprocess."""

    def __init__(self, cfg: WinAppConfig, keys: dict[str, str]):
        self.cfg = cfg
        self.keys = dict(keys)
        self.proc: subprocess.Popen | None = None
        self._log_fh = None

    def ensure_running(self) -> bool:
        """Start `freefall serve` if nothing listens on the configured loopback port.
        Returns True if we spawned it, False if an external brain was already running."""
        parts = urlsplit(self.cfg.brain_url)
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 8765
        if _port_open(host, port):
            return False
        if not _is_loopback(host):
            raise RuntimeError("Auto-serve only supports loopback URLs")

        env = os.environ.copy()
        env.update(self.keys)
        env[APP_KEYS_ENV] = ",".join(sorted(self.keys))
        env["FREEFALL_EXIT_WITH_APP"] = "1"
        if self.cfg.live_provider:
            env["FREEFALL_LIVE_PROVIDER"] = self.cfg.live_provider
        if self.cfg.stt_base_url:
            env["FREEFALL_OPENAI_COMPATIBLE_BASE_URL"] = self.cfg.stt_base_url

        from .settings import auto_setup

        provider, stt = auto_setup(self.cfg.provider, self.cfg.stt, env)
        cmd = [sys.executable, "-m", "freefall.cli", "serve", "--host", host, "--port", str(port)]
        if provider:
            cmd.extend(["--provider", provider])
        if self.cfg.decider:
            cmd.extend(["--decider", self.cfg.decider])
        if stt:
            cmd.extend(["--stt", stt])
        if self.cfg.stt_language:
            cmd.extend(["--stt-language", self.cfg.stt_language])

        log_dir = Path.home() / ".freefall"
        log_dir.mkdir(parents=True, exist_ok=True)
        self._log_fh = open(log_dir / "brain.log", "a", encoding="utf-8")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=self._log_fh,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=flags,
        )
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"Brain exited early with code {self.proc.returncode} (see ~/.freefall/brain.log)")
            if _port_open(host, port):
                return True
            time.sleep(0.15)
        self.stop()
        raise RuntimeError("Timed out waiting for local brain to listen")

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except Exception:
                pass
            self._log_fh = None


@dataclass
class BrainSessionClient:
    """Protocol client connecting Windows GUI/tray/overlay/voice to `freefall serve`."""

    cfg: WinAppConfig
    callbacks: AppCallbacks = field(default_factory=AppCallbacks)
    overlay: OverlayModel = field(default_factory=OverlayModel)
    keys: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ws = None
        self._stop_evt = threading.Event()
        self._connected = threading.Event()
        self._brain_mgr: BrainProcessManager | None = None
        self._clock = SessionClock()
        self._killswitch = KillSwitch()
        self._monitor = None
        self._executor: Executor | None = None
        self._frame_seq = 0
        self._audio_seq = 0
        self._talk_bytes = 0
        self._last_frame = None
        self._live_on = False
        self._send_lock: asyncio.Lock | None = None
        self._memory = ""  # user memory text (memory.set), re-sent on every connect

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._thread_main, name="freefall-winapp", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_evt.set()
        if self._loop and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._cancel_ws)
        if self._thread is not None:
            self._thread.join(timeout=4.0)
            self._thread = None
        if self._brain_mgr is not None:
            self._brain_mgr.stop()
            self._brain_mgr = None

    def _cancel_ws(self) -> None:
        if self._ws is not None:
            asyncio.create_task(self._ws.close())

    def send_text(self, text: str) -> None:
        self._post_coro(self._send_json("input.text.append", text=text))

    def set_memory(self, text: str) -> None:
        """Send the user's memory to the brain (empty clears it). Kept for reconnects."""
        self._memory = (text or "")[:2000]
        self._post_coro(self._send_json("memory.set", text=self._memory))

    def insert_answer(self, text: str) -> None:
        """Type an answer into the focused field, through the brain's safety gate."""
        text = (text or "").strip()[:2000]
        if text:
            self._post_coro(self._send_json("answer.insert", text=text))

    def stop_task(self) -> None:
        self._post_coro(self._send_json("computer.input.nack", scope="escape", cmd_ids=[], released=[]))

    def send_audio_chunk(self, pcm: bytes) -> None:
        if pcm:
            self._talk_bytes += len(pcm)
            self._post_coro(self._send_media(2, pcm))

    def end_audio(self) -> bool:
        """Finalize push-to-talk if audio was recorded. Returns False when empty."""
        sent = self._talk_bytes
        self._talk_bytes = 0
        if sent <= 0:
            return False

        pointer = _cursor_point()  # where the talk keys were released: a spoken "click" lands here

        async def _end():
            await self._send_json("client.state", held=[], frontmost_app=None, pointer=pointer)
            await self._send_json("input.audio.end", pointer=pointer)

        self._post_coro(_end())
        return True

    def set_live(self, on: bool, provider: str | None = None) -> None:
        if on:
            self._post_coro(self._send_json("live.start", provider=provider or self.cfg.live_provider or None))
        else:
            self._post_coro(self._send_json("live.stop"))

    def set_drive_consent(self, consent: bool) -> None:
        self.cfg.drive_consent = consent
        self._post_coro(
            self._send_json("client.state", held=[], frontmost_app=None, pointer=_cursor_point(), drive_consent=consent)
        )

    def emit_draw_cleared(self, ids: list[str] | None = None) -> None:
        payload: dict[str, Any] = {"kind": "cleared", "by": "user"}
        if ids:
            payload["ids"] = ids[:32]
        self._post_coro(self._send_json("draw.event", **payload))

    def reconnect(self, new_cfg: WinAppConfig | None = None, keys: dict[str, str] | None = None) -> None:
        if new_cfg is not None:
            self.cfg = new_cfg
        if keys is not None:
            self.keys = dict(keys)
        self.stop()
        self.start()

    def _post_coro(self, coro) -> None:
        if self._loop and self._loop.is_running() and self._connected.is_set():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        else:
            coro.close()  # not connected: drop it without a "never awaited" warning

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._send_lock = asyncio.Lock()
        try:
            loop.run_until_complete(self._session_loop())
        finally:
            loop.close()
            self._loop = None

    async def _send_json(self, kind: str, **data: Any) -> None:
        if self._ws is None or self._send_lock is None:
            return
        async with self._send_lock:
            await self._ws.send(json.dumps({"type": kind, "data": data}))

    async def _send_media(self, kind: int, payload: bytes) -> None:
        if self._ws is None or self._send_lock is None or not payload:
            return
        if kind == 1:
            self._frame_seq += 1
            seq = self._frame_seq
        else:
            self._audio_seq += 1
            seq = self._audio_seq
        async with self._send_lock:
            await self._ws.send(HEADER.pack(kind, self._clock.now(), seq) + payload)

    def _make_executor(self) -> Executor:
        if self.cfg.mode in ("background", "drive") and sys.platform == "win32":
            from ..act.windows import WindowsBackend

            return Executor(WindowsBackend(), self._clock, self._killswitch, live=True)
        return Executor(DryRunBackend(), self._clock, self._killswitch, live=False)

    async def _session_loop(self) -> None:
        try:
            if self.cfg.auto_serve:
                self.callbacks.on_status("Starting brain...")
                self._brain_mgr = BrainProcessManager(self.cfg, self.keys)
                self._brain_mgr.ensure_running()

            self.callbacks.on_status("Connecting...")
            self._executor = self._make_executor()
            self._start_monitor()
            host = urlsplit(self.cfg.brain_url).hostname
            connect_kw: dict[str, Any] = {"max_size": 8 << 20}
            if _is_loopback(host):
                connect_kw["proxy"] = None
            async with connect(self.cfg.brain_url, **connect_kw) as ws:
                self._ws = ws
                displays = self._display_info()
                await self._send_json(
                    "session.create",
                    client="Freefall-Windows/0.1",
                    platform="windows",
                    displays=displays,
                    mode=self.cfg.mode,
                    modes=list(self.cfg.modes),
                    drive_consent=self.cfg.drive_consent,
                    confirmations=self.cfg.confirmations,
                    capabilities=list(self.cfg.capabilities),
                )
                self._connected.set()
                self.callbacks.on_status("Connected")
                cap_task = asyncio.create_task(self._capture_loop())
                try:
                    async for raw in ws:
                        if self._stop_evt.is_set():
                            break
                        if isinstance(raw, str):
                            await self._handle_event(json.loads(raw))
                finally:
                    cap_task.cancel()
                    await asyncio.gather(cap_task, return_exceptions=True)
        except Exception as exc:
            self.callbacks.on_error("connection", str(exc))
            self.callbacks.on_status(f"Disconnected: {exc}")
        finally:
            self._connected.clear()
            self._ws = None
            self._stop_monitor()

    def _display_info(self) -> list[dict[str, Any]]:
        try:
            d = pick_display(0)
            return [
                {
                    "id": d.display_id or 1,
                    "width_pt": d.width_pt,
                    "height_pt": d.height_pt,
                    "scale": d.scale,
                    "origin": [d.x, d.y],
                }
            ]
        except Exception:
            return [{"id": 1, "width_pt": 1920, "height_pt": 1080, "scale": 1.0, "origin": [0, 0]}]

    def _start_monitor(self) -> None:
        if sys.platform != "win32":
            return
        try:
            from ..act.interrupt import UserInputMonitor

            def on_user(_kind: str):
                if self._live_on or self.cfg.mode == "drive":
                    self._post_coro(
                        self._send_json("computer.input.nack", scope="user-input", cmd_ids=[], released=[])
                    )

            def on_esc2():
                self._killswitch.trigger("Esc twice")
                if self._executor:
                    self._executor.release_all()
                self._post_coro(self._send_json("computer.input.nack", scope="escape", cmd_ids=[], released=[]))

            self._monitor = UserInputMonitor(self._killswitch, on_user_input=on_user, on_kill=on_esc2).start()
        except Exception as exc:
            self.callbacks.on_log(f"Input monitor unavailable: {exc}")

    def _stop_monitor(self) -> None:
        if self._monitor is not None:
            try:
                self._monitor.stop()
            except Exception:
                pass
            self._monitor = None

    async def _capture_loop(self) -> None:
        try:
            backend = MSSBackend()
            disp = pick_display(0)
        except Exception as exc:
            self.callbacks.on_log(f"Capture disabled: {exc}")
            return
        gate = ChangeGate(threshold=1.5, heartbeat_s=2.0)
        interval = 1.0 / max(0.5, self.cfg.fps)
        while not self._stop_evt.is_set() and self._ws is not None:
            try:
                img = await asyncio.to_thread(backend.grab, disp, self.cfg.max_edge)
                keep, _changed, _score = gate.check(img, self._clock.now())
                if keep:
                    jpeg = encode_jpeg(img, self.cfg.jpeg_quality)
                    fw, fh = img.width, img.height
                    self._last_frame = type("F", (), {"width": fw, "height": fh, "display": disp, "t": self._clock.now()})()
                    await self._send_media(1, jpeg)
                    await self._send_json(
                        "media.frame.meta",
                        seq=self._frame_seq,
                        width=fw,
                        height=fh,
                        display=disp.display_id or 1,
                        scale=float(disp.scale or 1.0),
                    )
            except Exception:
                pass
            await asyncio.sleep(interval)

    async def _handle_event(self, ev: dict[str, Any]) -> None:
        kind = ev.get("type", "")
        d = ev.get("data") or {}
        if kind == "session.created":
            self.callbacks.on_log(f"Connected: provider={d.get('provider')} decider={d.get('decider')}")
            if self._memory:
                await self._send_json("memory.set", text=self._memory)
        elif kind == "computer.label.updated":
            self.callbacks.on_label(str(d.get("label", "")))
        elif kind == "say":
            self.callbacks.on_say(str(d.get("text", "")))
        elif kind == "ink.draw":
            self.overlay.apply_ink(d)
            self.callbacks.on_draw_update()
        elif kind == "confirm.request":
            cid = str(d.get("confirm_id", ""))
            summary = str(d.get("summary", "Confirm action"))
            countdown = float(d.get("countdown_s", 60))
            loop = asyncio.get_running_loop()

            def reply(approved: bool) -> None:
                if loop.is_running():
                    asyncio.run_coroutine_threadsafe(
                        self._send_json("confirm.reply", confirm_id=cid, approved=approved), loop
                    )

            self.callbacks.on_confirm(cid, summary, countdown, reply)
        elif kind == "computer.commands":
            await self._run_commands(d.get("cmds") or [])
        elif kind == "task.updated":
            self.callbacks.on_task(d)
        elif kind == "live.state":
            self._live_on = bool(d.get("on"))
            self.callbacks.on_live_state(d)
        elif kind == "live.transcript":
            self.callbacks.on_live_transcript(str(d.get("role", "")), str(d.get("text", "")), bool(d.get("final")))
        elif kind == "error":
            self.callbacks.on_error(str(d.get("code", "")), str(d.get("message", "")))

    async def _run_commands(self, cmds: list[dict[str, Any]]) -> None:
        results: list[dict[str, Any]] = []
        w = self._last_frame.width if self._last_frame else 1920
        h = self._last_frame.height if self._last_frame else 1080
        for item in cmds:
            cid = str(item.get("cmd_id", ""))
            line = str(item.get("line", ""))
            if results and not results[-1]["ok"]:
                results.append(
                    {
                        "cmd_id": cid,
                        "ok": False,
                        "at": self._clock.now(),
                        "error": "skipped: an earlier command failed",
                    }
                )
                continue
            mode = item.get("mode") or self.cfg.mode
            parsed = parse_line(line, width=w, height=h)
            if not isinstance(parsed, Command):
                results.append({"cmd_id": cid, "ok": False, "at": self._clock.now(), "error": "bad_command"})
                continue
            if parsed.verb in ("clear", "erase", "box", "ellipse", "circle", "line", "arrow", "stroke", "pen", "marker", "step", "label", "text", "card", "point_at", "answer"):
                err = self.overlay.apply_command(parsed)
                if parsed.verb == "answer" and err is None:
                    self.callbacks.on_answer(str(parsed.args.get("text", "")))
                self.callbacks.on_draw_update()
                results.append(
                    {
                        "cmd_id": cid,
                        "ok": err is None,
                        "at": self._clock.now(),
                        **({"error": err} if err else {"observed": {"via": "overlay"}}),
                    }
                )
                continue
            if mode == "guide" and parsed.verb not in GUIDE_VERBS:
                results.append({"cmd_id": cid, "ok": False, "at": self._clock.now(), "error": "bad_command"})
                continue
            if mode == "dry-run":
                self.callbacks.on_log(f"[dry-run] {line}")
                self.callbacks.on_step(line, "done", 0.0)
                results.append({"cmd_id": cid, "ok": True, "at": self._clock.now(), "observed": {"via": "dry-run"}})
                continue
            if self._executor is not None:
                self.callbacks.on_step(line, "now", 0.0)
                t0 = time.monotonic()
                res = await self._executor.execute(parsed, self._last_frame)
                self.callbacks.on_step(line, "error" if res.error is not None else "done", time.monotonic() - t0)
                results.append(
                    {
                        "cmd_id": cid,
                        "ok": res.error is None,
                        "at": self._clock.now(),
                        **({"error": res.error} if res.error else {"observed": {"via": "hid-events"}}),
                    }
                )
        await self._send_json("computer.command.results", results=results)
