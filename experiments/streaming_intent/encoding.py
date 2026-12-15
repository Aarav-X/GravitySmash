"""Tokenize the stream exactly the same way for training and for streaming inference.

Each piece (header, word line, action line) is tokenized on its own and concatenated, so the token boundaries
the model learns are the ones it sees when words arrive one at a time.
"""
from __future__ import annotations

from grammar import Example, action_line, header, word_line


def enc(tok, text: str) -> list[int]:
    return tok.encode(text, add_special_tokens=False)


def encode_example(tok, ex: Example, prefix: str = "") -> tuple[list[int], list[int]]:
    """Token ids and a 0/1 mask that is 1 on the action tokens the model must learn to write."""
    ids = enc(tok, prefix + header(ex.elements))
    mask = [0] * len(ids)
    for word, actions in zip(ex.words, ex.gold):
        w = enc(tok, word_line(word))
        a = enc(tok, action_line(actions))
        ids += w + a
        mask += [0] * len(w) + [1] * len(a)
    return ids, mask
