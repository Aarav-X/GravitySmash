"""UITarsPointer: a fast visual grounding pointer lane over OpenAI-compatible HTTP.

Pairs any general planner (which writes `point "Click the Apply button"`) with a
UI-TARS model served on an OpenAI-compatible `/v1/chat/completions` endpoint
(oMLX, vLLM, LM Studio, Ollama, or remote HTTPS). UI-TARS is prompted in its
native `start_box` action format and the reply is translated into ordinary
Freefall command lines (`click`, `double`, `drag`, `scroll`) dispatched through
the same safety gate and client as every other command.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from time import perf_counter
from typing import Any

import httpx

from ..providers._http import client as http_client
from ..redact import redact
from .dexter import PointerError, PointResult

NATIVE_PROMPT = (
    "You are a GUI agent. You are given a single mouse instruction and a screenshot.\n"
    "Output ONLY the next action using one of these exact formats:\n"
    "click(start_box='(x,y)')\n"
    "left_double(start_box='(x,y)')\n"
    "right_single(start_box='(x,y)')\n"
    "drag(start_box='(x1,y1)', end_box='(x2,y2)')\n"
    "scroll(start_box='(x,y)', direction='down or up or right or left')\n\n"
    "User Instruction: {instruction}"
)

SCROLL_PX = 240
_BOX_MARKERS = re.compile(r"<\|box_start\|>|<\|box_end\|>")
_NUM = r"-?\d+(?:\.\d+)?"
_POINT_RE = re.compile(rf"\(\s*({_NUM})\s*,\s*({_NUM})(?:\s*,\s*({_NUM})\s*,\s*({_NUM}))?\s*\)")
_VERB_RE = re.compile(r"\b(click|left_double|right_single|drag|scroll)\s*\(", re.I)
_START_RE = re.compile(r"start_box\s*=\s*['\"]([^'\"]+)['\"]", re.I)
_END_RE = re.compile(r"end_box\s*=\s*['\"]([^'\"]+)['\"]", re.I)
_DIR_RE = re.compile(r"direction\s*=\s*['\"]?(down|up|left|right)['\"]?", re.I)


def _find_action_call(text: str) -> tuple[str, str] | None:
    m = _VERB_RE.search(text)
    if not m:
        return None
    depth = 1
    in_quote: str | None = None
    i = m.end()
    while i < len(text):
        ch = text[i]
        if in_quote:
            if ch == in_quote and text[i - 1] != "\\":
                in_quote = None
        elif ch in ("'", '"'):
            in_quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return m.group(1).lower(), text[m.end() : i]
        i += 1
    return None


def _extract_xy(raw_box: str, width: int, height: int) -> tuple[int, int] | None:
    cleaned = _BOX_MARKERS.sub("", raw_box)
    m = _POINT_RE.search(cleaned)
    if not m:
        return None
    x1, y1 = float(m.group(1)), float(m.group(2))
    if m.group(3) is not None and m.group(4) is not None:
        x2, y2 = float(m.group(3)), float(m.group(4))
        x, y = round((x1 + x2) / 2), round((y1 + y2) / 2)
    else:
        x, y = round(x1), round(y1)
    if x == width and width > 0:
        x = width - 1
    if y == height and height > 0:
        y = height - 1
    if not (0 <= x < width and 0 <= y < height):
        return None
    return x, y


def parse_uitars_action(text: str, width: int, height: int) -> str | None:
    """Translate one UI-TARS native action string into a Freefall command line."""
    if not text or width <= 0 or height <= 0:
        return None
    found = _find_action_call(text)
    if not found:
        return None
    verb, args = found
    sm = _START_RE.search(args)
    if not sm:
        return None
    start = _extract_xy(sm.group(1), width, height)
    if start is None:
        return None
    x, y = start
    if verb == "click":
        return f"click {x} {y}"
    if verb == "left_double":
        return f"double {x} {y}"
    if verb == "right_single":
        return f"click {x} {y} right"
    if verb == "drag":
        em = _END_RE.search(args)
        if not em:
            return None
        end = _extract_xy(em.group(1), width, height)
        if end is None:
            return None
        return f"drag {x} {y} {end[0]} {end[1]}"
    if verb == "scroll":
        dm = _DIR_RE.search(args)
        if not dm:
            return None
        dx, dy = {
            "down": (0, SCROLL_PX),
            "up": (0, -SCROLL_PX),
            "right": (SCROLL_PX, 0),
            "left": (-SCROLL_PX, 0),
        }[dm.group(1).lower()]
        return f"scroll {x} {y} {dx} {dy}"
    return None


async def probe(base_url: str, key: str | None = None, model: str = "", timeout: float = 3.0) -> str:
    """One GET /models check, no frames. Returns a plain status line."""
    url = base_url.rstrip("/")
    headers: dict[str, str] = {}
    if key:
        headers["authorization"] = f"Bearer {key}"
    t0 = perf_counter()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.get(f"{url}/models", headers=headers)
            r.raise_for_status()
            data = r.json()
    except Exception as exc:
        raise PointerError(f"cannot reach {url} ({type(exc).__name__}: {redact(str(exc))[:120]})") from exc
    ms = (perf_counter() - t0) * 1000
    ids = [m.get("id", "") for m in (data.get("data") or []) if isinstance(m, dict)]
    if model and ids and model not in ids:
        raise PointerError(f"model {model!r} not served at {url}")
    label = model or (ids[0] if ids else "ready")
    return f"model {label}, probe {ms:.0f} ms"


class UITarsPointer:
    """Single-step UI-TARS grounding pointer over OpenAI-compatible `/v1/chat/completions`."""

    def __init__(
        self,
        model: str,
        base_url: str,
        *,
        api_key: str | None = None,
        max_seconds: float = 20.0,
        guard: Callable[[bytes], None] | None = None,
        client_factory: Callable[[str], httpx.AsyncClient] | None = None,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self._key = api_key
        self.max_seconds = max_seconds
        self.guard = guard
        self._client_factory = client_factory
        self.name = f"uitars:{model}"

    def _headers(self) -> dict[str, str]:
        h = {"content-type": "application/json"}
        if self._key:
            h["authorization"] = f"Bearer {self._key}"
        return h

    def _payload(self, instruction: str, frame: Any) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": frame.data_url()}},
                        {"type": "text", "text": NATIVE_PROMPT.format(instruction=instruction)},
                    ],
                }
            ],
            "max_tokens": 96,
            "temperature": 0.0,
            "stream": False,
        }

    async def point(
        self,
        instruction: str,
        *,
        frames,
        dispatch: Callable[[str], Awaitable[bool]],
        should_stop: Callable[[], bool] = lambda: False,
        stop_after_press: bool = False,
    ) -> PointResult:
        if should_stop():
            return PointResult(status="stopped")
        frame = frames.newest()
        if frame is None:
            return PointResult(status="error", detail="no frame available")
        if self.guard is not None:
            try:
                self.guard(frame.jpeg)
            except Exception as exc:
                return PointResult(status="error", detail=f"privacy guard: {exc}")
        if should_stop():
            return PointResult(status="stopped")

        t0 = perf_counter()
        try:
            client = self._client_factory(self.base_url) if self._client_factory else http_client(self.base_url)
            resp = await asyncio.wait_for(
                client.post(
                    f"{self.base_url}/chat/completions",
                    headers=self._headers(),
                    json=self._payload(instruction, frame),
                ),
                timeout=self.max_seconds,
            )
            resp.raise_for_status()
            data = resp.json()
        except asyncio.TimeoutError:
            return PointResult(status="timeout", detail=f"timed out after {self.max_seconds:.0f}s")
        except Exception as exc:
            return PointResult(status="error", detail=redact(f"{type(exc).__name__}: {exc}")[:200])

        infer_ms = (perf_counter() - t0) * 1000
        if should_stop():
            return PointResult(status="stopped", steps=1, step_ms=[infer_ms], inference_ms=[infer_ms])

        text = ""
        for ch in data.get("choices") or []:
            msg = ch.get("message") or {}
            if isinstance(msg.get("content"), str):
                text = msg["content"].strip()
                break

        line = parse_uitars_action(text, frame.width, frame.height)
        if not line:
            return PointResult(
                status="impossible",
                detail=f"could not parse UI-TARS action: {text[:80]!r}",
                steps=1,
                step_ms=[infer_ms],
                inference_ms=[infer_ms],
            )

        ok = await dispatch(line)
        first_press_ms = (perf_counter() - t0) * 1000
        if not ok:
            return PointResult(
                status="stopped",
                detail="dispatch refused",
                steps=1,
                step_ms=[infer_ms],
                inference_ms=[infer_ms],
                lines=[line],
                first_press_ms=first_press_ms,
            )
        return PointResult(
            status="pressed" if stop_after_press else "done",
            steps=1,
            step_ms=[infer_ms],
            inference_ms=[infer_ms],
            lines=[line],
            first_press_ms=first_press_ms,
        )
