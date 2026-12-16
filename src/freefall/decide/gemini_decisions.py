"""Gemini Decisions API. One shared observation per batch of questions."""

import json
from time import perf_counter
from typing import Sequence

import httpx

from ..config import Config
from ..providers._http import client
from .base import Answer, Frame, MalformedDecision, Question
from .structured import answers, levels, validate

MODEL = "gemini-decision-2"


def _kind(q: Question) -> str:
    return "noul" if q.kind == "predicate" else q.kind


def _question(q: Question) -> dict:
    item: dict = {"type": _kind(q), "instructions": q.instructions}
    if q.kind == "choice":
        item["criteria"] = dict.fromkeys(q.options or [], "")
    elif q.kind == "score":
        item["criteria"] = levels(q)
    return item


def _rows(questions: list[Question], raw: dict) -> list[dict]:
    if not isinstance(raw, dict) or set(raw) != {q.name for q in questions}:
        raise ValueError("Unexpected answer set")
    rows = []
    for q in questions:
        item = raw[q.name]
        if not isinstance(item, dict) or item.get("type") != _kind(q):
            raise ValueError("Unexpected answer type")
        row = {**item, "name": q.name, "type": q.kind}
        if q.kind == "predicate":
            row["probability"] = item["noul"]
        rows.append(row)
    return rows


class GeminiDecisions:
    name = f"gemini:{MODEL}"

    def __init__(self, config: Config):
        self.config = config
        self.base_url = config.base_url("gemini")

    async def decide(
        self,
        questions: list[Question],
        *,
        text: str = "",
        images: Sequence[Frame] = (),
        state: dict | None = None,
    ) -> list[Answer]:
        if not questions:
            return []
        validate(questions)
        key = self.config.api_key("gemini")
        if not key:
            raise ValueError("Missing Gemini API key")
        start = perf_counter()
        parts = [{"type": "text", "text": text}] if text else []
        if state is not None:
            parts.append({"type": "text", "text": json.dumps(state)})
        parts.extend({"type": "image", "mime_type": frame.mime, "data": frame.b64()} for frame in images)
        response = await client(self.base_url).post(
            f"{self.base_url}/decisions",
            headers={"x-goog-api-key": key},
            json={"model": MODEL, "input": parts, "questions": {q.name: _question(q) for q in questions}},
            timeout=httpx.Timeout(30.0, connect=10.0),
        )
        if not response.is_success:
            raise MalformedDecision(f"Gemini Decisions returned HTTP {response.status_code}")
        try:
            rows = _rows(questions, response.json()["answers"])
            return answers(questions, rows, self.name, start)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise MalformedDecision("Invalid Gemini decision response") from None


def create(spec_rest: str, config: Config) -> GeminiDecisions:
    if spec_rest and spec_rest != MODEL:
        raise ValueError(f"Gemini Decisions requires {MODEL}")
    return GeminiDecisions(config)
