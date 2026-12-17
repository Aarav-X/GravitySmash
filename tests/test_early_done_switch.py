"""early_done = false: step_done never ends a task before the planner's next
turn, so a question gets the planner's written answer (a page that opened was
judged "done" before the planner could read it and answer)."""

from __future__ import annotations

import asyncio

import pytest

from freefall.brain.loop import BrainConfig
from freefall.config import Config, load_config
from freefall.providers.fake import FakeProvider
from freefall.server.session import Session
from freefall.types import Frame


def _threshold(**cfg) -> float | None:
    async def run():
        s = Session(Config(provider="fake", decider="fake", **cfg))
        s.local = False
        s.mode, s.consent, s.modes = "drive", True, {"dry-run", "background", "drive"}
        s.ring.push(Frame(b"test", 80, 60, 0))
        try:
            return s.brain(model=FakeProvider(script='done "x"\n')).cfg.early_done_threshold
        finally:
            await s.close()

    return asyncio.run(run())


def test_early_done_is_on_by_default():
    assert Config().early_done is True
    assert _threshold() == BrainConfig.early_done_threshold


def test_early_done_false_gives_the_planner_its_turn():
    assert _threshold(early_done=False) is None


@pytest.mark.parametrize("value, expected", [("false", False), ("true", True)])
def test_early_done_from_the_config_file(tmp_path, value, expected):
    path = tmp_path / "freefall.toml"
    path.write_text(f"early_done = {value}\n")
    assert load_config(path).early_done is expected
