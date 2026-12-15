"""Pluggable speech-to-text. Specs:

  openai:<model>      OpenAI /v1/audio/transcriptions (e.g. gpt-4o-mini-transcribe)
  groq:<model>        any OpenAI-compatible transcription endpoint via base_urls
  gemini:<model>      Google Gemini generateContent with inline WAV audio
  whisper-cpp:<model> local whisper-server or whisper-cli (e.g. base.en)
  fake:<text>         returns fixed text (tests)
"""
from __future__ import annotations

import asyncio
import base64
import io
import math
import os
import shutil
import struct
import tempfile
import time
import wave
from pathlib import Path
from typing import Protocol

import httpx

from ..config import Config, split_spec
from ..providers._http import _safe_error_text, client


class STT(Protocol):
    name: str

    async def transcribe(self, pcm: bytes, rate: int) -> str: ...


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


class OpenAITranscription:
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "openai"):
        self.model = model
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/audio/transcriptions",
            headers={"authorization": f"Bearer {self._key}"},
            data={"model": self.model, "response_format": "json"},
            files={"file": ("audio.wav", pcm_to_wav(pcm, rate), "audio/wav")},
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {resp.text[:200]}")
        return (resp.json().get("text") or "").strip()


class GeminiTranscription:
    _PROMPT = (
        "Transcribe this audio verbatim. Return only the spoken words, "
        "or an empty string if there is no speech."
    )

    def __init__(self, model: str, api_key: str | None, base_url: str):
        self.model = (model or "gemini-3.5-flash-lite").removeprefix("models/")
        self.name = f"gemini:{self.model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            raise RuntimeError(f"no API key for STT {self.name}")
        audio_b64 = base64.b64encode(pcm_to_wav(pcm, rate)).decode("ascii")
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inline_data": {"mime_type": "audio/wav", "data": audio_b64}},
                        {"text": self._PROMPT},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
        }
        t0 = time.perf_counter()
        resp = await client(self.base_url).post(
            f"{self.base_url}/models/{self.model}:generateContent",
            headers={"x-goog-api-key": self._key, "content-type": "application/json"},
            json=payload,
            timeout=httpx.Timeout(30.0),
        )
        self.last_ms = (time.perf_counter() - t0) * 1000
        if resp.status_code >= 400:
            raise RuntimeError(f"STT HTTP {resp.status_code}: {_safe_error_text(resp.content, 200)}")
        parts = [
            part.get("text", "")
            for cand in resp.json().get("candidates", [])
            for part in cand.get("content", {}).get("parts", [])
            if part.get("text") and not part.get("thought")
        ]
        return "".join(parts).strip()


_SILENCE_HALLUCINATIONS = {"you", "you.", "thank you", "thank you.", "thanks for watching", "thanks for watching.", "bye", "bye."}


def _pcm16_rms(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n == 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    return math.sqrt(sum(s * s for s in samples) / n)


def _clean_whisper_text(text: str, rms: float = 1000.0) -> str:
    cleaned = " ".join(text.strip().split())
    if cleaned in {"[BLANK_AUDIO]", "(blank audio)", "[SILENCE]", "(silence)"}:
        return ""
    if rms < 260.0 and cleaned.lower() in _SILENCE_HALLUCINATIONS:
        return ""
    return cleaned


def _resolve_whisper_model(model: str, data_dir: str) -> Path:
    raw = (model or "base.en").strip()
    candidate = Path(raw).expanduser()
    if candidate.is_file():
        return candidate
    name = raw if raw.endswith(".bin") else f"ggml-{raw}.bin"
    for base in (Path(data_dir).expanduser() / "models", Path.home() / ".freefall" / "models"):
        p = base / name
        if p.is_file():
            return p
    return Path(data_dir).expanduser() / "models" / name


def _find_whisper_cli() -> str | None:
    return shutil.which("whisper-cli") or next(
        (p for p in ("/opt/homebrew/bin/whisper-cli", "/usr/local/bin/whisper-cli") if Path(p).is_file()),
        None,
    )


class WhisperCppTranscription:
    """Offline whisper.cpp STT via local whisper-server, falling back to whisper-cli."""

    def __init__(self, model: str, data_dir: str, server_url: str | None = None):
        self.model = model or "base.en"
        self.name = f"whisper-cpp:{self.model}"
        self.model_path = _resolve_whisper_model(self.model, data_dir)
        self.server_url = (server_url or os.environ.get("FREEFALL_WHISPER_URL") or "http://127.0.0.1:8786/inference").rstrip("/")
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if len(pcm) < int(rate * 2 * 0.2):
            return ""
        rms = _pcm16_rms(pcm)
        if rms < 80.0:
            return ""
        wav = pcm_to_wav(pcm, rate)
        t0 = time.perf_counter()
        try:
            resp = await client(self.server_url).post(
                self.server_url,
                data={"response_format": "json"},
                files={"file": ("audio.wav", wav, "audio/wav")},
                timeout=httpx.Timeout(30.0),
            )
            if resp.status_code < 400:
                self.last_ms = (time.perf_counter() - t0) * 1000
                return _clean_whisper_text(resp.json().get("text") or "", rms)
        except httpx.HTTPError:
            pass

        cli = _find_whisper_cli()
        if not cli:
            raise RuntimeError("whisper-cli not found (install whisper-cpp) and whisper-server not reachable")
        if not self.model_path.is_file():
            raise RuntimeError(f"whisper model not found: {self.model_path}")

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(wav)
            wav_path = tmp.name
        try:
            proc = await asyncio.create_subprocess_exec(
                cli,
                "-m",
                str(self.model_path),
                "-f",
                wav_path,
                "-nt",
                "-np",
                "-sns",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30.0)
        finally:
            try:
                os.unlink(wav_path)
            except OSError:
                pass
        self.last_ms = (time.perf_counter() - t0) * 1000
        if proc.returncode != 0:
            raise RuntimeError(f"whisper-cli failed ({proc.returncode}): {stderr.decode(errors='replace')[:200]}")
        return _clean_whisper_text(stdout.decode(errors="replace"), rms)


class FakeSTT:
    def __init__(self, text: str = ""):
        self.text = text
        self.name = "fake"
        self.calls = 0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls += 1
        # Partial transcripts grow with audio length, like a real recognizer.
        words = self.text.split()
        secs = len(pcm) / 2 / rate
        n = max(1, min(len(words), int(secs * 3)))
        return " ".join(words[:n])


def make_stt(spec: str, config: Config) -> STT:
    vendor, model = split_spec(spec)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor in {"whisper-cpp", "whisper"}:
        return WhisperCppTranscription(model, config.data_dir)
    if vendor in {"openai", "groq", "openai-compatible"}:
        return OpenAITranscription(model, config.api_key(vendor), config.base_url(vendor), vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    raise ValueError(f"unknown STT {spec!r}")
