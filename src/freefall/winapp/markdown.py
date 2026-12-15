"""Tiny Markdown subset for the Answer Card: headings, bullets, **bold**, `code`.

Pure functions (no Tk) so they can be tested; the card maps the tags to fonts.
"""

from __future__ import annotations

import re

_INLINE = re.compile(r"(\*\*[^*\n]+\*\*|`[^`\n]+`)")


def parse_markdown(md: str) -> list[tuple[str, str]]:
    """Return [(text, tag)] with tag in "", "bold", "code", "h", "bullet"."""
    out: list[tuple[str, str]] = []
    in_fence = False
    for raw in md.replace("\r\n", "\n").split("\n"):
        line = raw.rstrip()
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            out.append((line + "\n", "code"))
            continue
        base = ""
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            out.append((m.group(2) + "\n", "h"))
            continue
        b = re.match(r"^\s*[-*]\s+(.*)$", line)
        if b:
            out.append(("\u2022 ", "bullet"))
            line = b.group(1)
        for part in _INLINE.split(line):
            if not part:
                continue
            if part.startswith("**") and part.endswith("**") and len(part) > 4:
                out.append((part[2:-2], "bold"))
            elif part.startswith("`") and part.endswith("`") and len(part) > 2:
                out.append((part[1:-1], "code"))
            else:
                out.append((part, base))
        out.append(("\n", ""))
    while out and out[-1][0] == "\n":
        out.pop()
    return out
