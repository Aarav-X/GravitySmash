"""Pluggable speech-to-text. Specs:

  openai:<model>      OpenAI /v1/audio/transcriptions (e.g. gpt-4o-mini-transcribe)
  groq:<model>        any OpenAI-compatible transcription endpoint via base_urls
  gemini:<model>      Google Gemini generateContent with inline WAV audio
  whisper.cpp:<language>  local whisper-cli with a user-configured model
  fake:<text>         returns fixed text (tests)
"""
from __future__ import annotations

import asyncio
import base64
import io
import shutil
import sys
import time
import wave
from pathlib import Path
from typing import Protocol

from .sources import resample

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


class TranscriptionSetupError(RuntimeError):
    """Actionable setup messages safe to display in the app."""


class WhisperCppTranscription:
    def __init__(self, language: str, model: str):
        self.language = language or "auto"
        self.name = f"whisper.cpp:{self.language}"
        self.model = Path(model).expanduser()

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self.model.is_absolute() or not self.model.is_file():
            raise TranscriptionSetupError("Set whisper_model to an existing absolute model path.")
        local = Path(sys.executable).with_name("whisper-cli")
        executable = str(local) if local.is_file() else shutil.which("whisper-cli")
        if not executable:
            raise TranscriptionSetupError("Install whisper-cli in the Freefall environment or on PATH.")
        samples = await asyncio.to_thread(resample, pcm, rate, 16000)
        return await _local_transcript(
            pcm_to_wav(samples, 16000), executable, "-m", str(self.model), "-l", self.language,
            "-nt", "-np", "-otxt", "-of", "-", "-f", "-",
        )


class ParakeetTranscription:
    def __init__(self, variant: str):
        if variant not in ("v3", "ultra"):
            raise TranscriptionSetupError("Choose Parakeet v3 or Ultra.")
        self.variant = variant
        self.name = f"parakeet:{variant}"

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        helper = Path(sys.executable).with_name("FreefallParakeet")
        if not helper.is_file():
            raise TranscriptionSetupError("Build the optional FreefallParakeet helper first.")
        samples = await asyncio.to_thread(resample, pcm, rate, 16000)
        return await _local_transcript(samples, str(helper), self.variant)


async def _local_transcript(samples: bytes, *command: str) -> str:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(90):
            output, _ = await process.communicate(samples)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    if process.returncode:
        raise RuntimeError(f"Local recognizer exited with status {process.returncode}")
    return output.decode().strip()



class OpenAITranscription:
    def __init__(self, model: str, api_key: str | None, base_url: str, vendor: str = "openai"):
        self.vendor = vendor
        self.model = model
        self.name = f"{vendor}:{model}"
        self._key = api_key
        self.base_url = base_url
        self.last_ms = 0.0

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        if not self._key:
            if self.vendor == "openai":
                raise TranscriptionSetupError("Voice needs an OpenAI API key or local STT. A ChatGPT plan alone cannot transcribe here.")
            raise TranscriptionSetupError("Missing API key for speech recognition.")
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
            raise TranscriptionSetupError("Missing Gemini API key for speech recognition.")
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
    if vendor == "parakeet":
        return ParakeetTranscription(model)
    if vendor == "whisper.cpp":
        return WhisperCppTranscription(model, config.whisper_model)
    if vendor == "fake":
        return FakeSTT(model)
    if vendor in {"openai", "groq", "openai-compatible"}:
        return OpenAITranscription(model, config.api_key(vendor), config.base_url(vendor), vendor)
    if vendor == "gemini":
        return GeminiTranscription(model, config.api_key("gemini"), config.base_url("gemini"))
    raise ValueError(f"unknown STT {spec!r}")
