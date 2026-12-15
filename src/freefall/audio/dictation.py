"""A held dictation shortcut produces literal text, never a voice command."""

import base64
import re
import unicodedata

from ..safety.gate import LINE_BREAKS
from .utterance import clean_transcript

# Even with base64 and JSON slash escaping this fits the 8 MiB session limit.
MAX_PCM = 60 * 24000 * 2

_PUNCTUATION = {
    "comma": ",",
    "period": ".",
    "full stop": ".",
    "question mark": "?",
    "exclamation mark": "!",
    "exclamation point": "!",
    "colon": ":",
    "semicolon": ";",
    "new line": "\n",
    "new paragraph": "\n\n",
}
_SPOKEN = re.compile(r"\b(" + "|".join(_PUNCTUATION) + r")\b[,.!?]?", re.I)
_FILLER = re.compile(r"\b(?:um+|uh+|erm+)\b[,.:…]*", re.I)
_SENTENCE = re.compile(r"(^|[.!?] +)(\w+)", re.M)
_NOISE = re.compile(
    r"[\[(*] *(?:blank[_ ]audio|silence|music|noise|applause|laugh(?:s|ter|ing)|cough(?:s|ing)?) *[\])*]|[♪♫]+",
    re.I,
)


def decode_recording(encoded: str | None) -> bytes:
    """Keep this recording separate from both push-to-talk and Live."""
    if not isinstance(encoded, str) or len(encoded) > MAX_PCM * 4 // 3:
        raise ValueError("invalid dictation length")
    pcm = base64.b64decode(encoded, validate=True)
    if not pcm or len(pcm) % 2:
        raise ValueError("invalid PCM16")
    return pcm


def clean_dictation(text: str, language: str) -> str:
    # Use the voice path's noise-only check, but keep ordinary parenthetical
    # text and every Return (even a final one) visible to the gate.
    if not clean_transcript(text):
        return ""
    text = "".join(
        "\n" if c in LINE_BREAKS else " " if c.isspace() else c
        for c in _NOISE.sub(" ", text).replace("\r\n", "\n")
        if c in LINE_BREAKS or c.isspace() or unicodedata.category(c) not in ("Cc", "Cf")
    )
    text = "\n".join(" ".join(line.split()) for line in text.split("\n"))
    if language.lower().split("-")[0] not in ("", "auto", "en"):
        return text if text.strip() else ""

    text = _FILLER.sub("", text)
    text = _SPOKEN.sub(lambda m: _PUNCTUATION[m[1].lower()], text)
    # Some recognizers also supply punctuation beside the spoken word.
    text = re.sub(r"([,.!?;:]) +\1", r"\1", text)
    text = re.sub(r" +([,.!?;:])", r"\1", text)
    text = "\n".join(" ".join(line.split()) for line in text.split("\n"))
    if not text.strip():
        return ""
    # Preserve the recognizer's casing for names such as iPhone or macOS.
    return _SENTENCE.sub(lambda m: m[1] + (m[2].capitalize() if m[2].islower() else m[2]), text)
