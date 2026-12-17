"""Keep app-owned Whisper and the local SSH forward up while the brain lives."""

from __future__ import annotations

import asyncio
import os
import threading
import select
import socket
import subprocess
import sys
import time
from pathlib import Path

from . import ROOT

WHISPER = ROOT / "engines/whisper.cpp/whisper-server"
BASE = ROOT / "models/whisper-base/ggml-base.bin"
SPEECH_PORT = 18178
SPARK_PORT = 8002
SPEECH_URL = f"http://127.0.0.1:{SPEECH_PORT}/v1"
WHISPER_SOURCES = {
    WHISPER: (
        Path("/Applications/OpenWhispr.app/Contents/Resources/bin/whisper-server-darwin-arm64"),
        "4050bbda7cec9f2b96b5761e7c709fa3d71cc4e4200bf4d8dabdabdf01b8ea7b",
    ),
    BASE: (
        Path.home() / ".cache/openwhispr/whisper-models/ggml-base.bin",
        "60ed5bc3dd14eea856493d334349b405782ddcaf0028d4b5df4088345fba2efe",
    ),
}


def listening(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.25):
            return True
    except OSError:
        return False


def vocabulary():
    from . import load

    try:
        r = load(ROOT)
        return ", ".join(
            dict.fromkeys(
                [
                    "Yo Chat",
                    *r.websites,
                    *r.folders,
                    *r.names.values(),
                    *[name for name in r.phrases if " " not in name],
                ]
            )
        )[:340]
    except (ValueError, KeyError, TypeError, OSError):
        return "Yo Chat, Blackboard, Gmail, Firefox, DaVinci Resolve, ChatGPT, Claude, Kitty, Calendar."


def commands():
    return {
        SPEECH_PORT: [
            str(WHISPER),
            "--model",
            str(BASE),
            "--host",
            "127.0.0.1",
            "--port",
            str(SPEECH_PORT),
            "--inference-path",
            "/v1/audio/transcriptions",
            "--language",
            "en",
            "--prompt",
            vocabulary(),
            "--threads",
            "6",
        ],
        SPARK_PORT: [
            "/usr/bin/ssh",
            "-N",
            "-T",
            "-S",
            "none",
            "-o",
            "ControlMaster=no",
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "ExitOnForwardFailure=yes",
            "-o",
            "ConnectTimeout=6",
            "-o",
            "ServerAliveInterval=10",
            "-o",
            "ServerAliveCountMax=2",
            "-L",
            f"127.0.0.1:{SPARK_PORT}:127.0.0.1:8002",
            "spark",
        ],
    }


def warm_speech(child):
    """Prepare the local model without touching the microphone or action pipeline."""
    from ..audio.stt import LocalWhisper

    started = time.monotonic()
    try:
        if child.poll() is not None:
            return
        # LocalWhisper retries connection refusal during startup, on loopback only.
        asyncio.run(LocalWhisper("", SPEECH_URL, "en", timeout_s=15).transcribe(bytes(32000), 16000))
        print(f"Whisper warm after {time.monotonic() - started:.2f}s", flush=True)
    except Exception as exc:
        print(f"Whisper warm-up skipped ({type(exc).__name__})", flush=True)


def start_warmup(child):
    threading.Thread(target=warm_speech, args=(child,), daemon=True, name="whisper-warm").start()


class Supervisor:
    def __init__(self):
        self.children = {}
        self.retry = {}
        self.missing = {}

    def tick(self):
        for port, argv in commands().items():
            proc = self.children.get(port)
            if proc is not None:
                if proc.poll() is None:
                    if listening(port):
                        self.missing.pop(port, None)
                    elif time.monotonic() - self.missing.setdefault(port, time.monotonic()) > 30:
                        proc.terminate()
                        self.missing.pop(port, None)
                    continue
                del self.children[port]
                print(f"Port {port}: child exited ({proc.returncode}), retrying", flush=True)
            if time.monotonic() < self.retry.get(port, 0) or listening(port):
                continue
            self.retry[port] = time.monotonic() + 10
            try:
                env = os.environ.copy()
                if port == SPEECH_PORT:
                    env.update(HOME=str(ROOT / "runtime"), TMPDIR=str(ROOT / "cache/tmp"))
                # Do not log server output: it can include transcribed speech.
                self.children[port] = subprocess.Popen(
                    argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL if port == SPEECH_PORT else None,
                    env=env,
                    cwd=ROOT,
                )
                if port == SPEECH_PORT:
                    start_warmup(self.children[port])
                print(
                    f"Starting {'Whisper' if port == SPEECH_PORT else 'Spark SSH'} on loopback port {port}", flush=True
                )
            except OSError as exc:
                print(f"Port {port}: {exc}", flush=True)

    def close(self):
        for child in self.children.values():
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def launch():
    """The brain holds the write end. EOF also cleans up after a crash."""
    env = {k: os.environ[k] for k in ("PATH", "HOME", "USER", "SSH_AUTH_SOCK", "LANG") if k in os.environ}
    env.update(PYTHONPATH=str(ROOT.parent / "src"), PYTHONDONTWRITEBYTECODE="1")
    with (ROOT / "logs/services.log").open("a") as log:
        return subprocess.Popen(
            [sys.executable, "-m", "freefall.assistant.services"],
            cwd=ROOT.parent,
            stdin=subprocess.PIPE,
            stdout=log,
            stderr=log,
            env=env,
            start_new_session=True,
        )


def main():
    supervisor = Supervisor()
    try:
        while True:
            supervisor.tick()
            if select.select([sys.stdin], [], [], 2)[0]:
                return
    finally:
        supervisor.close()


if __name__ == "__main__":
    main()
