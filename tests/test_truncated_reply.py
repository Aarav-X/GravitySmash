"""A reply cut at the output token limit never runs its unfinished last line.

The cut usually lands mid-line, so the last line is a different command from
the one the model meant (`click 640 3` for `click 640 300`, `type hello wor` for `type hello world`).
Providers say the reply was cut (tests in test_providers.py); the brain drops
that line and tells the model.
"""

import asyncio

from freefall.providers.fake import FakeProvider
from test_brain import make

# ----------------------------------------------------------------------- brain


class CutFirstReply(FakeProvider):
    """The fake provider, with its first reply reported as cut at the limit."""

    async def stream(self, *args, **kwargs):
        async for chunk in super().stream(*args, **kwargs):
            yield chunk
        if len(self.calls) == 1:
            self.timing.truncated = True


def _cut_brain(scripts):
    brain, _, backend, _ = make(scripts)
    provider = CutFirstReply(script=scripts, chunk=5)
    brain.provider = provider
    return brain, provider, backend


def test_cut_reply_runs_finished_lines_but_not_the_unfinished_one():
    brain, provider, backend = _cut_brain(["click 10 10\nclick 640 3", 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    assert [t.command for t in result.timings] == ["click 10 10", 'done "ok"']
    downs = [(e.x, e.y) for e in backend.posted if e.kind == "mouse_down"]
    assert len(downs) == 1  # only the finished click went out
    assert result.turns == 2
    ctx2 = provider.calls[1]["messages"][1].content
    assert "cut off at the output limit" in ctx2 and "click 640 3" in ctx2


def test_cut_reply_does_not_type_half_a_text():
    brain, provider, backend = _cut_brain(["type hello wor", 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    assert not any(e.kind == "unicode" for e in backend.posted)
    assert result.turns == 2
    assert "cut off at the output limit" in provider.calls[1]["messages"][1].content


def test_reply_that_was_not_cut_still_runs_its_last_line_without_a_newline():
    brain, provider, backend, _ = make(["click 10 10\nclick 20 20", 'done "ok"\n'])
    result = asyncio.run(brain.run("t"))
    assert [t.command for t in result.timings][:2] == ["click 10 10", "click 20 20"]
