"""Typed text reaches the client as written: every chunk fits its limit.

`CGEventKeyboardSetUnicodeString` takes at most 20 UTF-16 units, which the
brain means to honour (TYPE_CHUNK). It sliced the string by Python code
points, so 20 emoji became 40 UTF-16 units in one event, and a boundary could
fall inside a grapheme cluster (an emoji joined to its neighbours, an accent
with its base), which the client then posted as two half glyphs.
"""

from __future__ import annotations

from freefall.act.events import TYPE_CHUNK, HeldState, plan_events
from freefall.commands import parse_line

FAMILY = "\U0001f468\u200d\U0001f469\u200d\U0001f467"  # man ZWJ woman ZWJ girl: one glyph
FLAG = "\U0001f1eb\U0001f1f7"  # regional indicators F R: one glyph
THUMB = "\U0001f44d\U0001f3fd"  # thumbs up with a skin tone: one glyph
E_ACUTE = "e\u0301"  # e with a combining acute


def typed(text: str) -> list[str]:
    return [e.text for e in plan_events(parse_line(f'type "{text}"'), None, HeldState()) if e.kind == "unicode"]


def units(chunk: str) -> int:
    return len(chunk.encode("utf-16-le")) // 2


def test_every_chunk_fits_the_clients_limit():
    text = "\U0001f600" * 20  # 40 UTF-16 units, 20 code points
    chunks = typed(text)
    assert "".join(chunks) == text
    assert all(units(c) <= TYPE_CHUNK for c in chunks), [units(c) for c in chunks]


def test_a_joined_emoji_is_never_split_across_chunks():
    text = "a" * (TYPE_CHUNK - 1) + FAMILY + "b"
    chunks = typed(text)
    assert "".join(chunks) == text
    for chunk in chunks[1:]:
        assert chunk[0] not in ("\u200d", "\ufe0f"), repr(chunk)
    for chunk in chunks[:-1]:
        assert not chunk.endswith("\u200d"), repr(chunk)


def test_a_flag_is_never_split_across_chunks():
    text = "a" * (TYPE_CHUNK - 1) + FLAG + "b"
    chunks = typed(text)
    assert "".join(chunks) == text
    assert sum(FLAG in chunk for chunk in chunks) == 1, chunks  # the pair is never divided


def test_a_skin_tone_stays_with_its_emoji():
    text = "a" * (TYPE_CHUNK - 1) + THUMB + "b"
    chunks = typed(text)
    assert "".join(chunks) == text
    for chunk in chunks[1:]:
        assert not ("\U0001f3fb" <= chunk[0] <= "\U0001f3ff"), repr(chunk)


def test_a_combining_accent_stays_with_its_base():
    text = "a" * (TYPE_CHUNK - 1) + E_ACUTE + "b"
    chunks = typed(text)
    assert "".join(chunks) == text
    for chunk in chunks[1:]:
        assert chunk[0] != "\u0301", repr(chunk)


def test_ascii_text_is_chunked_exactly_as_before():
    chunks = typed("a" * 45)
    assert [len(c) for c in chunks] == [TYPE_CHUNK, TYPE_CHUNK, 5]


def test_an_empty_type_line_is_refused_before_it_is_planned():
    assert not hasattr(parse_line('type ""'), "args")


def test_one_glyph_longer_than_the_limit_is_split_at_the_limit():
    text = "e" + "\u0301" * 40  # a single cluster of 41 UTF-16 units
    chunks = typed(text)
    assert "".join(chunks) == text
    assert all(units(c) <= TYPE_CHUNK for c in chunks)
