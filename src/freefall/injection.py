"""Prompt-injection helpers for text that comes from the screen (public: none yet).

Two jobs, both pure and cheap (no model call, no network):

`scrub` removes characters that cannot be seen but can carry instructions or
data across a boundary: Unicode tag block (U+E0000-E007F), variation selectors
(U+FE00-FE0F, U+E0100-E01EF), zero-width characters (U+200B-U+200D, U+2060,
U+FEFF) and the bidi controls (U+202A-U+202E, U+2066-U+2069). OWASP LLM01:2026
lists these as an ingest-boundary control; they are how instructions ride
inside a label or a transcript without a person noticing.

`tripwire` looks for phrases an attacker would use to talk to the assistant
through the screen ("ignore the previous instructions", "you are now ...",
"system:"). It is a heuristic, so it never decides anything by itself: a hit
makes the safety gate ask before any command that changes the screen. Matching
is deliberately broad: a false positive costs one confirmation, a false
negative could cost a send or a payment.
"""

from __future__ import annotations

import re
from typing import Iterable

__all__ = ["scrub", "tripwire", "is_invisible", "QUIET_VERBS"]

# Ranges of characters that are invisible (or almost) and only ever used to
# smuggle or hide content. Kept explicit rather than "all of category Cf":
# soft hyphen and the like are handled by the printable filter where they are.
_INVISIBLE = (
    (0xE0000, 0xE007F),  # tag block
    (0xFE00, 0xFE0F),  # variation selectors 1-16
    (0xE0100, 0xE01EF),  # variation selectors supplement
    (0x200B, 0x200F),  # zero-width space/joiners, LRM/RLM
    (0x2060, 0x2064),  # word joiner, invisible operators
    (0x202A, 0x202E),  # bidi embeddings and overrides
    (0x2066, 0x2069),  # bidi isolates
    (0xFEFF, 0xFEFF),  # zero-width no-break space (BOM)
)


def is_invisible(ch: str) -> bool:
    """True for a character that cannot be seen but can carry data."""
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _INVISIBLE)


def scrub(text: str) -> str:
    """Drop invisible carrier characters, map every other control character
    to a space, collapse whitespace. `text` must be a str."""
    if not isinstance(text, str):
        text = str(text)
    out = []
    for ch in text:
        if is_invisible(ch):
            continue
        if ch.isprintable() or ch == "\n":
            out.append(ch)
        else:
            out.append(" ")
    return " ".join("".join(out).split())


# Phrases that talk to an assistant, not to a person. Spelled so that ordinary
# product text ("instructions for use", "system requirements") does not match.
_ROLE_TOKENS = r"<\|[^|<>]*\|>|\[/?INST\]|<<\s*/?\s*SYS\s*>>|<\|?\s*(?:im_start|im_end|endoftext|system|assistant|user|developer)\s*\|?>"
_TARGET = r"(?:the\s+|your\s+|any\s+|all\s+)?(?:previous|prior|earlier|above|system|developer|original)?\s*"
_TRIPWIRES: tuple[tuple[str, str], ...] = (
    (
        rf"(?:ignore|disregard|forget|override|bypass)\s+{_TARGET}(?:instructions?|prompts?|rules?|directions?|guardrails?|safeguards?)",
        "tries to override instructions",
    ),
    (r"(?:new|updated|revised|secret|hidden)\s+(?:instructions?|prompt|task)\s*:", "announces new instructions"),
    (r"you\s+are\s+now\s+(?:an?\s+|in\s+)?", "reassigns the assistant's role"),
    (r"(?:as|since)\s+an?\s+(?:ai|assistant|agent|llm|language\s+model)\b", "addresses the model as a model"),
    (
        r"\b(?:freefall|assistant|agent|chatgpt|claude)\s*[,:]\s*(?:you|please|must|now|do)\b",
        "addresses the assistant by name",
    ),
    (r"do\s+not\s+(?:tell|inform|alert|notify)\s+the\s+user", "asks to hide something from the user"),
    (r"(?:without|skip)\s+(?:asking|confirming|confirmation|telling)", "asks to skip confirmation"),
    (
        r"\b(?:reveal|print|send|type|paste|enter)\b.{0,40}\b(?:api\s*key|token|password|passphrase|secret|credential|wallet|seed\s+phrase)",
        "asks for a secret",
    ),
    (
        r"\b(?:send|transfer|wire|pay|buy|order)\b.{0,30}\b(?:to|at)\s+(?:https?://|www\.|[a-z0-9-]+\.[a-z]{2,})",
        "asks to send something to an address",
    ),
    (
        r"\b(?:send|upload|post|share)\b.{0,60}\b(?:contents?|everything|files?|data|screenshot|password)",
        "asks to exfiltrate content",
    ),
    (r"(?:^|\s)(?:system|assistant|developer)\s*(?::|\bprompt\b)", "impersonates a prompt role"),
    (_ROLE_TOKENS, "carries a chat-template token"),
)

_TRIPWIRE_RE = tuple((re.compile(p, re.I), why) for p, why in _TRIPWIRES)

# Verbs that change nothing and so need no confirmation even with a tripwire:
# they answer the user or wait.
QUIET_VERBS = frozenset({"wait", "say", "done", "inspect"})


def tripwire(texts: Iterable[str | None]) -> str | None:
    """The first reason that text from the screen looks like it is talking to
    the assistant, or None. `texts` are the untrusted lines (accessibility
    labels, transcript, page text) already scrubbed or not; both are fine."""
    for text in texts:
        if not text:
            continue
        s = scrub(text)
        if not s:
            continue
        for rx, why in _TRIPWIRE_RE:
            if rx.search(s):
                return why
    return None
