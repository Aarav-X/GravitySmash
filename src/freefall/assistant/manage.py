"""Manage only the optional, checkout-local classifier."""

import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time

from . import ROOT, PORT, load, spark_environment
from .services import WHISPER_SOURCES, launch

ENGINE = ROOT / "engines/llama.cpp"
SERVER = ENGINE / "llama-b8500/llama-server"
MODEL = ROOT / "models/qwen3-4b/model.gguf"
PID = ROOT / "runtime/router.pid"
ARCHIVE = ROOT / "cache/llama.tar.gz"
WAKE = ROOT / "cache/wake.tar.bz2"
FILES = {
    WAKE: (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2",
        "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a",
    ),
    ARCHIVE: (
        "https://github.com/ggml-org/llama.cpp/releases/download/b8500/llama-b8500-bin-macos-arm64.tar.gz",
        "97cbf0ecb67ef6ab27d2e6d3f53b4b3940b1223e2975610c8d52029af7ca5b8a",
    ),
    MODEL: (
        "https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/bc640142c66e1fdd12af0bd68f40445458f3869b/Qwen3-4B-Q4_K_M.gguf",
        "7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5",
    ),
}


def verify(path, digest):
    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != digest:
            raise SystemExit(f"Checksum mismatch for {path}")


def install_wake():
    dest = ROOT / "models/wake"
    dest.mkdir(exist_ok=True)
    with tarfile.open(WAKE) as archive:
        for member in archive:
            if member.isfile() and member.name.endswith(("/tokens.txt", ".int8.onnx")):
                member.name = member.name.split("/")[-1]
                archive.extract(member, dest, filter="data")
    keyword = ROOT / "config/wake.txt"
    if not keyword.exists():
        keyword.write_text("▁ Y O ▁CHA T @YO_CHAT\n")
    uv = shutil.which("uv") or os.path.expanduser("~/.local/bin/uv")
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            ROOT / "modules/wake",
            "--only-binary",
            ":all:",
            "sherpa-onnx==2.0.4",
            "sherpa-onnx-core==2.0.4",
        ],
        check=True,
        env=dict(
            os.environ, UV_CACHE_DIR=str(ROOT / "cache/uv"), TMPDIR=str(ROOT / "cache/tmp"), UV_PYTHON_DOWNLOADS="never"
        ),
    )


def setup():
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        raise SystemExit("Requires native Apple Silicon Python")
    for folder in ("config", "cache/tmp", "logs", "runtime", "modules", "models/qwen3-4b", "engines"):
        (ROOT / folder).mkdir(parents=True, exist_ok=True)
    for default in (ROOT.parent / "scripts/assistant-defaults").glob("*.json"):
        if not (ROOT / "config" / default.name).exists():
            shutil.copy(default, ROOT / "config")
    load(ROOT)
    for path, (url, digest) in FILES.items():
        if not path.exists():
            part = path.with_suffix(path.suffix + ".part")
            subprocess.run(["curl", "-q", "--proto", "=https", "-fSL", "--retry", "2", "-o", part, url], check=True)
            verify(part, digest)
            part.replace(path)
        else:
            verify(path, digest)
    for dest, (source, digest) in WHISPER_SOURCES.items():
        if not dest.exists():
            verify(source, digest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, dest)
        verify(dest, digest)
    if not SERVER.exists():
        with tarfile.open(ARCHIVE) as archive:
            archive.extractall(ENGINE, filter="data")
    install_wake()
    versions = {p.name: {"url": u, "sha256": h} for p, (u, h) in FILES.items()}
    versions["sherpa-onnx"] = "2.0.4"
    versions.update(
        {p.name: {"source": "OpenWhispr local installation", "sha256": h} for p, (_, h) in WHISPER_SOURCES.items()}
    )
    (ROOT / "versions.json").write_text(json.dumps(versions, indent=2))
    (ROOT / "disabled").unlink(missing_ok=True)
    print("Verified Qwen3-4B Q4_K_M, llama.cpp b8500, Whisper and ggml-base")


def running():
    if PID.exists() and PID.read_text().strip().isdigit():
        pid = int(PID.read_text())
        if pid > 1:
            cmd = subprocess.run(
                ["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False
            )
            if cmd.stdout.startswith(str(SERVER) + " ") and str(MODEL) in cmd.stdout:
                return pid
    return None


def stop():
    if pid := running():
        os.kill(pid, signal.SIGTERM)
        for _ in range(60):
            if not running():
                break
            time.sleep(0.1)
        else:
            raise SystemExit("Router still running")
    PID.unlink(missing_ok=True)


def warm():
    """An app launch should never wait for optional model loading."""

    def worker():
        try:
            if MODEL.is_file() and SERVER.is_file() and not (ROOT / "disabled").exists():
                settings = load(ROOT).settings
                if settings["enabled"] and settings["classifier"]:
                    start()
        except (SystemExit, ValueError, KeyError, TypeError, OSError) as exc:
            print(f"Starting without classifier: {exc}", file=sys.stderr)

    threading.Thread(target=worker, daemon=True, name="assistant-warm").start()


def start():
    import fcntl

    with (ROOT / "runtime/start.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _start_locked()


def _start_locked():
    if running():
        return
    if not MODEL.exists() or not SERVER.exists():
        raise SystemExit("Run scripts/assistant setup first")
    if not load(ROOT).settings["classifier"]:
        raise SystemExit("Classifier disabled in settings.json")
    import httpx

    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(ROOT / "runtime"),
        "TMPDIR": str(ROOT / "cache/tmp"),
        "XDG_CACHE_HOME": str(ROOT / "cache"),
        "LLAMA_CACHE": str(ROOT / "cache"),
    }
    with (ROOT / "logs/server.log").open("w") as log:
        proc = subprocess.Popen(
            [
                SERVER,
                "-m",
                MODEL,
                "--host",
                "127.0.0.1",
                "--port",
                str(PORT),
                "-ngl",
                "99",
                "-c",
                "2048",
                "-np",
                "1",
                "--reasoning",
                "off",
                "--offline",
                "--no-webui",
                "--verbosity",
                "1",
            ],
            env=env,
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    PID.write_text(str(proc.pid))
    with httpx.Client(trust_env=False, timeout=0.5) as client:
        for _ in range(120):
            if proc.poll() is not None:
                break
            try:
                if client.get(f"http://127.0.0.1:{PORT}/health").status_code == 200 and proc.poll() is None:
                    print("Qwen ready on loopback. Start Freefall from this checkout as usual.")
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.25)
    if proc.poll() is None:
        proc.terminate()
    PID.unlink(missing_ok=True)
    raise SystemExit("Local engine unavailable. Check local/logs/server.log and port 18179")


def main(args):
    os.umask(0o077)
    managed = (
        "cache",
        "cache/tmp",
        "modules",
        "modules/wake",
        "models/wake",
        "models",
        "models/qwen3-4b",
        "engines",
        "engines/llama.cpp",
        "engines/whisper.cpp",
        "models/whisper-base",
        "runtime",
        "config",
        "logs",
    )
    if ROOT.is_symlink() or any((ROOT / p).is_symlink() for p in managed):
        raise SystemExit("Refusing symlinked local root")
    match args:
        case ["setup"]:
            setup()
        case ["build"]:
            subprocess.run([ROOT.parent / "scripts/assistant-build"], check=True)
        case ["app"]:
            if not (ROOT / "Freefall.app").exists():
                raise SystemExit("Run scripts/assistant build first")
            subprocess.run(["/usr/bin/open", ROOT / "Freefall.app"], check=True)
        case ["run", *request]:
            os.environ.update(spark_environment())
            os.environ.update(
                FREEFALL_PROVIDER="openai-compatible:" + os.environ.get("FREEFALL_SPARK_MODEL", "holo4-27b"),
                FREEFALL_DECIDER="local",
                FREEFALL_STT="whisper-local",
            )
            from ..cli import main as cli

            services = launch()
            try:
                raise SystemExit(cli(["run", *request]))
            finally:
                services.stdin.close()
        case ["start"]:
            start()
        case ["stop"]:
            stop()
        case ["status"] | ["models", "list"]:
            print("Yo Chat:", "installed" if (ROOT / "models/wake/tokens.txt").exists() else "absent")
            print("qwen3-4b:", "installed" if MODEL.exists() else "absent", "router PID:", running())
        case ["validate"]:
            load(ROOT)
            for path, (_, digest) in FILES.items():
                if path.exists():
                    verify(path, digest)
            for dest, (_, digest) in WHISPER_SOURCES.items():
                verify(dest, digest)
            print("Config and available downloads valid")
        case ["models", "remove", "qwen3-4b"]:
            stop()
            MODEL.unlink(missing_ok=True)
        case ["models", "remove", "wake"]:
            for path in (ROOT / "modules/wake", ROOT / "models/wake"):
                if path.exists():
                    shutil.rmtree(path)
            WAKE.unlink(missing_ok=True)
        case ["uninstall"]:
            stop()
            if not ROOT.exists():
                return
            (ROOT / "disabled").touch()
            alias = ROOT.parent / "app/build/Freefall.app"
            if alias.is_symlink() and alias.resolve() == ROOT / "Freefall.app":
                alias.unlink()
            for folder in (
                ROOT / "models/wake",
                ROOT / "modules/wake",
                ENGINE,
                ROOT / "engines/whisper.cpp",
                ROOT / "models/whisper-base",
                ROOT / "cache",
                ROOT / "runtime",
                ROOT / "logs",
                MODEL.parent,
                ROOT / "Freefall.app",
            ):
                if folder.exists():
                    shutil.rmtree(folder)
            (ROOT / "versions.json").unlink(missing_ok=True)
        case _:
            raise SystemExit(
                "Usage: assistant setup|build|app|run|start|stop|status|validate|models list|models remove qwen3-4b|uninstall"
            )


if __name__ == "__main__":
    main(sys.argv[1:])
