"""A line rejected while parsing stops the rest of that reply.

The lines after it were planned on the assumption that it ran: `press return`
after a refused `type` submits whatever is already in the field, and a `type`
after a refused click lands in the wrong one. Lines before the rejected one
still run, and the turn goes on so the model can try again. Blank lines,
comments, fence tags and prose are not rejections and change nothing.
"""

import asyncio

from freefall.commands import MAX_TYPE_CHARS
from test_brain import make


def _keys(backend):
    return [e.key for e in backend.posted if e.kind in {"key_down", "key"}]


def _typed(backend):
    return [e.text for e in backend.posted if e.kind == "unicode"]


def test_return_after_a_rejected_type_is_not_pressed():
    long = "x" * (MAX_TYPE_CHARS + 1)
    brain, provider, backend, _ = make([f'click 10 10\ntype "{long}"\npress return\n', 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    commands = [t.command for t in result.timings]
    assert commands == ["click 10 10", 'done "ok"']  # the click before it still ran
    assert sum(e.kind == "mouse_down" for e in backend.posted) == 1
    assert not _typed(backend) and "return" not in _keys(backend)
    assert result.turns == 2  # the turn went on; the model gets another go
    ctx2 = provider.calls[1]["messages"][1].content
    assert "type text longer than" in ctx2
    assert "did not run ('press return')" in ctx2


def test_type_after_an_out_of_bounds_click_does_not_run():
    brain, provider, backend, _ = make(['click 99999 10\ntype "hello"\ndone "sent"\n', 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    assert [t.command for t in result.timings] == ['done "ok"']
    assert not _typed(backend) and not backend.posted
    ctx2 = provider.calls[1]["messages"][1].content
    assert "rejected 'click 99999 10'" in ctx2
    assert "'type \"hello\"'" in ctx2 and "'done \"sent\"'" in ctx2  # a later done is skipped too
    assert "no valid command lines" not in ctx2


def test_prose_fences_and_comments_are_not_rejections():
    reply = 'Sure, here is the plan:\n```text\n# click the box first\n\nclick 10 10\ntype "hi"\n```\n'
    brain, provider, backend, _ = make([reply, 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    assert [t.command for t in result.timings][:2] == ["click 10 10", 'type "hi"']
    assert _typed(backend) == ["hi"]
    assert "did not run" not in provider.calls[1]["messages"][1].content
