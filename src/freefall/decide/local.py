"""Offline heuristic decider. No network, instant, deliberately conservative.

Used as the fallback when no decider key is configured and inside the safety
gate when a remote decider times out.
"""
from __future__ import annotations

import re
import time
from typing import Sequence

from ..types import Frame
from .base import Answer, Question

# Irreversible, high-risk actions only: sending, deleting, paying, credentials.
# Each word is listed with its forms (sends, sending, sent) rather than matched
# with a `\w*` suffix, so the fallback still asks about "deleting the file" but
# not about everyday words that merely start the same way: "sender",
# "postcard", "payload", "formatting", "ordering".
RISKY = re.compile(
    r"\b("
    # sending a message or a post
    r"(re)?send(s|ing)?|(re)?sent|repl(y|ies|ying|ied)|forward(s|ing|ed)?|"
    r"publish(es|ing|ed)?|post(ing|ed)?|tweet(s|ing|ed)?|"
    # deleting
    r"delet(e|es|ing|ed)|remov(e|es|ing|ed)|eras(e|es|ing|ed)|trash(ing|ed)?|"
    r"empt(y|ies|ying|ied)\s+(the\s+)?trash|permanently|uninstall(s|ing|ed)?|format|"
    r"rm\s+-rf|drop\s+table|"
    # purchases and payments
    r"buy(s|ing)?|bought|purchas(e|es|ing|ed)|pa(y|ys|ying|id)|payments?|checkout|"
    r"(place|places|placing|placed)\s+(an?\s+|the\s+|your\s+|my\s+)?orders?|order\s+now|"
    r"transfer(s|ring|red)?|wire|"
    # passwords and other credentials
    r"passwords?|passcodes?|passphrases?|credentials?|(api|secret|private)\s+keys?"
    r")\b",
    re.I,
)
MILD = re.compile(r"\b(save|download|install|accept|allow|share|invite|reply|forward|close|quit)\b", re.I)
IMPERATIVE = re.compile(
    r"\b(open|search|click|go to|find|show|type|scroll|close|play|send|write|move|start|stop|"
    r"can you|could you|please|help me|let'?s|freefall)\b",
    re.I,
)


def risk_level(text: str, levels: int = 5) -> float:
    """0 .. levels-1."""
    top = levels - 1
    if RISKY.search(text):
        return float(top)
    if MILD.search(text):
        return float(max(1, top // 2))
    return 0.0


class LocalDecider:
    name = "local"

    async def decide(
        self, questions: list[Question], *, text: str = "", images: Sequence[Frame] = (), state: dict | None = None
    ) -> list[Answer]:
        start = time.perf_counter()
        out = []
        for q in questions:
            a = Answer(q.name, q.kind, backend=self.name)
            if q.kind == "predicate":
                if q.name == "addressed_to_agent":
                    a.probability = 0.85 if IMPERATIVE.search(text) else 0.3
                elif q.name == "needs_replan":
                    a.probability = 0.1
                else:
                    a.probability = 0.5
            elif q.kind == "choice":
                opts = q.options or []
                words = set(re.findall(r"\w+", text.lower()))
                scores = [len(words & set(re.findall(r"\w+", o.lower()))) + 0.01 for o in opts]
                total = sum(scores) or 1.0
                a.probabilities = {o: s / total for o, s in zip(opts, scores)}
                a.choice = max(a.probabilities, key=a.probabilities.get) if opts else None
            else:
                a.score = risk_level(text, q.levels or 5)
            a.latency_ms = (time.perf_counter() - start) * 1000
            out.append(a)
        return out


def create(spec_rest: str, config) -> LocalDecider:
    return LocalDecider()
