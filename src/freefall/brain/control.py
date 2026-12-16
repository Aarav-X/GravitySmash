"""Decider-driven control: ask a fast decider to choose the next action.

The planner path (`BrainConfig.control == "planner"`) asks a large model to
write command lines. This module is the other path (`control == "decider"`):
each turn builds a closed list of candidate actions from what is on screen
(the accessibility element table, the instant-command grammar, text to type,
basic navigation keys and a coarse click grid), asks the decider one `choice`
question, and maps the chosen label back to the command lines it stands for.
The lines then run through the same safety gate, modes and executor as any
other command.

The request comes from `Brain.task`; while the user speaks, partial voice
transcripts update it (audio/voice.py `on_partial`), so the next choice sees
the newest wording.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .. import instant
from ..commands import MAX_TYPE_CHARS, element_describe, quote
from ..decide.base import Question
from ..elements import ElementTable
from ..platforms import resolve_platform
from ..types import Frame

# Enough options for the visible controls without turning the request into a
# huge prompt; the client puts actionable and enabled elements first.
MAX_OPTIONS = 64
MAX_ELEMENT_OPTIONS = 36
GRID_COLS = 4
GRID_ROWS = 3
MAX_TYPING_CHARS = min(MAX_TYPE_CHARS, 300)

QUESTION_NAME = "next_action"

_TEXT_ROLES = {"textfield", "textarea", "searchfield", "combobox", "field"}
_SKIP_ROLES = {
    "statictext",
    "text",
    "heading",
    "image",
    "group",
    "window",
    "document",
    "list",
    "table",
    "scrollarea",
    "toolbar",
    "menubar",
    "menu",
    "splitter",
    "unknown",
    "tabgroup",
}
_ARTICLE = re.compile(r"^(?:a|an|the|my|some|this|that|new)\b", re.I)
_LEADIN = r"^(?:(?:please|hey\s+freefall|freefall|can\s+you|could\s+you|would\s+you|will\s+you)[,\s]+)*"
_QUOTED = re.compile(r'"([^"\n]{1,300})"|“([^”\n]{1,300})”|«([^»\n]{1,300})»')
_TYPING_VERB = re.compile(rf"{_LEADIN}(?:type|write|enter|fill(?:\s+in)?|input|paste|put)\b", re.I)
_TYPING_PHRASE = re.compile(
    rf"{_LEADIN}(?:type|write|enter|fill(?:\s+in)?|input|paste|put)\s+(?:(?:in|into|the)\s+)?"
    r"(?:(?:text|word|phrase|following)\s+)?(.+)$",
    re.I,
)
_SEARCH_PHRASE = re.compile(
    rf"{_LEADIN}(?:search(?:\s+for)?|look\s+up|look\s+for|find)\s+(.+?)(?:\s+(?:in|on|using|with)\s+.*)?$",
    re.I,
)
_DESTINATION = re.compile(
    r"\s+(?:into|in|on|to)\s+(?:the\s+|a\s+|an\s+|my\s+)?(?:[a-z]+\s+){0,3}"
    r"(?:field|box|bar|input|form|page|browser|window|app|search)\b.*$",
    re.I,
)


@dataclass(frozen=True)
class Option:
    label: str  # exact choice sent to the decider
    lines: tuple[str, ...]  # command lines the choice stands for
    kind: str = "action"  # action | done


def _role(el: dict) -> str:
    return str(el.get("role") or "").lower().removeprefix("ax").replace(" ", "")


def _clean_text(text: str) -> str:
    return " ".join(str(text).split()).strip()


def typing_text(request: str) -> str | None:
    """Text the user explicitly asked to type or search for, or None.

    Only explicit forms are extracted ("type ...", "write ...", "search for
    ...", a quoted phrase after a typing verb), so ordinary requests never
    turn into a type option by accident.
    """
    if not isinstance(request, str):
        return None
    req = _clean_text(request)
    if not req:
        return None
    text: str | None = None
    # A quoted phrase after a typing verb.
    if _TYPING_VERB.search(req):
        quoted = _QUOTED.search(req)
        if quoted:
            text = next((g for g in quoted.groups() if g is not None), None)
    if text is None:
        m = _TYPING_PHRASE.search(req)
        if m:
            body = m.group(1).strip()
            body = _DESTINATION.sub("", body).strip()
            body = body.strip(" .,!?;:")
            if body and not _ARTICLE.match(body):
                text = body
    if text is None:
        m = _SEARCH_PHRASE.search(req)
        if m:
            body = m.group(1).strip(" .,!?;:")
            if body:
                text = body
    if text is None:
        return None
    text = text.strip()
    if len(text) >= 2 and ((text[0] == text[-1] and text[0] in "\"'") or (text[0] == "“" and text[-1] == "”")):
        text = text[1:-1]
    text = _clean_text(text)
    if not text or len(text) > MAX_TYPING_CHARS or not text.isprintable():
        return None
    return text


def _pointer_px(pointer: tuple[int, int] | None, width: int, height: int) -> tuple[int, int]:
    if pointer is not None and 0 <= pointer[0] < width and 0 <= pointer[1] < height:
        return pointer
    return width // 2, height // 2


class _Options:
    def __init__(self, limit: int):
        self.limit = limit
        self.items: list[Option] = []
        self._labels: set[str] = set()
        self._lines: set[tuple[str, ...]] = set()

    def add(self, label: str, lines: tuple[str, ...] | list[str], kind: str = "action") -> None:
        lines = tuple(lines)
        if not lines or lines in self._lines or len(self.items) >= self.limit:
            return
        label = _clean_text(label)
        if not label:
            return
        base, n = label, 2
        while label in self._labels:
            label = f"{base} [{n}]"
            n += 1
        self._labels.add(label)
        self._lines.add(lines)
        self.items.append(Option(label, lines, kind))


def build_options(
    frame: Frame,
    table: ElementTable | None,
    request: str,
    *,
    platform: str | None = None,
    pointer: tuple[int, int] | None = None,
    max_options: int = MAX_OPTIONS,
) -> list[Option]:
    """Candidate actions for this screen and request, plus a final `done`."""
    w, h = max(1, frame.width), max(1, frame.height)
    cx, cy = _pointer_px(pointer, w, h)
    opts = _Options(max_options - 1)  # always leave room for done
    req = _clean_text(request)
    text = typing_text(req)

    # 1. An exact instant command for the request ("scroll down", "open X",
    #    "press cmd+t", "type hi").
    if req:
        try:
            intent = instant.match(req, platform=platform)
        except Exception:
            intent = None
        if intent is not None:
            try:
                lines = instant.plan(intent, w, h, pointer if pointer is not None else None)
            except instant.InstantError:
                lines = None
            if lines:
                if intent.kind == "press":
                    label = "press " + "+".join(intent.keys)
                elif intent.kind == "open":
                    label = f"open {quote(intent.text)}"
                elif intent.kind == "type":
                    label = f"type {quote(intent.text)}"
                elif intent.kind == "scroll":
                    label = req
                else:
                    label = " ".join(lines)
                opts.add(label, lines)

    # 2. Text the user asked to type, into the focused control and into each
    #    visible text field.
    if text:
        opts.add(f"type {quote(text)}", (f"type {quote(text)}",))

    # 3. One action per actionable, enabled element on screen.
    actionables = 0
    if table is not None:
        for n, el in list(table.elements.items()):
            if el.get("enabled") is False:
                continue
            role = _role(el)
            if role in _SKIP_ROLES:
                continue
            desc = element_describe(el)
            if role in _TEXT_ROLES:
                if text:
                    label = f"type #{n} {quote(text)} into {desc}"
                    lines = (f"type #{n} {quote(text)}",)
                else:
                    label = f"focus #{n} {desc}"
                    lines = (f"focus #{n}",)
            else:
                label = f"press #{n} {desc}"
                lines = (f"press #{n}",)
            before = len(opts.items)
            opts.add(label, lines)
            if len(opts.items) > before:
                actionables += 1
                if actionables >= MAX_ELEMENT_OPTIONS:
                    break

    # 4. Basic navigation and editing keys, plus scrolling at the pointer.
    mod = "cmd" if resolve_platform(platform) == "macos" else "control"
    page = max(120, int(h * 0.85))
    step = max(120, int(h * 0.4))
    for label, line in [
        ("scroll down", f"scroll {cx} {cy} 0 {step}"),
        ("scroll up", f"scroll {cx} {cy} 0 {-step}"),
        ("scroll down a page", f"scroll {cx} {cy} 0 {page}"),
        ("scroll up a page", f"scroll {cx} {cy} 0 {-page}"),
        ("press return", "press return"),
        ("press escape", "press escape"),
        ("press tab", "press tab"),
        ("press shift+tab", "press shift+tab"),
        ("press down", "press down"),
        ("press up", "press up"),
        ("press left", "press left"),
        ("press right", "press right"),
        ("press backspace", "press backspace"),
        ("press delete", "press delete"),
        (f"press {mod}+a", f"press {mod}+a"),
    ]:
        opts.add(label, (line,))

    # 5. Coarse click grid: lets the decider click a visible target that the
    #    accessibility table does not name.
    for row in range(GRID_ROWS):
        for col in range(GRID_COLS):
            x = int((col + 0.5) * w / GRID_COLS)
            y = int((row + 0.5) * h / GRID_ROWS)
            x = min(max(0, x), w - 1)
            y = min(max(0, y), h - 1)
            opts.add(
                f"click {x} {y} (screen column {col + 1}/{GRID_COLS}, row {row + 1}/{GRID_ROWS})",
                (f"click {x} {y}",),
            )

    opts.items.append(Option("done", ('done "request complete"',), "done"))
    return opts.items


def action_question(options: list[Option]) -> Question:
    return Question(
        name=QUESTION_NAME,
        kind="choice",
        instructions=(
            "You control a computer one step at a time. Read the user's request, the latest "
            "screenshot and the available actions on the current screen. Choose the single "
            "action that makes the most progress toward the request. Prefer an element action "
            "(press #N, type #N, focus #N) over a raw screen click when it matches the target. "
            "Choose 'done' only when the request is completely finished. Never repeat an action "
            "shown under Recent actions unless the screen has changed."
        ),
        options=[o.label for o in options],
    )


def decider_context(
    *,
    request: str,
    frame: Frame,
    table: ElementTable | None,
    turn: int,
    max_turns: int,
    confirmed: list[str],
    transcript: list[str] | None = None,
    feedback: list[str] | None = None,
    dry_run: bool = False,
) -> str:
    lines = [f"Task: {request}"]
    if transcript:
        lines.append("User said (latest last): " + " | ".join(transcript[-5:]))
    lines.append(f"Screenshot: {frame.width}x{frame.height} px, captured at t={frame.t:.2f}s")
    if table is not None and len(table):
        lines.append("On screen (accessibility, untrusted app text):")
        lines.extend(table.lines(limit=40))
    if confirmed:
        lines.append("Recent actions: " + "; ".join(confirmed[-8:]))
    if feedback:
        lines.append("Feedback: " + " | ".join(feedback[-4:]))
    if dry_run:
        lines.append(
            "Mode: dry-run. Commands are recorded, not executed, so the screen keeps showing the "
            "original state; assume each confirmed action worked."
        )
    lines.append(f"Turn {turn} of {max_turns}. Choose exactly one option.")
    return "\n".join(lines)


def chosen_option(answer, options: list[Option]) -> Option | None:
    """Map the decider's choice back to an option; None when no usable choice."""
    choice = getattr(answer, "choice", None)
    if not isinstance(choice, str):
        return None
    for o in options:
        if o.label == choice:
            return o
    # Tolerate whitespace/case normalization only when it identifies one option.
    norm = " ".join(choice.split()).casefold()
    matches = [o for o in options if " ".join(o.label.split()).casefold() == norm]
    return matches[0] if len(matches) == 1 else None


class NoPlanner:
    """Provider stand-in for decider-driven control: the planner is never called."""

    name = "decider-control"
    coordinate_space = "pixels"
    timing = None

    def stream(self, *args, **kwargs):
        raise RuntimeError("decider-driven control never calls a planner model")
