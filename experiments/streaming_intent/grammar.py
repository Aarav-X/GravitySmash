"""Streaming intent: action language, gold-label compiler, stream format and a state simulator.

The model reads a voice transcript one word at a time and, after every word, writes the actions that
word made clear, or "." to wait. Everything it has heard and done stays in one append-only stream, so a
key-value cache only has to process the newest word.

Actions (one step may hold several, joined by " ; "):
  open APP            bring an app to the front
  goto NAME           jump to a Slack conversation (person or #channel)
  click N             press element N of the list at the top
  focus message       put the cursor in the message box
  search              open Slack search (the query is typed after it)
  type "TEXT"         type into the focused field
  erase N             delete the last N typed words
  clear               empty the focused field
  key enter           press Return (submits a search)
  compose "REQUEST"   hand a message to write to the bigger model ("tell him I'm late")
  send                send the draft (irreversible: the executor holds it until the user stops)
  cancel              take back a held send, or empty the draft
  scroll up|down
  ask "QUESTION"      hand a question or a task outside this list to the bigger model

Annotated requests (the input to `compile_markup`):
  words separated by spaces; {a ; b} after a word gives the actions that word triggers;
  [ ... ] marks dictated text, typed one word at a time; <end> is the pause after the request.
Inside dictated text, words that might end it (and, no, sorry, ...) are held until the next word shows
whether they belong to the message; so is "I" at the start of the text or after a held word ("sorry I
missed…" vs "sorry I meant Anna"), and "send" ("can you send me…" vs "and send it"); the send action itself
lands on the word after "send". Filler words (um, uh) are never typed. LABELING.md has the full rules.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

HOLD = {"and", "no", "sorry", "actually", "never", "then", "but", "wait", "don't", "also", "send"}
SEND_WORDS = {"send", "post"}
FILLERS = {"um", "uh", "er", "hmm"}
IRREVERSIBLE = {"send"}
END = "<end>"
WAIT = "."

_TOKEN = re.compile(r"\{[^}]*\}|\[|\]|<end>|[^\s\[\]{}]+")


@dataclass
class Example:
    elements: list[tuple[int, str, str]]  # (id, role, name)
    words: list[str]  # ends with END
    gold: list[list[str]]  # actions per word; [] means wait
    tags: set[str] = field(default_factory=set)


def split_actions(text: str) -> list[str]:
    text = text.strip()
    if not text or text == WAIT:
        return []
    return [a.strip() for a in text.split(" ; ") if a.strip()]


def join_actions(actions: list[str]) -> str:
    return " ; ".join(actions) if actions else WAIT


def compile_markup(markup: str) -> tuple[list[str], list[list[str]]]:
    """Annotated request -> (words, gold actions per word). Appends <end> if missing."""
    words: list[str] = []
    gold: list[list[str]] = []
    in_dictation = False
    span_start = False  # no dictated word typed or held yet in this [ ]
    held: list[str] = []  # dictated words waiting for the next word

    def flush_into(actions: list[str]) -> None:
        if held:
            actions.insert(0, f'type "{" ".join(held)}"')
            held.clear()

    for tok in _TOKEN.findall(markup):
        if tok.startswith("{"):
            if not words:
                raise ValueError(f"action before any word in {markup!r}")
            gold[-1].extend(split_actions(tok[1:-1]))
        elif tok == "[":
            in_dictation, span_start = True, True
        elif tok == "]":
            in_dictation = False  # words still held are message text; the next word types them
        else:
            words.append(tok)
            actions: list[str] = []
            low = tok.lower()
            if not in_dictation:
                flush_into(actions)
            elif low in HOLD or (low == "i" and (span_start or held)):
                held.append(tok)
                span_start = False
            elif low not in FILLERS:
                span_start = False
                held.append(tok)
                flush_into(actions)
            gold.append(actions)
    if not words or words[-1] != END:
        words.append(END)
        gold.append([])
    if in_dictation:
        raise ValueError(f"unclosed [ in {markup!r}")
    # "send" can be message text ("can you send me the deck"), so the send action waits one word: it lands on
    # the word after "send" (or the pause). The executor holds sends until the pause anyway.
    for i in range(len(words) - 2, -1, -1):
        if "send" in gold[i] and words[i].lower() in SEND_WORDS:
            moving = [a for a in gold[i] if a == "send" or a.startswith("compose ")]
            gold[i] = [a for a in gold[i] if a not in moving]
            gold[i + 1] = moving + gold[i + 1]
    return words, gold


# ---------------------------------------------------------------- stream format

def header(elements: list[tuple[int, str, str]]) -> str:
    lines = "\n".join(f"{i} {role} {name}" for i, role, name in elements)
    return f"Slack elements:\n{lines}\nTranscript and actions:\n"


def word_line(word: str) -> str:
    return f"» {word}\n"


def action_line(actions: list[str]) -> str:
    return join_actions(actions) + "\n"


def full_text(ex: Example) -> str:
    return header(ex.elements) + "".join(word_line(w) + action_line(a) for w, a in zip(ex.words, ex.gold))


# ---------------------------------------------------------------- simulator

@dataclass
class State:
    app: str = ""
    conversation: str = ""
    focus: str = ""
    draft: list[str] = field(default_factory=list)
    query: list[str] = field(default_factory=list)
    searched: list[str] = field(default_factory=list)
    sent: list[tuple[str, str]] = field(default_factory=list)
    clicks: list[str] = field(default_factory=list)
    scrolls: list[str] = field(default_factory=list)
    asks: list[str] = field(default_factory=list)
    invalid: int = 0

    def final(self) -> tuple:
        return (self.app, self.conversation, " ".join(self.draft).lower(), tuple(s.lower() for s in self.searched),
                tuple((c, m.lower()) for c, m in self.sent), tuple(self.clicks), tuple(self.scrolls),
                tuple(a.lower() for a in self.asks))


def _fold(name: str, vowels: bool = True) -> str:
    """Rough sound key: 'Thea'/'tia', 'Jonas'/'yonas', 'Kari'/'carrie', 'Priya'/'pria' fold alike."""
    s = name.lower()
    for a, b in [("th", "t"), ("ph", "f"), ("ck", "k"), ("c", "k"), ("q", "k"), ("w", "v"), ("z", "s"),
                 ("j", "i"), ("y", "i"), ("h", "")]:
        s = s.replace(a, b)
    s = re.sub(r"(.)\1+", r"\1", s)  # double letters
    return re.sub(r"[aeiou]+", "a", s) if vowels else s  # vowel quality is what recognizers get wrong most


def _similarity(a: str, b: str) -> float:
    return max(difflib.SequenceMatcher(None, x, y).ratio()
               for x, y in [(a.lower(), b.lower()), (_fold(a, False), _fold(b, False))])


def resolve_person(heard: str, elements) -> str | None:
    """The first name on screen that a heard name refers to: same spelling, else same sound, else close."""
    firsts = [n.split()[0] for _, role, n in elements if role == "link" and not n.startswith("#")]
    for f in firsts:
        if f.lower() == heard.lower():
            return f
    same_sound = [f for f in firsts if _fold(f) == _fold(heard)]
    pool = same_sound or firsts
    scored = sorted(((_similarity(heard, f), f) for f in pool), reverse=True)
    if not scored:
        return None
    best, name = scored[0]
    margin = best - scored[1][0] if len(scored) > 1 else 1.0
    if (same_sound and (len(scored) == 1 or margin >= 0.1)) or (best >= 0.7 and margin >= 0.1):
        return name
    return None


def canonical(actions: list[str], elements) -> list[str]:
    """Actions as the executor would run them: heard names resolved to the person on screen."""
    out = []
    for a in normalize(actions):
        if a.startswith("goto ") and not a[5:].startswith("#"):
            who = resolve_person(a[5:], elements)
            a = f"goto {who.lower()}" if who else a
        out.append(a)
    return out


_QUOTED = re.compile(r'^(\w+)(?: "(.*)"| (.+))?$')


def apply(state: State, action: str, elements: list[tuple[int, str, str]]) -> None:
    m = _QUOTED.match(action.strip())
    if not m:
        state.invalid += 1
        return
    verb, quoted, arg = m.group(1), m.group(2), m.group(3)
    value = quoted if quoted is not None else (arg or "")
    field_ = state.query if state.focus == "search" else state.draft
    if verb == "open" and value:
        state.app = value
    elif verb == "goto" and value:
        who = value if value.startswith("#") else resolve_person(value, elements)
        if who is None:
            state.invalid += 1
            return
        state.conversation, state.draft, state.focus = who, [], ""
    elif verb == "click" and value.isdigit():
        names = {i: n for i, _, n in elements}
        if int(value) in names:
            state.clicks.append(names[int(value)])
        else:
            state.invalid += 1
    elif verb == "focus" and value == "message":
        state.focus = "message"
    elif verb == "search" and not value:
        state.focus, state.query[:] = "search", []
    elif verb == "type" and quoted is not None:
        field_.extend(quoted.split())
    elif verb == "erase" and value.isdigit():
        del field_[len(field_) - int(value):]
    elif verb == "clear" and not value:
        field_.clear()
    elif verb == "key" and value == "enter":
        if state.focus == "search":
            state.searched.append(" ".join(state.query))
    elif verb == "compose" and quoted is not None:
        state.focus, state.draft[:] = "message", [f"<compose: {quoted}>"]
    elif verb == "send" and not value:
        state.sent.append((state.conversation, " ".join(state.draft)))
        state.draft.clear()
    elif verb == "cancel" and not value:
        if state.sent and state.sent[-1][0] == state.conversation and not state.draft:
            # A held send is taken back before it goes out: the text returns to the draft.
            state.draft = state.sent.pop()[1].split()
        else:
            field_.clear()
    elif verb == "scroll" and value in ("up", "down"):
        state.scrolls.append(value)
    elif verb == "ask" and quoted is not None:
        state.asks.append(quoted)
    else:
        state.invalid += 1


def run(actions_per_step: list[list[str]], elements) -> State:
    state = State()
    for actions in actions_per_step:
        for a in actions:
            apply(state, a, elements)
    return state


def normalize(actions: list[str]) -> list[str]:
    return [" ".join(a.split()).lower() for a in actions]
