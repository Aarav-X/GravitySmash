"""`freefall bench marks`: measure a real provider's target picking with and
without Set-of-Mark numbered tags.

Each case is a recorded (or built-in synthetic) screen plus its element table.
It runs twice through the configured Provider: once with the unmarked frame and
`marks=False` prompts, once with numbered tags drawn with PIL on a copy of the
frame and `marks=True` prompts. The model's streamed reply is parsed with
`LineParser`; a `press #N` / `click #N` must name the target element and a
`click X Y` must land inside its rectangle. Accuracy comes only from the
provider's real replies: there are no hard-coded guesses.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import asdict, dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageDraw

from .brain.prompt import build_context, system_prompt
from .commands import Command, LineParser, element_name
from .elements import ElementTable, parse_table
from .providers.base import Provider
from .types import Frame, Message

TAG_HEIGHT = 14
TAG_BG = (255, 220, 0)


@dataclass
class MarksCase:
    name: str
    task: str
    target_n: int
    elements: list[dict]
    width: int = 1280
    height: int = 800
    table: str = "t1"
    frame_seq: int = 1
    # The recorded unmarked frame, when loaded from a fixture; None renders a
    # synthetic screen from the elements instead.
    jpeg: bytes | None = None


DEFAULT_CASES: list[MarksCase] = [
    MarksCase(
        name="search",
        task="Click the Search button",
        target_n=2,
        elements=[
            {"n": 1, "role": "AXTextField", "title": "Query", "x": 80, "y": 60, "w": 260, "h": 32},
            {"n": 2, "role": "AXButton", "title": "Search", "x": 360, "y": 60, "w": 90, "h": 32},
            {"n": 3, "role": "AXButton", "title": "Cancel", "x": 470, "y": 60, "w": 90, "h": 32},
        ],
    ),
    MarksCase(
        name="send",
        task="Open Settings",
        target_n=1,
        elements=[
            {"n": 1, "role": "AXButton", "title": "Settings", "x": 40, "y": 24, "w": 96, "h": 28},
            {"n": 2, "role": "AXStaticText", "title": "Home", "x": 160, "y": 24, "w": 80, "h": 24},
        ],
    ),
    MarksCase(
        name="result",
        task="Open the second result",
        target_n=2,
        elements=[
            {"n": 1, "role": "AXLink", "title": "Result 1", "x": 120, "y": 180, "w": 420, "h": 40},
            {"n": 2, "role": "AXLink", "title": "Result 2", "x": 120, "y": 240, "w": 420, "h": 40},
            {"n": 3, "role": "AXLink", "title": "Result 3", "x": 120, "y": 300, "w": 420, "h": 40},
        ],
    ),
    MarksCase(
        name="dialog",
        task="Click Replace",
        target_n=2,
        elements=[
            {"n": 1, "role": "AXButton", "title": "Cancel", "x": 500, "y": 400, "w": 90, "h": 30},
            {"n": 2, "role": "AXButton", "title": "Replace", "x": 610, "y": 400, "w": 90, "h": 30},
        ],
    ),
]


@dataclass
class MarksSummary:
    provider: str
    cases: int
    unmarked_correct: int
    marked_correct: int
    unmarked_accuracy: float
    marked_accuracy: float
    details: list[dict] = field(default_factory=list)

    def format(self) -> str:
        return (
            f"marks target accuracy ({self.provider}): without marks {self.unmarked_correct}/{self.cases} "
            f"({self.unmarked_accuracy:.0%}), with marks {self.marked_correct}/{self.cases} "
            f"({self.marked_accuracy:.0%})"
        )

    def as_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------- frames & cases
def _tag_pos(x: int, y: int, w: int, h: int, text: str, frame_w: int, frame_h: int) -> tuple[int, int, int, int]:
    """Tag rectangle just above the element's top-left, clamped to the frame."""
    tag_w = max(TAG_HEIGHT, 8 + 6 * len(text))
    tx = min(max(0, x), max(0, frame_w - tag_w))
    ty = min(max(0, y - TAG_HEIGHT), max(0, frame_h - TAG_HEIGHT))
    return tx, ty, tag_w, TAG_HEIGHT


def _draw_tags(img: Image.Image, elements: list[dict]) -> None:
    draw = ImageDraw.Draw(img)
    for el in elements:
        n = el.get("n")
        if type(n) is not int or n < 1:
            continue
        x, y, w, h = (int(el.get(k, 0)) for k in ("x", "y", "w", "h"))
        text = str(n)
        tx, ty, tw, th = _tag_pos(x, y, w, h, text, img.width, img.height)
        draw.rectangle((tx, ty, tx + tw, ty + th), fill=TAG_BG, outline=(0, 0, 0))
        draw.text((tx + 4, ty + 1), text, fill=(0, 0, 0))


def _synthetic_screen(case: MarksCase, marks: bool) -> bytes:
    img = Image.new("RGB", (case.width, case.height), (245, 246, 248))
    draw = ImageDraw.Draw(img)
    for el in case.elements:
        x, y, w, h = (int(el.get(k, 0)) for k in ("x", "y", "w", "h"))
        draw.rounded_rectangle((x, y, x + w, y + h), radius=6, fill=(255, 255, 255), outline=(110, 120, 140), width=2)
        name = element_name(el)
        if name:
            draw.text((x + 10, y + max(4, h // 2 - 6)), name[:40], fill=(20, 20, 20))
    if marks:
        _draw_tags(img, case.elements)
    buf = BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def case_jpeg(case: MarksCase, marks: bool) -> bytes:
    """The JPEG sent to the model: the recorded/unmarked frame, or a copy with
    PIL-drawn numbered tags when `marks` is on."""
    if case.jpeg is None:
        return _synthetic_screen(case, marks)
    if not marks:
        return case.jpeg
    with Image.open(BytesIO(case.jpeg)) as loaded:
        loaded.load()
        img = loaded.convert("RGB")
    if img.size != (case.width, case.height):
        raise ValueError(
            f"case {case.name}: frame is {img.width}x{img.height}, table expects {case.width}x{case.height}"
        )
    _draw_tags(img, case.elements)
    buf = BytesIO()
    img.save(buf, "JPEG", quality=85)
    return buf.getvalue()


def case_table(case: MarksCase) -> ElementTable:
    table = parse_table(
        {
            "table": case.table,
            "frame_seq": case.frame_seq,
            "frame": [case.width, case.height],
            "elements": [dict(e) for e in case.elements],
        }
    )
    if table.get(case.target_n) is None:
        raise ValueError(f"case {case.name}: target #{case.target_n} is not in the element table")
    return table


def case_frame(case: MarksCase, marks: bool) -> Frame:
    return Frame(
        jpeg=case_jpeg(case, marks),
        width=case.width,
        height=case.height,
        t=0.0,
        seq=case.frame_seq,
        marks=marks,
        marks_table=case.table if marks else None,
    )


def case_messages(case: MarksCase, table: ElementTable, frame: Frame, marks: bool) -> list[Message]:
    context = build_context(
        task=case.task,
        frame=frame,
        turn=1,
        max_turns=3,
        held="none",
        confirmed=[],
        feedback=[],
        elements=table.lines(),
        marks=marks,
    )
    return [Message("system", system_prompt(elements=True, marks=marks)), Message("user", context)]


# ------------------------------------------------------------------ fixtures
def _case_from_dict(data: object, base: Path | None, where: str) -> MarksCase:
    if not isinstance(data, dict):
        raise ValueError(f"{where}: case must be a JSON object")
    name, task = data.get("name"), data.get("task")
    target_n, elements = data.get("target_n"), data.get("elements")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{where}: missing name")
    if not isinstance(task, str) or not task.strip():
        raise ValueError(f"{where}: missing task")
    if type(target_n) is not int or target_n < 1:
        raise ValueError(f"{where}: target_n must be a positive integer")
    if not isinstance(elements, list) or not elements:
        raise ValueError(f"{where}: elements must be a non-empty list")
    jpeg = None
    if "frame_b64" in data:
        if not isinstance(data["frame_b64"], str):
            raise ValueError(f"{where}: frame_b64 must be a base64 string")
        try:
            jpeg = base64.b64decode(data["frame_b64"], validate=True)
        except ValueError as exc:
            raise ValueError(f"{where}: invalid frame_b64 ({exc})") from exc
    elif "frame" in data:
        if not isinstance(data["frame"], str) or not data["frame"]:
            raise ValueError(f"{where}: frame must be a path")
        path = Path(data["frame"])
        if not path.is_absolute():
            path = (base or Path(".")) / path
        try:
            jpeg = path.read_bytes()
        except OSError as exc:
            raise ValueError(f"{where}: cannot read frame {path} ({exc.strerror or exc})") from exc
    width, height = data.get("width"), data.get("height")
    if jpeg is not None and (width is None or height is None):
        try:
            with Image.open(BytesIO(jpeg)) as im:
                w, h = im.size
        except Exception as exc:
            raise ValueError(f"{where}: frame is not a readable image ({exc})") from exc
        width = width if width is not None else w
        height = height if height is not None else h
    width = 1280 if width is None else width
    height = 800 if height is None else height
    if type(width) is not int or width < 1 or type(height) is not int or height < 1:
        raise ValueError(f"{where}: width and height must be positive integers")
    table = data.get("table", "t1")
    frame_seq = data.get("frame_seq", 1)
    if not isinstance(table, str) or not table:
        raise ValueError(f"{where}: table must be a non-empty string")
    if type(frame_seq) is not int or frame_seq < 0:
        raise ValueError(f"{where}: frame_seq must be a non-negative integer")
    return MarksCase(
        name=name,
        task=task,
        target_n=target_n,
        elements=list(elements),
        width=width,
        height=height,
        table=table,
        frame_seq=frame_seq,
        jpeg=jpeg,
    )


def _cases_from_file(path: Path) -> list[MarksCase]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"cannot read {path}: {exc}") from exc
    if path.suffix.lower() == ".jsonl":
        items = []
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name}:{lineno}: invalid JSON ({exc})") from exc
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}: invalid JSON ({exc})") from exc
        if isinstance(data, dict) and "cases" in data:
            items = data["cases"]
        elif isinstance(data, dict) and "target_n" in data:
            items = [data]
        else:
            items = data
        if not isinstance(items, list):
            raise ValueError(f'{path.name}: expected a case, a list or {{"cases": [...]}}')
    return [_case_from_dict(item, path.parent, f"{path.name}[{i}]") for i, item in enumerate(items)]


def load_cases(path: str | Path) -> list[MarksCase]:
    """Load recorded cases from a JSON/JSONL file or a directory of them.

    A case's optional `frame` path is relative to its file; `frame_b64` holds a
    JPEG inline. Without either, a synthetic screen is rendered from the
    elements.
    """
    p = Path(path)
    if not p.exists():
        raise ValueError(f"cases path not found: {p}")
    if p.is_dir():
        files = sorted(child for child in p.iterdir() if child.suffix.lower() in (".json", ".jsonl"))
        if not files:
            raise ValueError(f"no .json or .jsonl case files in {p}")
        cases: list[MarksCase] = []
        for child in files:
            cases.extend(_cases_from_file(child))
        if not cases:
            raise ValueError(f"no cases in {p}")
        return cases
    cases = _cases_from_file(p)
    if not cases:
        raise ValueError(f"no cases in {p}")
    return cases


# ------------------------------------------------------------------ provider run
async def _stream_reply(provider: Provider, messages: list[Message], frame: Frame) -> str:
    parts: list[str] = []
    async for chunk in provider.stream(messages, images=[frame]):
        parts.append(str(chunk))
    return "".join(parts)


def judge_pick(parsed: list, case: MarksCase, table: ElementTable) -> tuple[str | None, bool]:
    """The first actionable pick in a parsed reply and whether it hits the target."""
    target = table.get(case.target_n)
    for item in parsed:
        if not isinstance(item, Command):
            continue
        if item.verb == "el_press":
            n = item.args.get("el")
            return f"press #{n}", n == case.target_n
        if item.verb == "click":
            x, y = item.args.get("x"), item.args.get("y")
            hit = (
                target is not None
                and isinstance(x, int)
                and isinstance(y, int)
                and target["x"] <= x < target["x"] + target["w"]
                and target["y"] <= y < target["y"] + target["h"]
            )
            return f"click {x} {y}", bool(hit)
    return None, False


async def evaluate_marks(
    provider: Provider,
    cases: Iterable[MarksCase] | None = None,
    *,
    provider_name: str | None = None,
) -> MarksSummary:
    """Run every case twice through `provider` (unmarked and marked) and
    report real target-picking accuracy."""
    chosen = list(DEFAULT_CASES if cases is None else cases)
    details: list[dict] = []
    correct = {False: 0, True: 0}
    for case in chosen:
        table = case_table(case)
        for marks in (False, True):
            frame = case_frame(case, marks)
            messages = case_messages(case, table, frame, marks)
            reply = await _stream_reply(provider, messages, frame)
            parser = LineParser(width=case.width, height=case.height, elements=table)
            parsed = parser.feed(reply) + parser.flush()
            pick, ok = judge_pick(parsed, case, table)
            if ok:
                correct[marks] += 1
            prompt = "\n".join(m.content for m in messages).lower()
            details.append(
                {
                    "case": case.name,
                    "marks": marks,
                    "target_n": case.target_n,
                    "pick": pick,
                    "correct": ok,
                    "prompt_has_marks": "numbered tags" in prompt,
                }
            )
    n = len(chosen)
    return MarksSummary(
        provider=provider_name or getattr(provider, "name", type(provider).__name__),
        cases=n,
        unmarked_correct=correct[False],
        marked_correct=correct[True],
        unmarked_accuracy=correct[False] / n if n else 0.0,
        marked_accuracy=correct[True] / n if n else 0.0,
        details=details,
    )


def run_marks_bench(
    provider: Provider,
    cases: Iterable[MarksCase] | None = None,
    *,
    provider_name: str | None = None,
) -> MarksSummary:
    """Synchronous convenience wrapper for callers with no running loop."""
    return asyncio.run(evaluate_marks(provider, cases, provider_name=provider_name))
