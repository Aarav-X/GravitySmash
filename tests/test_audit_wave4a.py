"""Wave-4a audit: strict env bool coercion, bench_live factory wrappers."""
import asyncio
import importlib

import pytest

from freefall.config import load_config
from freefall.decide.base import risk
from freefall.decide.local import LocalDecider

ENV = "FREEFALL_DEXTER_ALLOW_CLEARTEXT"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.delenv("FREEFALL_DRY_RUN", raising=False)
    monkeypatch.delenv("FREEFALL_LOG_SESSIONS", raising=False)
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize("raw", ["1", "true", "True", " TRUE ", "yes", "Yes", "on", "ON"])
def test_bool_env_true_variants(raw, monkeypatch):
    monkeypatch.setenv(ENV, raw)
    assert load_config().dexter_allow_cleartext is True


@pytest.mark.parametrize("raw", ["0", "false", "False", " FALSE ", "no", "No", "off", "OFF"])
def test_bool_env_false_variants(raw, monkeypatch):
    monkeypatch.setenv(ENV, raw)
    assert load_config().dexter_allow_cleartext is False


@pytest.mark.parametrize("raw", ["maybe", "2", "y", ""])
def test_bool_env_invalid_raises_naming_env(raw, monkeypatch):
    monkeypatch.setenv(ENV, raw)
    with pytest.raises(ValueError, match=ENV):
        load_config()


def test_bool_env_invalid_message_names_value(monkeypatch):
    monkeypatch.setenv(ENV, "maybe")
    with pytest.raises(ValueError) as exc:
        load_config()
    assert "'maybe'" in str(exc.value)


def test_bench_live_importable_and_counting_decider_wraps():
    bench_live = importlib.import_module("freefall.bench_live")
    counter = {"calls": 0, "images": 0}
    decider = bench_live.CountingDecider(LocalDecider(), counter)
    answers = asyncio.run(decider.decide([risk()], text="delete everything"))
    assert counter["calls"] == 1
    assert counter["images"] == 0
    assert answers[0].name == "risk"


def test_bench_live_factory_wrapper_types_are_callable():
    # Light touch for the monkeypatch wrappers in Bench.run_one: they are
    # nested defs, exercised fully only on the macOS bench rig (needs
    # FixtureApp). Here pin the structural contract: CountingDecider takes a
    # Decider, keeps its name, and passes calls/images through the protocol
    # signature (text/images/state keywords).
    bench_live = importlib.import_module("freefall.bench_live")
    counter = {"calls": 0, "images": 0}
    decider = bench_live.CountingDecider(LocalDecider(), counter)
    assert decider.name == "local"
    answers = asyncio.run(decider.decide([risk()], text="save the file", images=[]))
    assert answers[0].score is not None
